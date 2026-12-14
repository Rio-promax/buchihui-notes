from __future__ import annotations

from pathlib import Path
import pytest
import app.adapters.sources.xiaohongshu as xhs
import app.adapters.sources.local_media as local_media

from app.adapters.sources.xiaohongshu import (
    XhsVideoDownloadError,
    cleanup_xhs_video,
    download_xhs_video,
    prepare_xhs_note,
)
from app.domain.models import ContentKind


def test_empty_body_photo_note_uses_images_as_its_only_source(tmp_path: Path) -> None:
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12",
        title="",
        author=None,
        text="",
        image_urls=["https://sns-webpic-qc.xhscdn.com/photo.jpg"],
        image_output_dir=tmp_path,
        image_fetcher=lambda _url, _timeout: b"not-needed-by-this-test",
    )

    assert source.kind is ContentKind.IMAGE
    assert source.transcript is None
    assert source.content_hash is None
    assert source.title
    assert source.summary_image_fallback == "image_download_failed"


class _StreamResponse:
    def __init__(self, *, status_code: int, headers: dict[str, str], chunks: tuple[bytes, ...] = ()):
        self.status_code = status_code
        self.headers = headers
        self._chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP failure")

    def iter_bytes(self):
        yield from self._chunks


class _StreamClient:
    def __init__(self, responses: dict[str, _StreamResponse]):
        self.responses = responses
        self.requested: list[str] = []

    def stream(self, _method, url, **_kwargs):
        self.requested.append(url)
        return self.responses[url]


def test_xhs_video_download_streams_under_limit_and_cleans_temp_file(tmp_path: Path, monkeypatch) -> None:
    url = "https://sns-video-bd.xhscdn.com/video.mp4"
    client = _StreamClient({url: _StreamResponse(status_code=200, headers={"content-length": "6"}, chunks=(b"abc", b"def"))})
    monkeypatch.setattr(xhs, "get_shared_http_client", lambda: client)
    monkeypatch.setattr(xhs, "XHS_VIDEO_MAX_DOWNLOAD_BYTES", 6)

    path = download_xhs_video(url, output_dir=tmp_path)

    assert path.read_bytes() == b"abcdef"
    assert client.requested == [url]
    cleanup_xhs_video(path)
    assert not path.parent.exists()


def test_xhs_video_download_limit_is_exactly_250_mib() -> None:
    assert xhs.XHS_VIDEO_MAX_DOWNLOAD_BYTES == 262_144_000


def test_xhs_video_download_rejects_over_limit_and_cleans_partial_file(tmp_path: Path, monkeypatch) -> None:
    url = "https://sns-video-bd.xhscdn.com/video.mp4"
    client = _StreamClient({url: _StreamResponse(status_code=200, headers={}, chunks=(b"123456", b"78901"))})
    monkeypatch.setattr(xhs, "get_shared_http_client", lambda: client)
    monkeypatch.setattr(xhs, "XHS_VIDEO_MAX_DOWNLOAD_BYTES", 10)

    with pytest.raises(XhsVideoDownloadError, match="250 MiB"):
        download_xhs_video(url, output_dir=tmp_path)

    assert not list(tmp_path.iterdir())


def test_xhs_video_download_rejects_untrusted_redirect_before_requesting_it(tmp_path: Path, monkeypatch) -> None:
    url = "https://sns-video-bd.xhscdn.com/video.mp4"
    malicious = "https://evil.example/video.mp4"
    client = _StreamClient({url: _StreamResponse(status_code=302, headers={"location": malicious})})
    monkeypatch.setattr(xhs, "get_shared_http_client", lambda: client)

    with pytest.raises(XhsVideoDownloadError, match="重定向地址不在允许范围"):
        download_xhs_video(url, output_dir=tmp_path)

    assert client.requested == [url]
    assert not list(tmp_path.iterdir())


def test_pure_video_note_is_deferred_as_video_without_hash_or_transcript() -> None:
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd34",
        title="视频笔记",
        author="作者",
        text="",
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
    )

    assert source.kind is ContentKind.VIDEO
    assert source.transcript is None
    assert source.content_hash is None


def test_captioned_video_note_keeps_video_identity_and_caption() -> None:
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd56",
        title="配文视频",
        author="作者",
        text="配文中的步骤。",
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
    )

    assert source.kind is ContentKind.VIDEO
    assert "配文中的步骤。" in " ".join(segment.text for segment in source.transcript.segments)
    assert source.source_url == "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd56"


def test_probe_media_duration_exposes_existing_ffprobe_result(monkeypatch, tmp_path: Path) -> None:
    media_path = tmp_path / "sample.mp4"
    media_path.write_bytes(b"fixture")
    monkeypatch.setattr(local_media, "_probe_duration", lambda path: 37.5 if path == media_path else None)

    assert local_media.probe_media_duration(media_path) == 37.5
