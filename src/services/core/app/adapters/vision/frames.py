from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path

from app.paths import resolve_ffmpeg_binary

FRAME_WIDTH = 64
FRAME_HEIGHT = 36
FRAME_BYTES = FRAME_WIDTH * FRAME_HEIGHT * 3


def frame_dimensions(*, portrait: bool = False) -> tuple[int, int]:
    return (FRAME_HEIGHT, FRAME_WIDTH) if portrait else (FRAME_WIDTH, FRAME_HEIGHT)


class FrameExtractionCancelled(RuntimeError):
    """Raised when a probe worker is asked to stop its active FFmpeg process."""


def iter_rgb_frames(
    video_path: str | Path,
    *,
    fps: float = 1.0,
    width: int = FRAME_WIDTH,
    height: int = FRAME_HEIGHT,
    stop_event=None,
    pid_file: str | Path | None = None,
) -> Iterator[bytes]:
    """Yield low-resolution RGB24 frames scaled to the requested orientation."""

    ffmpeg = resolve_ffmpeg_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is unavailable")
    if fps <= 0:
        raise ValueError("fps must be positive")
    frame_bytes = width * height * 3

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-threads",
        "0",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps:g},scale={width}:{height}:flags=fast_bilinear",
        "-an",
        "-sn",
        "-dn",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=frame_bytes,
        start_new_session=os.name != "nt",
        creationflags=creationflags,
    )
    if pid_file is not None:
        Path(pid_file).write_text(str(process.pid), encoding="ascii")

    try:
        assert process.stdout is not None
        while True:
            if stop_event is not None and stop_event.is_set():
                terminate_process_tree(process)
                raise FrameExtractionCancelled("frame extraction cancelled")
            frame = process.stdout.read(frame_bytes)
            if not frame:
                break
            if len(frame) != frame_bytes:
                raise RuntimeError(f"FFmpeg returned an incomplete RGB frame ({len(frame)} bytes)")
            yield frame
        return_code = process.wait()
        if return_code != 0:
            stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
            raise RuntimeError(stderr.strip() or f"FFmpeg exited with code {return_code}")
    finally:
        if process.poll() is None:
            terminate_process_tree(process)
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        if pid_file is not None:
            Path(pid_file).unlink(missing_ok=True)


def terminate_process_tree(process_or_pid) -> None:
    """Stop FFmpeg and any child processes before its owning temp directory is removed."""

    pid = process_or_pid if isinstance(process_or_pid, int) else process_or_pid.pid
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=2,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        if not isinstance(process_or_pid, int):
            try:
                process_or_pid.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                process_or_pid.wait()
