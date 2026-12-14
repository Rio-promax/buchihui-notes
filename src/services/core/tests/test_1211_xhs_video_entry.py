from __future__ import annotations

from app.adapters.sources.xiaohongshu import XiaohongshuSourceError, prepare_xhs_note
from app.api.schemas import LocalImportRequest
from app.domain.models import ContentKind


def test_local_import_vision_option_is_opt_in() -> None:
    default_request = LocalImportRequest(text="图文正文")
    assert getattr(default_request, "vision_enabled", None) is False

    try:
        enabled_request = LocalImportRequest.model_validate({"text": "视频正文", "vision_enabled": True})
    except ValueError:
        enabled_request = None

    assert enabled_request is not None, "本地导入请求应接受当次视觉选择"
    assert enabled_request.vision_enabled is True


def test_empty_caption_xhs_video_is_prepared_as_video() -> None:
    try:
        source = prepare_xhs_note(
            url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd34",
            title="视频笔记",
            author="作者",
            text="",
            video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        )
    except XiaohongshuSourceError:
        source = None

    assert source is not None, "有效视频素材不应因配文为空而被拒绝"
    assert source.kind is ContentKind.VIDEO
    assert source.transcript is None
    assert source.content_hash is None
