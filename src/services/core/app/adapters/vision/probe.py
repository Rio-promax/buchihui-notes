from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

from app.adapters.vision.frames import frame_dimensions, iter_rgb_frames
from app.adapters.vision.score import FrameScorer
from app.paths import resolve_ffmpeg_binary


class ProbeError(RuntimeError):
    """Raised when packaged ffprobe cannot describe a video file."""


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration_seconds: float
    width: int
    height: int
    frame_rate: float
    video_codec: str | None
    has_audio: bool


@dataclass(frozen=True, slots=True)
class ProbeResult:
    duration_seconds: float
    width: int
    height: int
    frame_rate: float
    video_codec: str | None
    has_audio: bool
    sample_fps: float
    sampled_frames: int
    static_ratio: float
    rough_cut_count: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def probe_media(video_path: str | Path, *, timeout_seconds: float = 30.0) -> MediaInfo:
    ffprobe = resolve_ffmpeg_binary("ffprobe")
    if not ffprobe:
        raise ProbeError("ffprobe is unavailable")
    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout_seconds,
    )
    if completed.returncode != 0:
        raise ProbeError(completed.stderr.strip() or "ffprobe failed")
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, json.JSONDecodeError) as error:
        raise ProbeError("ffprobe returned invalid JSON") from error
    streams = payload.get("streams") or []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    if video is None:
        raise ProbeError("video stream not found")
    audio = any(stream.get("codec_type") == "audio" for stream in streams)
    duration_value = (payload.get("format") or {}).get("duration") or video.get("duration")
    try:
        duration = float(duration_value)
    except (TypeError, ValueError) as error:
        raise ProbeError("video duration is unavailable") from error
    rate_value = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
    try:
        frame_rate = float(Fraction(rate_value))
    except (ValueError, ZeroDivisionError):
        frame_rate = 0.0
    return MediaInfo(
        duration_seconds=duration,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        frame_rate=frame_rate,
        video_codec=video.get("codec_name"),
        has_audio=audio,
    )


def probe_video(
    video_path: str | Path,
    *,
    fps: float = 1.0,
    stop_event=None,
    temp_dir: str | Path | None = None,
) -> ProbeResult:
    media = probe_media(video_path)
    width, height = frame_dimensions(portrait=media.height > media.width)
    pid_file = Path(temp_dir) / "ffmpeg.pid" if temp_dir is not None else None
    scorer = FrameScorer(fps=fps, width=width, height=height, background_frames=6)
    static_count = 0
    rough_cut_count = 0
    frame_count = 0
    for frame_count, rgb in enumerate(
        iter_rgb_frames(
            video_path, fps=fps, width=width, height=height,
            stop_event=stop_event, pid_file=pid_file,
        ),
        start=1,
    ):
        result = scorer.score(rgb, timestamp_seconds=(frame_count - 1) / fps)
        static_count += result.score < 4
        rough_cut_count += result.score >= 12
    return ProbeResult(
        duration_seconds=media.duration_seconds,
        width=media.width,
        height=media.height,
        frame_rate=media.frame_rate,
        video_codec=media.video_codec,
        has_audio=media.has_audio,
        sample_fps=fps,
        sampled_frames=frame_count,
        static_ratio=static_count / frame_count if frame_count else 0.0,
        rough_cut_count=rough_cut_count,
    )
