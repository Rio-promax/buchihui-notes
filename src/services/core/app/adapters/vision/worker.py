from __future__ import annotations

import multiprocessing as mp
import os
import shutil
import tempfile
from pathlib import Path
from time import monotonic

from app.adapters.vision.frames import terminate_process_tree
from app.adapters.vision.probe import ProbeResult, probe_video

def _storyboard_process_entry(
    connection, video_path, duration, high_dynamic, workspace, portrait, stop_event,
):
    from app.adapters.vision.cuts import scan_video
    from app.adapters.vision.sheet import build_storyboard

    try:
        pid_file = workspace / "ffmpeg.pid"
        scan = scan_video(video_path, duration_seconds=duration, high_dynamic=high_dynamic,
                          portrait=portrait, stop_event=stop_event, pid_file=pid_file)
        output = build_storyboard(video_path, scan, duration, workspace, high_dynamic=high_dynamic,
                                  portrait=portrait, stop_event=stop_event, pid_file=pid_file)
        connection.send({"ok": True, "result": output})
    except Exception as error:
        connection.send({"ok": False, "error": str(error)})
    finally:
        connection.close()


def run_storyboard_isolated(
    video_path, duration, high_dynamic, workspace, *, portrait=False, should_cancel,
):
    return _run_vision_process(
        _storyboard_process_entry, (str(video_path), duration, high_dynamic, workspace, portrait),
        workspace, timeout_seconds=None, should_cancel=should_cancel,
    )


def _source_process_entry(connection, operation, args, stop_event):
    from app.adapters.vision.bilibili_videoshot import inspect_videoshot, sample_videoshot
    from app.adapters.vision.download import download_video

    try:
        if operation == "videoshot":
            bvid, cid, *cookie_args = args
            cookie = cookie_args[0] if cookie_args else None
            probe = inspect_videoshot(bvid, cid, cookie=cookie)
            result = sample_videoshot(
                probe, cookie=cookie, should_cancel=stop_event.is_set,
            )
        else:
            result = download_video(*args, should_cancel=stop_event.is_set)
        connection.send({"ok": True, "result": result})
    except Exception as error:
        connection.send({"ok": False, "error": str(error)})
    finally:
        connection.close()


def run_vision_source_isolated(operation, args, workspace, *, should_cancel):
    return _run_vision_process(
        _source_process_entry, (operation, args), workspace,
        timeout_seconds=None, should_cancel=should_cancel,
    )


VISION_TEMP_PREFIX = "knowledge-vision-"


class VisionWorkerCancelled(RuntimeError):
    """Raised after a probe worker was cancelled and fully reaped."""


class VisionWorkerTimeout(TimeoutError):
    """Raised after the configured probe budget was exhausted."""


class VisionWorkerError(RuntimeError):
    """Raised when the isolated probe worker fails or exits without a result."""


def cleanup_stale_vision_tempdirs(root: str | Path | None = None) -> None:
    temp_root = Path(root) if root is not None else Path(tempfile.gettempdir())
    if not temp_root.is_dir():
        return
    for candidate in temp_root.glob(f"{VISION_TEMP_PREFIX}*"):
        if candidate.is_dir():
            try:
                shutil.rmtree(candidate)
            except OSError:
                continue


def _vision_probe_process_entry(connection, video_path, fps, temp_dir, stop_event) -> None:
    try:
        result = probe_video(video_path, fps=fps, stop_event=stop_event, temp_dir=temp_dir)
        connection.send({"ok": True, "result": result.to_dict()})
    except BaseException as error:
        try:
            connection.send({"ok": False, "error": str(error).strip() or type(error).__name__})
        except (BrokenPipeError, OSError):
            pass
    finally:
        connection.close()


def run_probe_isolated(
    video_path: str | Path,
    *,
    fps: float = 1.0,
    timeout_seconds: float = 45.0,
    should_cancel=None,
) -> ProbeResult:
    """Run decoding in a spawn worker and reap FFmpeg before deleting its temp directory."""

    with tempfile.TemporaryDirectory(prefix=VISION_TEMP_PREFIX) as temp_dir:
        result = _run_vision_process(
            _vision_probe_process_entry, (str(video_path), fps, temp_dir), Path(temp_dir),
            timeout_seconds=timeout_seconds, should_cancel=should_cancel,
        )
        return ProbeResult(**result)


def _run_vision_process(entry, args, workspace, *, timeout_seconds, should_cancel):
    context = mp.get_context("spawn")
    parent_connection, child_connection = context.Pipe(duplex=False)
    stop_event = context.Event()
    process = context.Process(
        target=entry,
        args=(child_connection, *args, stop_event),
        name="vision-worker",
        daemon=False,
    )
    try:
        process.start()
    except Exception:
        child_connection.close()
        parent_connection.close()
        raise
    child_connection.close()
    deadline = monotonic() + max(0.1, timeout_seconds) if timeout_seconds is not None else None
    try:
        while True:
            if should_cancel is not None and should_cancel():
                raise VisionWorkerCancelled("vision probe cancelled")
            remaining = deadline - monotonic() if deadline is not None else 0.05
            if remaining <= 0:
                raise VisionWorkerTimeout("vision probe exceeded its time budget")
            if parent_connection.poll(min(0.05, remaining)):
                payload = parent_connection.recv()
                if payload.get("ok") is not True:
                    raise VisionWorkerError(str(payload.get("error") or "vision worker failed"))
                return payload["result"]
            if not process.is_alive():
                if parent_connection.poll(0):
                    continue
                raise VisionWorkerError("vision worker exited without a result")
    finally:
        if process.is_alive():
            stop_event.set()
        _stop_vision_process(process, workspace / "ffmpeg.pid")
        parent_connection.close()


def _stop_vision_process(process, ffmpeg_pid_file: Path) -> None:
    try:
        ffmpeg_pid = int(ffmpeg_pid_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        ffmpeg_pid = None
    if ffmpeg_pid is not None:
        terminate_process_tree(ffmpeg_pid)
    process.join(timeout=0.15)
    if process.is_alive():
        if os.name == "nt":
            terminate_process_tree(process.pid)
        else:
            process.terminate()
        process.join(timeout=0.25)
    if process.is_alive():
        if os.name == "nt":
            terminate_process_tree(process.pid)
        else:
            process.kill()
        process.join()
    else:
        process.join()
