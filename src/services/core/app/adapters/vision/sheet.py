"""Extract and render image-only storyboard sheets."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic

from PIL import Image, ImageDraw, ImageOps

from app.adapters.vision.pack import (
    MAX_BASE64_BYTES,
    MAX_SHEETS_PER_REQUEST,
    SHEET_INTERVAL_SECONDS,
    FrameCandidate,
    SheetPlan,
    candidates_from_scan,
    pack_candidates,
    select_frame_candidates,
    timeline_indices,
)
from app.adapters.vision.tiers import (
    TIER_SIZES,
    DENSE_EDGE_DENSITY_THRESHOLD,
    classify_frame_tier,
    measure_edge_density,
)
from app.adapters.vision.frames import terminate_process_tree
from app.paths import resolve_ffmpeg_binary

CANVAS_SIZE = (798, 450)
PORTRAIT_CANVAS_SIZE = (450, 798)
CANVAS_BY_ORIENTATION = {
    "landscape": CANVAS_SIZE,
    "portrait": PORTRAIT_CANVAS_SIZE,
}
PORTRAIT_TIER_SIZES = {
    tier: (height, width) for tier, (width, height) in TIER_SIZES.items()
}
TIER_SIZES_BY_ORIENTATION = {
    "landscape": TIER_SIZES,
    "portrait": PORTRAIT_TIER_SIZES,
}
VISION_ALGO_VERSION = "vision-r6.5-portrait-1"
_BACKGROUND = "#f6f7f8"


@dataclass(frozen=True, slots=True)
class StoryboardOutput:
    image_paths: tuple[Path, ...]
    manifest: dict[str, object]
    base64_total_bytes: int
    jpeg_quality: int


def current_visual_config() -> dict[str, object]:
    return {
        "canvas": list(CANVAS_SIZE),
        "canvas_by_orientation": {
            key: list(value) for key, value in CANVAS_BY_ORIENTATION.items()
        },
        "tier_sizes": {key: list(value) for key, value in TIER_SIZES.items()},
        "tier_sizes_by_orientation": {
            orientation: {key: list(value) for key, value in sizes.items()}
            for orientation, sizes in TIER_SIZES_BY_ORIENTATION.items()
        },
        "image_format": "jpeg",
        "jpeg_subsampling": 0,
        "jpeg_quality_start": 85,
        "jpeg_quality_min": 65,
        "max_sheets": MAX_SHEETS_PER_REQUEST,
        "max_base64_bytes": MAX_BASE64_BYTES,
        "sheet_interval_seconds": SHEET_INTERVAL_SECONDS,
        "dense_edge_density_threshold": DENSE_EDGE_DENSITY_THRESHOLD,
    }


def extract_frame(
    video_path: str | Path,
    timestamp_seconds: float,
    *,
    ffmpeg_path: str | None = None,
    stop_event=None,
    pid_file: str | Path | None = None,
    timeout_seconds: float = 30.0,
) -> Image.Image:
    ffmpeg = ffmpeg_path or resolve_ffmpeg_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is unavailable")
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-ss",
        f"{max(0.0, timestamp_seconds):.3f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-dn",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )
    pid_path = Path(pid_file) if pid_file is not None else None
    if pid_path is not None:
        pid_path.write_text(str(process.pid), encoding="ascii")
    deadline = monotonic() + timeout_seconds
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                terminate_process_tree(process)
                raise RuntimeError("storyboard frame extraction cancelled")
            remaining = deadline - monotonic()
            if remaining <= 0:
                terminate_process_tree(process)
                raise subprocess.TimeoutExpired(command, timeout_seconds)
            try:
                stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(message or f"FFmpeg exited with code {process.returncode}")
        with Image.open(io.BytesIO(stdout)) as image:
            return image.convert("RGB")
    finally:
        if process.poll() is None:
            terminate_process_tree(process)
        if pid_path is not None:
            pid_path.unlink(missing_ok=True)


def _cell_positions(
    layout_tier: str, frame_count: int, *, portrait: bool = False,
) -> list[tuple[int, int, int, int]]:
    canvas_size = PORTRAIT_CANVAS_SIZE if portrait else CANVAS_SIZE
    if layout_tier == "full":
        return [(0, 0, *canvas_size)]
    if layout_tier == "medium":
        if portrait:
            return [
                (0, 0, 224, 398),
                (226, 0, 224, 398),
                (0, 400, 224, 398),
                (226, 400, 224, 398),
            ][:frame_count]
        return [
            (0, 0, 398, 224),
            (400, 0, 398, 224),
            (0, 226, 398, 224),
            (400, 226, 398, 224),
        ][:frame_count]
    if portrait:
        left = (PORTRAIT_CANVAS_SIZE[0] - (3 * 115 + 2 * 2)) // 2
        top = (PORTRAIT_CANVAS_SIZE[1] - (3 * 200 + 2 * 2)) // 2
        return [
            (left + column * 117, top + row * 202, 115, 200)
            for row in range(3)
            for column in range(3)
        ][:frame_count]
    left = (CANVAS_SIZE[0] - (3 * 200 + 2 * 2)) // 2
    top = (CANVAS_SIZE[1] - (3 * 115 + 2 * 2)) // 2
    return [
        (left + column * 202, top + row * 117, 200, 115)
        for row in range(3)
        for column in range(3)
    ][:frame_count]


def _encode_sheet(plan: SheetPlan, quality: int) -> bytes:
    orientation = "portrait" if plan.portrait else "landscape"
    canvas = Image.new("RGB", CANVAS_BY_ORIENTATION[orientation], _BACKGROUND)
    draw = ImageDraw.Draw(canvas)
    for cell_number, (frame, (x, y, width, height)) in enumerate(
        zip(
            plan.frames,
            _cell_positions(plan.layout_tier, len(plan.frames), portrait=plan.portrait),
        ),
        start=1,
    ):
        if frame.image is None:
            raise ValueError("storyboard frame has no decoded image")
        image = ImageOps.contain(
            frame.image.convert("RGB"),
            (width, height),
            method=Image.Resampling.LANCZOS,
        )
        canvas.paste(
            image,
            (x + (width - image.width) // 2, y + (height - image.height) // 2),
        )
        draw.rectangle((x, y, x + width - 1, y + height - 1), outline="#d2d6da")
        draw.text((x + 4, y + 3), str(cell_number), fill="#d02020", stroke_width=1)
    buffer = io.BytesIO()
    canvas.save(
        buffer,
        format="JPEG",
        quality=quality,
        subsampling=0,
        optimize=True,
    )
    return buffer.getvalue()


def _frame_manifest(frame: FrameCandidate, *, sheet_number: int, cell_number: int) -> dict[str, object]:
    return {
        "sheet_no": sheet_number,
        "cell_no": cell_number,
        "start_seconds": frame.start_seconds,
        "end_seconds": frame.end_seconds,
        "capture_seconds": frame.capture_seconds,
        "change_score": frame.change_score,
        "is_cut": frame.is_cut,
        "layout_tier": frame.layout_tier,
        "frame_size": list(
            TIER_SIZES_BY_ORIENTATION["portrait" if frame.portrait else "landscape"][frame.layout_tier]
        ),
    }


def render_storyboard(
    plans: list[SheetPlan] | tuple[SheetPlan, ...],
    output_dir: str | Path,
    *,
    vision_config: dict[str, object] | None = None,
    algo_ver: str = VISION_ALGO_VERSION,
) -> StoryboardOutput:
    root = Path(output_dir)
    directory = root / "storyboard"
    directory.mkdir(parents=True, exist_ok=True)
    kept_plans = list(plans)
    encoded = [_encode_sheet(plan, 85) for plan in kept_plans]
    quality = 85
    sizes = [len(base64.b64encode(image)) for image in encoded]
    if sum(sizes) > MAX_BASE64_BYTES:
        for quality in (75, 65):
            encoded = [_encode_sheet(plan, quality) for plan in kept_plans]
            sizes = [len(base64.b64encode(image)) for image in encoded]
            if sum(sizes) <= MAX_BASE64_BYTES:
                break

    indices = list(range(len(kept_plans)))
    for limit in range(min(len(indices), MAX_SHEETS_PER_REQUEST), -1, -1):
        indices = timeline_indices(
            kept_plans, limit,
            timestamp=lambda plan: (plan.start_seconds + plan.end_seconds) / 2,
            dwell=lambda plan: max(frame.end_seconds - frame.start_seconds for frame in plan.frames),
        )
        if sum(sizes[index] for index in indices) <= MAX_BASE64_BYTES:
            break
    base64_total_bytes = sum(sizes[index] for index in indices)
    kept_plans = [kept_plans[index] for index in indices]
    encoded = [encoded[index] for index in indices]

    image_paths: list[Path] = []
    sheet_entries: list[dict[str, object]] = []
    for sheet_number, (plan, image_bytes) in enumerate(zip(kept_plans, encoded), start=1):
        filename = f"sheet_{sheet_number:02d}.jpg"
        path = directory / filename
        path.write_bytes(image_bytes)
        image_paths.append(path)
        sheet_entries.append(
            {
                "sheet_no": sheet_number,
                "file": f"storyboard/{filename}",
                "start_seconds": plan.start_seconds,
                "end_seconds": plan.end_seconds,
                "frames": [
                    _frame_manifest(frame, sheet_number=sheet_number, cell_number=cell_number)
                    for cell_number, frame in enumerate(plan.frames, start=1)
                ],
            }
        )

    manifest: dict[str, object] = {
        "algo_ver": algo_ver,
        "visual_config": {**current_visual_config(), **(vision_config or {})},
        "render": {
            "jpeg_quality": quality,
            "base64_total_bytes": base64_total_bytes,
        },
        "sheets": sheet_entries,
        "screen_text": [],
    }
    manifest_path = root / "storyboard.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return StoryboardOutput(tuple(image_paths), manifest, base64_total_bytes, quality)


def build_storyboard(
    video_path: str | Path,
    scan_result,
    duration_seconds: float,
    output_dir: str | Path,
    *,
    high_dynamic: bool = False,
    portrait: bool = False,
    stop_event=None,
    pid_file: str | Path | None = None,
) -> StoryboardOutput:
    candidates = candidates_from_scan(
        scan_result, duration_seconds=duration_seconds, portrait=portrait,
    )
    enriched: list[FrameCandidate] = []
    for candidate in select_frame_candidates(candidates, 48):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("vision storyboard cancelled")
        image = extract_frame(
            video_path,
            candidate.capture_seconds,
            stop_event=stop_event,
            pid_file=pid_file,
        )
        density = measure_edge_density(image)
        enriched.append(
            replace(
                candidate,
                layout_tier=classify_frame_tier(
                    edge_density=density,
                    key_page=candidate.is_key_page,
                ),
                edge_density=density,
                image=image,
            )
        )
    plans = pack_candidates(
        enriched,
        duration_seconds=duration_seconds,
        high_dynamic=high_dynamic,
    )
    return render_storyboard(plans, output_dir)
