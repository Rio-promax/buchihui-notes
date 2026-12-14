"""Normalize one Xiaohongshu note read from the embedded browser."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from app.adapters.http_client import get_shared_http_client

from app.adapters.sources.prepared import PreparedSource
from app.domain.models import ContentKind, SourcePlatform
from app.knowledge.transcript import transcript_from_text

logger = logging.getLogger(__name__)

XHS_MAX_IMAGES = 9
XHS_SINGLE_IMAGE_MAX_SIDE = 768
XHS_STITCHED_MAX_SIDE = 2048
XHS_IMAGE_JPEG_QUALITY = 80
XHS_IMAGE_GRID_GAP = 12
XHS_IMAGE_DOWNLOAD_TIMEOUT_SECONDS = 15.0
XHS_IMAGE_MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
XHS_VIDEO_MAX_DOWNLOAD_BYTES = 262_144_000
XHS_VIDEO_DOWNLOAD_TIMEOUT_SECONDS = 600.0
_ALLOWED_XHS_IMAGE_HOST_SUFFIXES = ("xhscdn.com", "xiaohongshu.com")
_XHS_IMAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.xiaohongshu.com/",
}


class XiaohongshuSourceError(ValueError):
    pass


class XhsVideoDownloadError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class XhsPreparedImage:
    path: str
    source_image_count: int
    downloaded_image_count: int
    stitched: bool
    width: int
    height: int
    byte_size: int

    def to_metadata(self) -> dict[str, object]:
        return {
            "source_image_count": self.source_image_count,
            "downloaded_image_count": self.downloaded_image_count,
            "stitched": self.stitched,
            "width": self.width,
            "height": self.height,
            "byte_size": self.byte_size,
        }


def _is_allowed_xhs_image_url(url: str) -> bool:
    candidate = (url or "").strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return False
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _ALLOWED_XHS_IMAGE_HOST_SUFFIXES
    )


def normalize_xhs_image_urls(
    image_urls: Sequence[str] | None, *, max_images: int = XHS_MAX_IMAGES
) -> list[str]:
    if not image_urls:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in image_urls:
        if not isinstance(raw, str):
            continue
        url = raw.strip()
        if url.startswith("//"):
            url = f"https:{url}"
        if not _is_allowed_xhs_image_url(url) or url in seen:
            continue
        seen.add(url)
        result.append(url)
        if len(result) >= max_images:
            break
    return result


def normalize_xhs_video_url(url: str | None) -> str | None:
    candidate = (url or "").strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return None
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or not any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _ALLOWED_XHS_IMAGE_HOST_SUFFIXES
    ):
        return None
    return candidate


def download_xhs_video(
    url: str,
    *,
    output_dir: Path | None = None,
    timeout_seconds: float = XHS_VIDEO_DOWNLOAD_TIMEOUT_SECONDS,
) -> Path:
    current_url = normalize_xhs_video_url(url)
    if current_url is None:
        raise XhsVideoDownloadError("小红书视频地址不在允许范围")

    output_root = Path(tempfile.mkdtemp(prefix="knowledge-xhs-video-", dir=output_dir))
    target = output_root / "source.mp4"
    total = 0
    try:
        client = get_shared_http_client()
        for redirect_count in range(6):
            with client.stream(
                "GET",
                current_url,
                headers=_XHS_IMAGE_HEADERS,
                timeout=timeout_seconds,
                follow_redirects=False,
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    redirected_url = normalize_xhs_video_url(
                        urljoin(current_url, response.headers.get("location", ""))
                    )
                    if redirected_url is None:
                        raise XhsVideoDownloadError("小红书视频重定向地址不在允许范围")
                    if redirect_count == 5:
                        raise XhsVideoDownloadError("小红书视频重定向次数过多")
                    current_url = redirected_url
                    continue

                response.raise_for_status()
                content_length = response.headers.get("content-length")
                try:
                    declared_size = int(content_length) if content_length else 0
                except ValueError:
                    declared_size = 0
                if declared_size > XHS_VIDEO_MAX_DOWNLOAD_BYTES:
                    raise XhsVideoDownloadError("小红书视频超过 250 MiB 上限")
                with target.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > XHS_VIDEO_MAX_DOWNLOAD_BYTES:
                            raise XhsVideoDownloadError("小红书视频超过 250 MiB 上限")
                        handle.write(chunk)
                break
        else:
            raise XhsVideoDownloadError("小红书视频重定向次数过多")
        if total == 0:
            raise XhsVideoDownloadError("小红书视频内容为空")
        return target
    except XhsVideoDownloadError:
        shutil.rmtree(output_root, ignore_errors=True)
        raise
    except (httpx.HTTPError, OSError, ValueError) as error:
        shutil.rmtree(output_root, ignore_errors=True)
        raise XhsVideoDownloadError("小红书视频下载失败，请重新导入") from None


def cleanup_xhs_video(path: str | Path | None) -> None:
    if not path:
        return
    try:
        target = Path(path)
        if target.parent.name.startswith("knowledge-xhs-video-"):
            shutil.rmtree(target.parent, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
    except OSError:
        pass


def _fetch_xhs_image_bytes(url: str, timeout_seconds: float) -> bytes:
    with get_shared_http_client().stream(
        "GET",
        url,
        headers=_XHS_IMAGE_HEADERS,
        timeout=timeout_seconds,
        follow_redirects=True,
    ) as response:
        response.raise_for_status()
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > XHS_IMAGE_MAX_DOWNLOAD_BYTES:
                raise ValueError("小红书图片超过单张体积上限")
            chunks.append(chunk)
    return b"".join(chunks)


def downscale_xhs_image(
    image_bytes: bytes,
    *,
    max_side: int = XHS_SINGLE_IMAGE_MAX_SIDE,
):
    """Step 1: decode and downscale one Xiaohongshu image without cropping."""
    from PIL import Image, ImageOps

    with Image.open(BytesIO(image_bytes)) as opened:
        image = ImageOps.exif_transpose(opened)
        if image.mode in {"RGBA", "LA"} or (
            image.mode == "P" and "transparency" in image.info
        ):
            rgba = image.convert("RGBA")
            canvas = Image.new("RGB", rgba.size, (255, 255, 255))
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            rgb = canvas
        else:
            rgb = image.convert("RGB")

    width, height = rgb.size
    longest = max(width, height)
    if longest > max_side and max_side > 0:
        scale = max_side / float(longest)
        new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
        rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
    return rgb


def stitch_xhs_images(
    images: Sequence[object],
    *,
    max_images: int = XHS_MAX_IMAGES,
    max_canvas_side: int = XHS_STITCHED_MAX_SIDE,
    jpeg_quality: int = XHS_IMAGE_JPEG_QUALITY,
    gap: int = XHS_IMAGE_GRID_GAP,
) -> tuple[bytes, int, int, bool]:
    """Step 2: stitch multiple downscaled images into one grid JPEG (2-3 cols, up to 9)."""
    from PIL import Image

    selected = list(images[:max_images])
    if not selected:
        raise ValueError("没有可拼接的小红书图片")

    if len(selected) == 1:
        canvas = selected[0]
        stitched = False
    else:
        cols = 2 if len(selected) <= 4 else 3
        rows = [selected[i : i + cols] for i in range(0, len(selected), cols)]
        cell_w = max(img.width for img in selected)
        row_heights = [max(img.height for img in row) for row in rows]
        total_w = cols * cell_w + (cols - 1) * gap
        total_h = sum(row_heights) + (len(rows) - 1) * gap
        canvas = Image.new("RGB", (total_w, total_h), (255, 255, 255))
        y = 0
        for row, row_h in zip(rows, row_heights):
            for col_idx, img in enumerate(row):
                x = col_idx * (cell_w + gap) + (cell_w - img.width) // 2
                y_offset = y + (row_h - img.height) // 2
                canvas.paste(img, (x, y_offset))
            y += row_h + gap
        stitched = True

    longest = max(canvas.width, canvas.height)
    if longest > max_canvas_side and max_canvas_side > 0:
        scale = max_canvas_side / float(longest)
        new_size = (
            max(1, int(round(canvas.width * scale))),
            max(1, int(round(canvas.height * scale))),
        )
        canvas = canvas.resize(new_size, Image.Resampling.LANCZOS)

    buffer = BytesIO()
    canvas.save(buffer, format="JPEG", quality=jpeg_quality, optimize=True)
    return buffer.getvalue(), canvas.width, canvas.height, stitched


def download_and_prepare_xhs_image(
    image_urls: Sequence[str] | None,
    *,
    output_dir: Path,
    max_images: int = XHS_MAX_IMAGES,
    timeout_seconds: float = XHS_IMAGE_DOWNLOAD_TIMEOUT_SECONDS,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> tuple[XhsPreparedImage | None, str | None]:
    """Download XHS note images, downscale each, stitch into one JPEG, and stage to disk."""
    urls = normalize_xhs_image_urls(image_urls, max_images=max_images)
    if not urls:
        return None, None

    fetch = fetcher or _fetch_xhs_image_bytes
    downscaled = []
    for url in urls:
        try:
            raw = fetch(url, timeout_seconds)
            downscaled.append(downscale_xhs_image(raw))
        except (httpx.HTTPError, TimeoutError, OSError, ValueError) as error:
            logger.warning("xhs-image download/decode failed type=%s", type(error).__name__)
        except Exception as error:
            logger.warning("xhs-image unexpected error type=%s", type(error).__name__)

    if not downscaled:
        return None, "image_download_failed"

    try:
        jpeg_bytes, width, height, stitched = stitch_xhs_images(
            downscaled, max_images=max_images
        )
    except Exception as error:
        logger.warning("xhs-image stitch failed: %s", error)
        return None, "image_stitch_failed"

    output_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(jpeg_bytes).hexdigest()[:16]
    target = output_dir / f"xhs_{digest}.jpg"
    fd, tmp_name = tempfile.mkstemp(dir=output_dir, prefix=".xhs_img_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(jpeg_bytes)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return (
        XhsPreparedImage(
            path=str(target),
            source_image_count=len(urls),
            downloaded_image_count=len(downscaled),
            stitched=stitched,
            width=width,
            height=height,
            byte_size=len(jpeg_bytes),
        ),
        None,
    )


def xhs_note_urls(url: str) -> tuple[str, str | None]:
    source_url = url.strip()
    try:
        parsed = urlparse(source_url)
    except ValueError:
        parsed = None
    route = None
    if parsed and parsed.scheme == "https" and parsed.netloc.lower() in {
        "www.xiaohongshu.com", "xiaohongshu.com",
    } and not any(character.isspace() for character in source_url):
        route = re.fullmatch(
            r"/(?:explore|user/profile/[A-Za-z0-9_-]+)/([A-Za-z0-9]{10,40})/?",
            parsed.path,
        )
    if not route:
        raise XiaohongshuSourceError("小红书笔记链接无效")
    canonical_url = f"https://www.xiaohongshu.com/explore/{route[1]}"
    access_url = source_url if parse_qs(parsed.query).get("xsec_token") else None
    return canonical_url, access_url


def prepare_xhs_note(
    *,
    url: str,
    title: str,
    author: str | None,
    text: str,
    thumbnail_url: str | None = None,
    image_urls: Sequence[str] | None = None,
    video_url: str | None = None,
    image_output_dir: Path | None = None,
    image_fetcher: Callable[[str, float], bytes] | None = None,
    language: str | None = None,
) -> PreparedSource:
    canonical_url, access_url = xhs_note_urls(url)
    normalized_text = (text or "").strip()
    normalized_video_url = normalize_xhs_video_url(video_url)
    normalized_images = normalize_xhs_image_urls(image_urls)
    if not normalized_text and not normalized_video_url and not normalized_images and not normalize_xhs_image_urls([thumbnail_url]):
        raise XiaohongshuSourceError("小红书笔记正文和媒体均为空")
    is_video_note = bool(normalized_video_url)
    is_media_only = not normalized_text
    normalized_title = (title or "").strip() or (
        normalized_text.splitlines()[0][:200]
        if normalized_text
        else "小红书视频" if is_video_note else "小红书图片"
    )

    prepared_image: XhsPreparedImage | None = None
    fallback_reason: str | None = None
    image_sources: Sequence[str] | None = image_urls
    if is_media_only and is_video_note:
        image_sources = [thumbnail_url] if normalize_xhs_image_urls([thumbnail_url]) else normalized_images[:1]
    elif is_media_only and not normalized_images:
        image_sources = [thumbnail_url]
    if (not is_video_note or is_media_only) and image_sources and image_output_dir is not None:
        prepared_image, fallback_reason = download_and_prepare_xhs_image(
            image_sources,
            output_dir=image_output_dir,
            fetcher=image_fetcher,
        )
    elif is_media_only:
        fallback_reason = "cover_unavailable" if is_video_note else "image_unavailable"

    return PreparedSource(
        kind=(
            ContentKind.VIDEO if is_video_note
            else ContentKind.ARTICLE if normalized_text
            else ContentKind.IMAGE
        ),
        title=normalized_title,
        transcript=transcript_from_text(normalized_text, language=language) if normalized_text else None,
        content_hash=hashlib.sha256(normalized_text.encode("utf-8")).hexdigest() if normalized_text else None,
        source_path=None,
        source_url=canonical_url,
        access_url=access_url,
        acquisition_method="xiaohongshu_embedded_browser",
        platform=SourcePlatform.XIAOHONGSHU,
        author=(author or "").strip() or None,
        thumbnail_url=(thumbnail_url or "").strip() or None,
        summary_image_path=prepared_image.path if prepared_image else None,
        summary_image_is_temp=prepared_image is not None,
        summary_image_meta=prepared_image.to_metadata() if prepared_image else None,
        summary_image_fallback=fallback_reason,
    )
