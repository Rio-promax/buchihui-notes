from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from app.adapters.sources.bilibili import bilibili_session_headers

MAX_VISION_DOWNLOAD_BYTES = 250 * 1024 * 1024
VIDEO_FORMAT_SELECTOR = (
    "bestvideo[height<=480][vcodec!^=av01][vcodec!^=av1]/"
    "bestvideo[height<=480]/"
    "worstvideo[height>=360][vcodec!^=av01][vcodec!^=av1]/"
    "worstvideo[height>=360]/worstvideo/worst"
)


@dataclass(frozen=True, slots=True)
class DownloadResult:
    status: str
    video_path: Path | None
    format_id: str | None
    expected_bytes: int | None
    downloaded_bytes: int


def select_video_format(youtube_dl, info: dict) -> dict:
    selector = youtube_dl.build_format_selector(VIDEO_FORMAT_SELECTOR)
    selected = list(
        selector(
            {
                "formats": info.get("formats") or [],
                "incomplete_formats": False,
            }
        )
    )
    if not selected:
        raise DownloadError("no compatible video format")
    return selected[0]


def download_video(
    url: str,
    temp_dir: str | Path,
    cookie: str | None = None,
    *,
    max_bytes: int = MAX_VISION_DOWNLOAD_BYTES,
    should_cancel=None,
) -> DownloadResult:
    """Download one video-only stream with preflight and live byte limits."""

    directory = Path(temp_dir)
    directory.mkdir(parents=True, exist_ok=True)
    over_limit = False

    def progress_hook(status: dict) -> None:
        nonlocal over_limit
        if should_cancel is not None and should_cancel():
            raise DownloadError("vision video download cancelled")
        downloaded = int(status.get("downloaded_bytes") or 0)
        if status.get("status") == "downloading" and downloaded > max_bytes:
            over_limit = True
            raise DownloadError("vision video download exceeded the configured byte limit")

    options = {
        "format": VIDEO_FORMAT_SELECTOR,
        "outtmpl": str(directory / "video.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "progress_hooks": [progress_hook],
        "socket_timeout": 15,
        "retries": 3,
        "http_headers": bilibili_session_headers(cookie),
    }
    try:
        with YoutubeDL(options) as youtube_dl:
            info = youtube_dl.extract_info(url, download=False)
            selected = select_video_format(youtube_dl, info)
            expected = selected.get("filesize") or selected.get("filesize_approx")
            expected_bytes = int(expected) if expected is not None else None
            if expected_bytes is not None and expected_bytes > max_bytes:
                _remove_video_fragments(directory)
                return DownloadResult("skipped_oversize", None, selected.get("format_id"), expected_bytes, 0)
            result = youtube_dl.process_ie_result(info, download=True)
            video_path = Path(result.get("filepath") or youtube_dl.prepare_filename(result))
            if not video_path.is_file():
                raise DownloadError("yt-dlp completed without a video file")
            downloaded_bytes = video_path.stat().st_size
            if downloaded_bytes > max_bytes:
                over_limit = True
                raise DownloadError("vision video download exceeded the configured byte limit")
            return DownloadResult(
                "downloaded",
                video_path,
                selected.get("format_id"),
                expected_bytes,
                downloaded_bytes,
            )
    except Exception:
        if over_limit:
            _remove_video_fragments(directory)
            return DownloadResult("skipped_oversize", None, None, None, 0)
        raise


def _remove_video_fragments(directory: Path) -> None:
    for candidate in directory.glob("video.*"):
        if candidate.is_file():
            try:
                candidate.unlink()
            except OSError:
                continue
