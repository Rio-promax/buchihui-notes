"""Tests for Xiaohongshu image-text downscaling, grid stitching, archival, and multimodal summary."""

from __future__ import annotations

from dataclasses import replace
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
    _summary_input,
)
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, Chunk, ContentKind, SummaryStrength, Transcript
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


def test_empty_body_photo_note_summarizes_from_image_without_asr(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'pure-image.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd90",
        title="图片笔记",
        author=None,
        text="",
        image_urls=["https://sns-webpic-qc.xhscdn.com/photo.jpg"],
        image_output_dir=tmp_path / "archive" / ".xhs_images",
        image_fetcher=lambda _url, _timeout: _make_png_bytes(640, 480),
    )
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
    calls = []

    def fake_summarize_chunks(self, chunks, **kwargs):
        calls.append((chunks, kwargs))
        return SummaryResult(markdown="# 图片说明\n\n画面展示了一张图。", overview="画面展示了一张图。", key_points=())

    with (
        patch.object(AnalysisWorkflow, "_transcribe", side_effect=AssertionError("image-only content must skip ASR")),
        patch.object(OpenAICompatibleSummarizer, "summarize_chunks", fake_summarize_chunks),
        patch.object(OpenAICompatibleSummarizer, "generate_introduction", return_value="图片说明"),
    ):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert content.kind is ContentKind.IMAGE
    assert len(calls) == 1
    chunks, kwargs = calls[0]
    assert chunks == ()
    assert kwargs["text_material"] is True
    assert len(kwargs["image_data_urls"]) == 1
    assert "image-only content must skip ASR" not in (finished.error_message or "")


def test_empty_body_video_uses_cover_only_preview_without_asr(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'cover-video.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd91",
        title="视频封面测试",
        author=None,
        text="",
        thumbnail_url="https://sns-webpic-qc.xhscdn.com/cover.jpg",
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        image_output_dir=tmp_path / "archive" / ".xhs_images",
        image_fetcher=lambda _url, _timeout: _make_png_bytes(640, 960),
    )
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
    _content, _run, job = workflow.submit(source, settings)
    calls = []

    def fake_summarize_chunks(self, chunks, **kwargs):
        calls.append((chunks, kwargs))
        return SummaryResult(markdown="# 封面预览\n\n画面展示一件物品。", overview="画面展示一件物品。", key_points=())

    with (
        patch.object(AnalysisWorkflow, "_transcribe", side_effect=AssertionError("cover-only content must skip ASR")),
        patch.object(OpenAICompatibleSummarizer, "summarize_chunks", fake_summarize_chunks),
        patch.object(OpenAICompatibleSummarizer, "generate_introduction", return_value="封面预览"),
    ):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M1"
    assert len(calls) == 1 and calls[0][0] == ()
    assert calls[0][1]["video_cover_only"] is True
    assert calls[0][1]["image_data_urls"][0].startswith("data:image/jpeg;base64,")


def test_visual_only_summary_prompts_name_the_only_material_and_scope(tmp_path: Path) -> None:
    image_prompt = _summary_input(
        "图片标题", SummaryStrength.STANDARD, (), None,
        text_material=True, has_images=True, image_only=True,
    )
    cover_prompt = _summary_input(
        "视频标题", SummaryStrength.STANDARD, (), None,
        has_images=True, video_cover_only=True,
    )

    assert "图片是唯一材料" in image_prompt
    assert "仅用于识别内容，不作为事实" in image_prompt
    assert "当前只有视频封面预览" in cover_prompt
    assert "不代表全片内容" in cover_prompt


def test_multimodal_summarizer_accepts_empty_chunks_only_with_image() -> None:
    summarizer = OpenAICompatibleSummarizer(
        SummarySettings(
            api_url="https://api.example.com/v1/chat/completions",
            api_key="test-key",
            model="gpt-4o-mini",
            api_mode=SUMMARY_API_MODE_CHAT,
        )
    )
    payloads = []

    def fake_request(payload, *, api_mode):
        payloads.append((payload, api_mode))
        return {"choices": [{"message": {"content": "unused"}}]}

    expected = SummaryResult(markdown="# 图片总结", overview="图片总结", key_points=())
    with (
        patch.object(summarizer, "_request_with_thinking_fallback", fake_request),
        patch("app.adapters.summary.openai_compatible._parse_summary", return_value=expected),
    ):
        result = summarizer.summarize_chunks(
            (),
            title="图片笔记",
            strength=SummaryStrength.STANDARD,
            prompt="测试提示",
            text_material=True,
            image_data_urls=("data:image/jpeg;base64,fixture",),
            image_only=True,
        )

    assert result is expected
    assert len(payloads) == 1
    message = payloads[0][0]["messages"][1]
    assert message["content"][1]["type"] == "image_url"


