from __future__ import annotations

import math
from urllib.parse import urlsplit

import httpx
from io import BytesIO

from PIL import Image

from app.adapters.sources.bilibili import bilibili_session_headers
from app.adapters.vision.frames import frame_dimensions
from app.adapters.vision.score import FrameScorer
from dataclasses import dataclass

from app.adapters.http_client import get_shared_http_client

VIDEOSHOT_API = "https://api.bilibili.com/x/player/videoshot"
DEFAULT_TRUSTED_INTERVAL_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class VideoShotProbe:
    trusted: bool
    reason: str
    average_interval_seconds: float | None
    frame_count: int
    image_urls: tuple[str, ...]
    timestamps: tuple[float, ...] = ()
    grid: tuple[int, int, int, int] = (0, 0, 0, 0)


def inspect_videoshot(
    bvid: str,
    cid: int,
    *,
    cookie: str | None = None,
    client=None,
    max_interval_seconds: float = DEFAULT_TRUSTED_INTERVAL_SECONDS,
) -> VideoShotProbe:
    if not bvid or cid <= 0:
        return VideoShotProbe(False, "missing_video_identity", None, 0, ())
    http = client or get_shared_http_client()
    try:
        response = http.get(
            VIDEOSHOT_API,
            params={"bvid": bvid, "cid": cid, "index": 1},
            headers=bilibili_session_headers(cookie),
            timeout=10.0,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            return VideoShotProbe(False, "api_error", None, 0, ())
        data = payload.get("data") or {}
        raw_indices = data.get("index") or []
        raw_images = data.get("image") or []
        indices = [float(value) for value in raw_indices]
        # The live API can prefix the frame timestamps with a second zero.
        if indices[:2] == [0.0, 0.0]:
            indices = indices[1:]
        images = tuple(str(value) for value in raw_images if value)
        if len(indices) < 2 or not images:
            return VideoShotProbe(False, "insufficient_frames", None, len(indices), images)
        gaps = [right - left for left, right in zip(indices, indices[1:], strict=False)]
        average = sum(gaps) / len(gaps)
        if not math.isfinite(average) or any(not math.isfinite(gap) or gap <= 0 for gap in gaps):
            return VideoShotProbe(False, "invalid_timestamps", None, len(indices), images)
        trusted = average <= max_interval_seconds
        return VideoShotProbe(
            trusted=trusted,
            reason="trusted" if trusted else "sparse_frames",
            average_interval_seconds=average,
            frame_count=len(indices),
            image_urls=images,
            timestamps=tuple(indices),
            grid=tuple(int(data.get(key) or 0) for key in ("img_x_len", "img_y_len", "img_x_size", "img_y_size")),
        )
    except Exception:
        return VideoShotProbe(False, "request_failed", None, 0, ())


def sample_videoshot(
    probe: VideoShotProbe, *, cookie: str | None = None, should_cancel,
) -> float | None:
    """Return the static ratio from a trusted sprite set."""
    columns, rows, width, height = probe.grid
    if not probe.trusted or min(probe.grid) <= 0 or not probe.average_interval_seconds:
        return None
    capacity = columns * rows
    frame_width, frame_height = frame_dimensions(portrait=height > width)
    scorer = FrameScorer(
        fps=1 / probe.average_interval_seconds,
        width=frame_width,
        height=frame_height,
        background_frames=6,
    )
    count = static_count = 0
    try:
        for sheet_number, url in enumerate(probe.image_urls):
            if should_cancel():
                return None
            if url.startswith("//"):
                url = "https:" + url
            host = urlsplit(url)
            if host.scheme not in {"https", "http"} or not (host.hostname or "").endswith(".hdslb.com"):
                return None
            response = get_shared_http_client().get(
                url, timeout=5.0, follow_redirects=False,
                headers=bilibili_session_headers(cookie),
            )
            response.raise_for_status()
            with Image.open(BytesIO(response.content)) as sheet:
                for cell in range(capacity):
                    index = sheet_number * capacity + cell
                    if index >= probe.frame_count:
                        break
                    x, y = cell % columns * width, cell // columns * height
                    if x + width > sheet.width or y + height > sheet.height:
                        return None
                    frame = sheet.crop((x, y, x + width, y + height)).convert("RGB")
                    stamp = probe.timestamps[index]
                    static_count += scorer.score(
                        frame.resize((frame_width, frame_height)).tobytes(), timestamp_seconds=stamp
                    ).score < 4
                    count += 1
            if count == probe.frame_count:
                return static_count / count
    except (OSError, ValueError, RuntimeError, httpx.HTTPError):
        return None
    return None
