from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

from app.adapters.vision.cuts import (
    detect_cut_points,
    integral_threshold,
    scan_video,
    sample_integrated_motion,
)
from app.adapters.vision.frames import FRAME_HEIGHT, FRAME_WIDTH
from app.adapters.vision.score import (
    FrameScorer,
    choose_sampling_fps,
    smoothing_window_frames,
)
from app.paths import resolve_ffmpeg_binary


def _screen_frames(fps: float, duration: float, changes: list[float]):
    colors = ["white", "red", "lime", "blue", "yellow", "magenta"]
    scorer = FrameScorer(
        fps=fps,
        background_frames=smoothing_window_frames(fps, 6),
        smoothing_frames=smoothing_window_frames(fps, 3),
    )
    output = []
    frame_count = int(duration * fps) + 1
    page = 0
    for index in range(frame_count):
        timestamp = index / fps
        while page < len(changes) and timestamp >= changes[page]:
            page += 1
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), colors[page % len(colors)])
        output.append(scorer.score(image.tobytes(), timestamp_seconds=timestamp))
    return output


def test_sampling_rate_tiers_cover_short_long_and_very_long_videos() -> None:
    assert choose_sampling_fps(299, high_dynamic=True) == 12
    assert choose_sampling_fps(299, high_dynamic=False) == 8
    assert choose_sampling_fps(300) == 2
    assert choose_sampling_fps(3599) == 2
    assert choose_sampling_fps(3600) == 1
    assert smoothing_window_frames(12, 6) == 6
    assert smoothing_window_frames(6, 6) == 3
    assert smoothing_window_frames(1, 6) == 1


def test_integral_threshold_scales_with_sampling_rate() -> None:
    assert integral_threshold(12) == 144
    assert integral_threshold(2) == 24
    assert integral_threshold(1) == 12


def test_ppt_2fps_vs_12fps_recall() -> None:
    known_page_changes = [4.0, 9.0, 15.0, 20.0]
    scores_2fps = _screen_frames(2, 24, known_page_changes)
    scores_12fps = _screen_frames(12, 24, known_page_changes)

    cuts_2fps = detect_cut_points(scores_2fps)
    cuts_12fps = detect_cut_points(scores_12fps)
    recalled_2fps = [
        expected
        for expected in known_page_changes
        if any(abs(cut.timestamp_seconds - expected) <= 0.5 for cut in cuts_2fps)
    ]
    recalled_12fps = [
        expected
        for expected in known_page_changes
        if any(abs(cut.timestamp_seconds - expected) <= 1 / 12 for cut in cuts_12fps)
    ]

    assert recalled_2fps == known_page_changes
    assert recalled_12fps == known_page_changes


def test_fastcut_12fps_vs_15fps_cuts() -> None:
    known_page_changes = [index * (2 / 3) for index in range(1, 30)]
    scores_12fps = _screen_frames(12, 20, known_page_changes)
    scores_15fps = _screen_frames(15, 20, known_page_changes)

    cuts_12fps = detect_cut_points(scores_12fps)
    cuts_15fps = detect_cut_points(scores_15fps)

    assert len(cuts_12fps) == len(cuts_15fps)
    assert len(cuts_12fps) == len(known_page_changes)
    assert all(
        abs(left.timestamp_seconds - right.timestamp_seconds) <= 1 / 15
        for left, right in zip(cuts_12fps, cuts_15fps, strict=True)
    )


def test_scan_video_connects_rate_scoring_cuts_and_sampling(monkeypatch) -> None:
    observed = {}
    colors = ["white", "red", "lime", "blue", "yellow", "magenta"]

    def fake_frames(_video_path, *, fps, width, height, stop_event, pid_file):
        observed.update(
            fps=fps, width=width, height=height,
            stop_event=stop_event, pid_file=pid_file,
        )
        for index in range(12):
            color = colors[index // 3]
            yield Image.new("RGB", (width, height), color).tobytes()

    monkeypatch.setattr("app.adapters.vision.cuts.iter_rgb_frames", fake_frames)

    result = scan_video(
        "clip.mp4",
        duration_seconds=240,
        high_dynamic=True,
        semantic_segments=[(0, 60), (60, 120)],
        stop_event="cancel-token",
        pid_file="ffmpeg.pid",
    )

    assert observed == {
        "fps": 12, "width": FRAME_WIDTH, "height": FRAME_HEIGHT,
        "stop_event": "cancel-token", "pid_file": "ffmpeg.pid",
    }
    assert result.sample_fps == 12
    assert len(result.frame_scores) == 12
    assert result.cut_points
    assert all(point.source == "semantic" for point in result.sample_points)


def test_static_video_zero_cuts_and_samples() -> None:
    scorer = FrameScorer(fps=12)
    still = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), "white").tobytes()
    scores = [
        scorer.score(still, timestamp_seconds=index / 12)
        for index in range(12 * 60)
    ]

    assert detect_cut_points(scores) == []
    assert sample_integrated_motion(scores, duration_seconds=60, fps=12) == []


def test_semantic_ranges_take_precedence_over_thirty_second_fallback() -> None:
    scores = _screen_frames(2, 70, [10, 20, 40, 55])
    semantic_segments = [(0, 30), (30, 60), (60, 70)]

    samples = sample_integrated_motion(
        scores,
        duration_seconds=70,
        fps=2,
        semantic_segments=semantic_segments,
    )

    assert all(0 <= point.timestamp_seconds <= 70 for point in samples)
    assert sample_integrated_motion(scores, duration_seconds=70, fps=2)


@pytest.mark.skipif(os.name != "nt", reason="Windows process-tree cleanup assertion")
@pytest.mark.parametrize("operation", ("probe", "storyboard"))
def test_cancel_kills_ffmpeg_tree_within_3s(tmp_path: Path, monkeypatch, operation) -> None:
    from app.adapters.vision import worker
    ffmpeg = resolve_ffmpeg_binary("ffmpeg")
    if not ffmpeg:
        pytest.skip("packaged FFmpeg is unavailable")
    video = tmp_path / "long-static.mp4"
    generated = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=640x360:r=24",
            "-t",
            "300",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if generated.returncode != 0:
        pytest.skip("FFmpeg test-video generation is unavailable")

    temp_root = tmp_path / "worker-temp"
    temp_root.mkdir()
    monkeypatch.setattr(worker.tempfile, "gettempdir", lambda: str(temp_root))
    ffmpeg_pids: list[int] = []
    cancellation_requested_at: float | None = None

    def should_cancel() -> bool:
        nonlocal cancellation_requested_at
        pattern = "knowledge-vision-*/ffmpeg.pid" if operation == "probe" else "ffmpeg.pid"
        for pid_file in temp_root.glob(pattern):
            ffmpeg_pids.append(int(pid_file.read_text(encoding="ascii")))
            cancellation_requested_at = time.monotonic()
            return True
        return False

    with pytest.raises(worker.VisionWorkerCancelled):
        if operation == "probe":
            worker.run_probe_isolated(video, fps=1, timeout_seconds=30, should_cancel=should_cancel)
        else:
            worker.run_storyboard_isolated(video, 300, False, temp_root, should_cancel=should_cancel)

    assert cancellation_requested_at is not None
    assert time.monotonic() - cancellation_requested_at < 3
    assert ffmpeg_pids
    if operation == "probe":
        assert list(temp_root.iterdir()) == []
    video.unlink()  # Windows rejects deletion while any FFmpeg handle is open.
    for pid in ffmpeg_pids:
        listing = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        assert str(pid) not in listing.stdout