def test_pure_photo_model_rejection_creates_reasoned_preview_without_text_fallback(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'pure-image-rejected.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd92",
        title="图片笔记",
        author=None,
        text="",
        image_urls=["https://sns-webpic-qc.xhscdn.com/photo.jpg"],
        image_output_dir=tmp_path / "archive" / ".xhs_images",
        image_fetcher=lambda _url, _timeout: _make_png_bytes(480, 720),
    )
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
    calls = []

    def fake_summarize_chunks(self, chunks, **kwargs):
        calls.append(kwargs)
        if kwargs.get("image_data_urls"):
            raise SummaryProviderError("HTTP 400: image input is unsupported")
        raise AssertionError("visual-only content must not fall back to text")

    with (
        patch.object(OpenAICompatibleSummarizer, "summarize_chunks", fake_summarize_chunks),
        patch.object(OpenAICompatibleSummarizer, "generate_introduction", return_value="图片预览"),
    ):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert len(calls) == 1
    assert finished.metadata["summary_kind"] == "source_preview"
    assert finished.metadata["summary_image_fallback"] == "model_unsupported_image"
    assert "总结模型不支持图片理解" in store.get_summary(content.id)


def test_pure_photo_download_failure_returns_specific_preview_without_asr(tmp_path: Path, caplog) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'pure-image-missing.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd93",
        title="图片笔记",
        author=None,
        text="",
        image_urls=["https://sns-webpic-qc.xhscdn.com/photo.jpg?token=private-image-token"],
        image_output_dir=tmp_path / "archive" / ".xhs_images",
        image_fetcher=lambda _url, _timeout: (_ for _ in ()).throw(OSError("offline fixture")),
    )
    content, _run, job = workflow.submit(
        source,
        AnalysisSettings(
            model="deepseek-chat",
            summary_provider="deepseek",
            summary_config={
                "api_url": "https://api.example.com/v1/chat/completions",
                "model": "deepseek-chat",
                "timeout_seconds": 30,
                "api_mode": SUMMARY_API_MODE_CHAT,
            },
        ),
    )

    with patch.object(AnalysisWorkflow, "_transcribe", side_effect=AssertionError("image-only content must skip ASR")):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["summary_kind"] == "source_preview"
    assert "图片下载失败" in store.get_summary(content.id)
    assert "private-image-token" not in caplog.text


def test_video_without_audio_or_cover_returns_specific_preview(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'video-no-material.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd94",
        title="无封面视频",
        author=None,
        text="",
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        image_output_dir=tmp_path / "archive" / ".xhs_images",
    )
    content, _run, job = workflow.submit(
        source,
        AnalysisSettings(
            model="deepseek-chat",
            summary_provider="deepseek",
            summary_config={
                "api_url": "https://api.example.com/v1/chat/completions",
                "model": "deepseek-chat",
                "timeout_seconds": 30,
                "api_mode": SUMMARY_API_MODE_CHAT,
            },
        ),
    )

    with patch.object(AnalysisWorkflow, "_transcribe", side_effect=AssertionError("video without audio must skip ASR")):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M0"
    assert finished.metadata["summary_kind"] == "source_preview"
    assert "封面不可用" in store.get_summary(content.id)


def test_asr_no_speech_uses_the_video_cover_as_partial_material(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'video-no-speech.db').as_posix()}")
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-test-key", purpose="总结模型 API Key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = prepare_xhs_note(
        url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd95",
        title="无人声视频",
        author=None,
        text="",
        thumbnail_url="https://sns-webpic-qc.xhscdn.com/cover.jpg",
        video_url="https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        image_output_dir=tmp_path / "archive" / ".xhs_images",
        image_fetcher=lambda _url, _timeout: _make_png_bytes(480, 720),
    )
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    source = replace(source, audio_path=str(audio_path))
    settings = AnalysisSettings(
        model="deepseek-chat",
        summary_provider="deepseek",
        summary_config={
            "api_url": "https://api.example.com/v1/chat/completions",
            "model": "deepseek-chat",
            "timeout_seconds": 30,
            "api_mode": SUMMARY_API_MODE_CHAT,
        },
    )
    _content, _run, job = workflow.submit(source, settings)
    calls = []

    def fake_summarize_chunks(self, chunks, **kwargs):
        calls.append((chunks, kwargs))
        return SummaryResult(markdown="# 封面预览", overview="封面预览", key_points=())

    empty_asr = Transcript(language="zh", source_kind="asr", engine="cloud", segments=())
    with (
        patch("app.workflows.analyze.cloud_asr_ready", return_value=True),
        patch.object(AnalysisWorkflow, "_transcribe", return_value=empty_asr),
        patch.object(OpenAICompatibleSummarizer, "summarize_chunks", fake_summarize_chunks),
        patch.object(OpenAICompatibleSummarizer, "generate_introduction", return_value="封面预览"),
    ):
        workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M1"
    assert finished.metadata["video_cover_fallback_reason"] == "asr_no_speech"
    assert len(calls) == 1 and calls[0][0] == ()
    assert calls[0][1]["video_cover_only"] is True
