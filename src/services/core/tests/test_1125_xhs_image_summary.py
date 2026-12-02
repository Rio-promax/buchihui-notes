"""Tests for Xiaohongshu image-text downscaling, grid stitching, archival, and multimodal summary."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.adapters.sources.xiaohongshu import (
    XHS_MAX_IMAGES,
    XHS_SINGLE_IMAGE_MAX_SIDE,
    XHS_STITCHED_MAX_SIDE,
    downscale_xhs_image,
    normalize_xhs_image_urls,
    prepare_xhs_note,
    stitch_xhs_images,
)
from app.adapters.summary.openai_compatible import (
    OpenAICompatibleSummarizer,
    SUMMARY_API_MODE_CHAT,
    SUMMARY_API_MODE_RESPONSES,
    SummaryProviderError,
    SummaryResult,
    SummarySettings,
)
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, Chunk, SummaryStrength
from app.workflows.analyze import AnalysisWorkflow


def _make_png_bytes(width: int, height: int, color: tuple[int, ...] = (220, 80, 60), mode: str = "RGB") -> bytes:
    image = Image.new(mode, (width, height), color)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def test_downscale_xhs_image_limits_longest_side_and_handles_rgba() -> None:
    raw = _make_png_bytes(2400, 1200, (10, 120, 200, 128), mode="RGBA")
    resized = downscale_xhs_image(raw, max_side=XHS_SINGLE_IMAGE_MAX_SIDE)
    assert resized.mode == "RGB"
    assert max(resized.size) == XHS_SINGLE_IMAGE_MAX_SIDE
    assert resized.size == (768, 384)


def test_stitch_xhs_images_single_and_grid_layouts() -> None:
    single = downscale_xhs_image(_make_png_bytes(500, 700))
    jpeg_bytes, width, height, stitched = stitch_xhs_images([single])
    assert stitched is False
    assert (width, height) == (500, 700)
    assert jpeg_bytes[:2] == b"\xff\xd8"

    four = [downscale_xhs_image(_make_png_bytes(400, 500)) for _ in range(4)]
    _, w4, h4, stitched4 = stitch_xhs_images(four)
    assert stitched4 is True
    assert w4 == 400 * 2 + 12
    assert h4 == 500 * 2 + 12

    twelve = [downscale_xhs_image(_make_png_bytes(900, 900)) for _ in range(12)]
    _, w12, h12, stitched12 = stitch_xhs_images(twelve, max_images=XHS_MAX_IMAGES)
    assert stitched12 is True
    assert max(w12, h12) <= XHS_STITCHED_MAX_SIDE


def test_normalize_xhs_image_urls_filters_hosts_dedupes_and_caps() -> None:
    raw = [
        "https://sns-webpic-qc.xhscdn.com/a.jpg",
        "https://sns-webpic-qc.xhscdn.com/a.jpg",
        "https://evil.example.com/x.jpg",
        "//ci.xiaohongshu.com/b.jpg",
        *[f"https://sns-webpic-qc.xhscdn.com/{i}.jpg" for i in range(15)],
    ]
    urls = normalize_xhs_image_urls(raw)
    assert len(urls) == XHS_MAX_IMAGES
    assert urls[0] == "https://sns-webpic-qc.xhscdn.com/a.jpg"
    assert urls[1] == "https://ci.xiaohongshu.com/b.jpg"
    assert all("evil.example.com" not in u for u in urls)


def test_prepare_xhs_note_stitches_immediately_and_skips_video(tmp_path: Path) -> None:
    sample_png = _make_png_bytes(1000, 800)

    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12",
        title="图文攻略",
        author="作者A",
        text="正文内容，详细参数看图",
        image_urls=[
            "https://sns-webpic-qc.xhscdn.com/1.jpg",
            "https://sns-webpic-qc.xhscdn.com/2.jpg",
            "https://sns-webpic-qc.xhscdn.com/3.jpg",
        ],
        image_output_dir=tmp_path,
        image_fetcher=lambda url, timeout: sample_png,
    )
    assert source.summary_image_path is not None
    assert Path(source.summary_image_path).is_file()
    assert source.summary_image_is_temp is True
    assert source.summary_image_meta is not None
    assert source.summary_image_meta["downloaded_image_count"] == 3
    assert source.summary_image_meta["stitched"] is True
    assert source.summary_image_fallback is None

    video_source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd34",
        title="视频笔记",
        author="作者B",
        text="视频正文",
        image_urls=["https://sns-webpic-qc.xhscdn.com/cover.jpg"],
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4",
        image_output_dir=tmp_path,
        image_fetcher=lambda url, timeout: sample_png,
    )
    assert video_source.summary_image_path is None
    assert video_source.summary_image_fallback is None

    failed_source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd56",
        title="下载失败图文",
        author="作者C",
        text="正文仍然完整",
        image_urls=["https://sns-webpic-qc.xhscdn.com/fail.jpg"],
        image_output_dir=tmp_path,
        image_fetcher=lambda url, timeout: (_ for _ in ()).throw(OSError("network down")),
    )
    assert failed_source.summary_image_path is None
    assert failed_source.summary_image_fallback == "image_download_failed"


def test_summarizer_payload_builds_multimodal_for_chat_and_responses() -> None:
    data_url = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
    chat_summarizer = OpenAICompatibleSummarizer(
        SummarySettings(
            api_url="https://api.example.com/v1/chat/completions",
            api_key="test-key",
            model="gpt-4o-mini",
            api_mode=SUMMARY_API_MODE_CHAT,
        )
    )
    chat_payload = chat_summarizer._summary_payload(
        prompt="sys", user_content="body", image_data_urls=(data_url,)
    )
    user_msg = chat_payload["messages"][1]
    assert isinstance(user_msg["content"], list)
    assert user_msg["content"][0]["type"] == "text"
    assert user_msg["content"][1] == {"type": "image_url", "image_url": {"url": data_url}}

    text_only_payload = chat_summarizer._summary_payload(prompt="sys", user_content="body")
    assert isinstance(text_only_payload["messages"][1]["content"], str)

    responses_summarizer = OpenAICompatibleSummarizer(
        SummarySettings(
            api_url="https://api.example.com/v1/responses",
            api_key="test-key",
            model="gpt-4o-mini",
            api_mode=SUMMARY_API_MODE_RESPONSES,
        )
    )
    resp_payload = responses_summarizer._summary_payload(
        prompt="sys", user_content="body", image_data_urls=(data_url,)
    )
    assert isinstance(resp_payload["input"], list)
    parts = resp_payload["input"][0]["content"]
    assert parts[0]["type"] == "input_text"
    assert parts[1] == {"type": "input_image", "image_url": data_url}


def test_workflow_persists_stitched_image_and_falls_back_when_model_rejects_images(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")

    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    sample_png = _make_png_bytes(600, 600)
    staging_dir = tmp_path / "archive" / ".xhs_images"
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd78",
        title="图文测试",
        author="作者D",
        text="这是小红书正文内容，用于验证配图与降级。",
        image_urls=[
            "https://sns-webpic-qc.xhscdn.com/a1.jpg",
            "https://sns-webpic-qc.xhscdn.com/a2.jpg",
        ],
        image_output_dir=staging_dir,
        image_fetcher=lambda url, timeout: sample_png,
    )
    staged_path = Path(source.summary_image_path)
    assert staged_path.is_file()

    settings = AnalysisSettings(
        model="deepseek-chat",
        summary_provider="deepseek",
        strength=SummaryStrength.STANDARD,
        summary_config={
            "api_url": "https://api.example.com/v1/chat/completions",
            "model": "deepseek-chat",
            "timeout_seconds": 30,
            "api_mode": SUMMARY_API_MODE_CHAT,
        },
    )
    content, _run, job = workflow.submit(source, settings)

    calls: list[tuple[str, ...]] = []

    def fake_summarize_chunks(self, chunks: tuple[Chunk, ...], **kwargs):
        images = tuple(kwargs.get("image_data_urls") or ())
        calls.append(images)
        if images:
            raise SummaryProviderError("总结服务返回错误（HTTP 400）：unknown variant `image_url`")
        return SummaryResult(markdown="# 总结\n\n降级纯文本成功。", overview="降级纯文本成功。", key_points=())

    with (
        patch.object(OpenAICompatibleSummarizer, "summarize_chunks", fake_summarize_chunks),
        patch.object(OpenAICompatibleSummarizer, "generate_introduction", return_value="小红书图文测试简介"),
    ):
        workflow.run(job.id, source.transcript)
    finished = store.get_job(job.id)

    assert finished.state is JobState.COMPLETED
    assert len(calls) == 2
    assert len(calls[0]) == 1 and calls[0][0].startswith("data:image/jpeg;base64,")
    assert calls[1] == ()
    assert finished.metadata["summary_image_fallback"] == "model_unsupported_image"
    assert finished.metadata["summary_image_used"] is False

    archived_image = Path(finished.metadata["archive_path"]) / "summary_image.jpg"
    assert archived_image.is_file()
    assert finished.metadata["summary_image_path"] == str(archived_image)
    assert finished.metadata["summary_image_is_temp"] is False
    assert not staged_path.exists()
