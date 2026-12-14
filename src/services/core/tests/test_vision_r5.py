from __future__ import annotations

from pathlib import Path
import json
import re

import pytest
from fastapi import HTTPException

from app.adapters.sources.prepared import PreparedSource
from app.adapters.vision.probe import ProbeResult
from app.adapters.vision.sheet import StoryboardOutput
from app.adapters.summary.openai_compatible import (
    OpenAICompatibleSummarizer,
    SummaryProviderError,
    SummarySettings,
    _summary_input,
)
from app.api.main import _require_asr_for_untitled_source
from app.api.schemas import (
    LinkImportRequest,
    LinksImportRequest,
    LocalImportRequest,
    ResummarizeRequest,
    ScanImportRequest,
)
from app.domain.jobs import checkpoint_config_fingerprint
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import (
    AnalysisSettings,
    Chunk,
    ContentKind,
    SourcePlatform,
    SummaryStrength,
    Transcript,
    TranscriptSegment,
)
from app.workflows import analyze
from app.workflows.analyze import AnalysisWorkflow, SummaryResult, VisionStageResult


def test_vision_import_request_fields_default_off() -> None:
    for request in (
        LocalImportRequest(),
        ResummarizeRequest(),
        LinkImportRequest(url="https://example.test/video"),
        LinksImportRequest(urls=["https://example.test/video"]),
        ScanImportRequest(scan_id="scan-1", candidate_ids=["candidate-1"]),
    ):
        assert request.vision_enabled is False


def test_summary_accepts_image_only_input(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = OpenAICompatibleSummarizer(
        SummarySettings(api_url="https://summary.example.test/v1/chat/completions")
    )
    requests = []
    monkeypatch.setattr(
        adapter,
        "_request",
        lambda payload: requests.append(payload)
        or {"choices": [{"message": {"content": "# 画面总结\n\n展示了代码变化。"}}]},
    )

    result = adapter.summarize_chunks(
        (),
        title="演示视频",
        strength=SummaryStrength.STANDARD,
        prompt="只总结看得见的画面。",
        image_data_urls=("data:image/jpeg;base64,aGVsbG8=",),
    )

    assert "代码变化" in result.markdown
    payload_text = requests[0]["messages"][1]["content"][0]["text"]
    assert "语音未被分析" in payload_text
    assert "transcript" not in payload_text.casefold()


def test_summary_adds_compact_storyboard_index_without_repeating_transcript() -> None:
    chunk = Chunk(1, 4.0, 10.0, "变量 tracking_offset 从 +0.8 改为 −0.8。", "hash-1", 12)

    text = _summary_input(
        "代码演示",
        SummaryStrength.STANDARD,
        (chunk,),
        None,
        has_images=True,
        storyboard_index=(
            {
                "sheet_no": 2,
                "cell_no": 1,
                "start_seconds": 5.0,
                "end_seconds": 9.0,
                "capture_seconds": 7.0,
            },
        ),
    )

    assert "图2 / 格1" in text
    assert "00:05 - 00:09" in text
    assert "截图时刻 00:07" in text
    assert "chunk.ordinal: 1" in text
    assert text.count("变量 tracking_offset 从 +0.8 改为 −0.8。") == 1


@pytest.mark.parametrize(
    ("strength", "tier_instruction"),
    [
        (SummaryStrength.QUICK, "3～5"),
        (SummaryStrength.STANDARD, "完整句子"),
        (SummaryStrength.DEEP, "所有清晰可读"),
    ],
)
def test_xhs_video_prompt_uses_three_sources_and_strength_specific_rules(
    strength: SummaryStrength, tier_instruction: str,
) -> None:
    prompt = _summary_input(
        "小红书视频",
        strength,
        (Chunk(1, 0.0, 5.0, "【视频口播】保持背部稳定。", "hash", 10),),
        None,
        has_images=True,
        xhs_video=True,
    )

    assert "笔记配文" in prompt
    assert "视频口播" in prompt
    assert "视频画面" in prompt
    assert "不得因配文简短而只总结配文" in prompt
    assert tier_instruction in prompt
    assert "不得编造未出现的口播" in prompt


def test_xhs_prompt_states_when_this_video_has_no_voiceover_transcript() -> None:
    prompt = _summary_input(
        "小红书视频",
        SummaryStrength.STANDARD,
        (Chunk(1, 0.0, 5.0, "【笔记配文】保持背部稳定。", "hash", 10),),
        None,
        xhs_video=True,
        xhs_voiceover_available=False,
    )

    assert "本次未获得可用的视频口播转写" in prompt
    assert "只依据本次实际提供的笔记配文与画面证据" in prompt


def test_xhs_video_transcript_keeps_caption_when_asr_source_is_xhs_video() -> None:
    caption = Transcript(
        language="zh",
        source_kind="caption",
        engine=None,
        segments=(TranscriptSegment(0.0, 2.0, "动作目录和标签"),),
        position_kind="detail_only",
    )
    speech = Transcript(
        language="zh",
        source_kind="xhs_video",
        engine="test-asr",
        segments=(TranscriptSegment(1.0, 3.0, "保持背部稳定"),),
        position_kind="detail_only",
    )

    merged = analyze._merge_xhs_video_transcript(caption, speech)
    assert [segment.text for segment in merged.segments] == [
        "【笔记配文】动作目录和标签",
        "【视频口播】保持背部稳定",
    ]
    assert merged.source_kind == "xhs_video"
    assert merged.position_kind == "detail_only"

    fallback = analyze._merge_xhs_video_transcript(caption, None)
    assert [segment.text for segment in fallback.segments] == ["【笔记配文】动作目录和标签"]


def test_image_data_url_uses_magic_mime_type(tmp_path: Path) -> None:
    image_path = tmp_path / "actual-png.jpg"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nimage")

    encoded = AnalysisWorkflow._encode_summary_image_data_url(str(image_path))

    assert encoded is not None and encoded.startswith("data:image/png;base64,")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("总结服务返回错误（HTTP 413）：request entity too large", True),
        ("总结服务返回错误（HTTP 400）：unknown parameter: temperature", False),
        ("总结服务返回错误（HTTP 400）：image_url is not supported", True),
    ],
)
def test_image_fallback_distinguishes_payload_rejection_from_generic_400(
    message: str, expected: bool
) -> None:
    error = SummaryProviderError(message)

    assert AnalysisWorkflow._should_fallback_to_text_only(error) is expected


def test_checkpoint_fingerprint_includes_visual_toggle_and_algorithm() -> None:
    base = dict(model="m", prompt_hash="p", max_chunk_tokens=800, language="zh")

    disabled = checkpoint_config_fingerprint(**base, vision_enabled=False, algo_ver="r4")
    enabled = checkpoint_config_fingerprint(**base, vision_enabled=True, algo_ver="r4")
    upgraded = checkpoint_config_fingerprint(**base, vision_enabled=True, algo_ver="r5")

    assert disabled != enabled
    assert enabled != upgraded


def test_vision_enabled_can_pass_missing_asr_gate() -> None:
    source = type(
        "Source",
        (),
        {"transcript": None, "audio_path": "audio.wav", "kind": ContentKind.VIDEO},
    )()

    _require_asr_for_untitled_source(
        object(), source, Path("unused"), configured=False, vision_enabled=True
    )


def test_vision_disabled_keeps_missing_asr_gate() -> None:
    source = type(
        "Source",
        (),
        {"transcript": None, "audio_path": "audio.wav", "kind": ContentKind.VIDEO},
    )()

    with pytest.raises(HTTPException) as error:
        _require_asr_for_untitled_source(
            object(), source, Path("unused"), configured=False, vision_enabled=False
        )

    assert error.value.status_code == 422
    assert "未配置 ASR" in error.value.detail


def test_fingerprint_changes_when_visual_settings_change() -> None:
    disabled = AnalysisSettings(model="m", vision_enabled=False)
    enabled = AnalysisSettings(model="m", vision_enabled=True)

    assert disabled.as_dict()["vision_enabled"] is False
    assert enabled.as_dict()["vision_enabled"] is True


def test_video_entry_switches_are_default_off_and_have_no_helper_copy() -> None:
    core_root = Path(__file__).resolve().parents[1]
    html = (core_root / "app" / "ui" / "index.html").read_text(encoding="utf-8")
    script = (core_root / "app" / "ui" / "app.js").read_text(encoding="utf-8")
    assert html.count("画面识别") == 2
    assert re.search(
        r'<input type="checkbox" id="import-settings-vision-enabled"\s*/>', html
    )
    assert 'vision_enabled: !$("#import-settings-vision-row").hidden' in script
    assert '&& $("#import-settings-vision-enabled").checked === true' in script
    assert 'vision_enabled: $("#restyle-vision-enabled")?.checked === true' in script
    assert 'vision_enabled: $("#intake-vision-enabled")' not in script
    assert 'vision_enabled: $("#account-import-vision-enabled")' not in script


def test_vision_status_keeps_the_existing_six_main_stages() -> None:
    script = (
        Path(__file__).resolve().parents[1] / "app" / "ui" / "app.js"
    ).read_text(encoding="utf-8")
    match = re.search(r'const JOB_STAGE_ORDER = \[([^\]]+)\]', script)

    assert match is not None
    assert re.findall(r'"([a-z]+)"', match.group(1)) == [
        "source",
        "transcription",
        "chunking",
        "summary",
        "archive",
        "embedding",
    ]


def _run_without_asr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vision_result, *, mock_summary=True, xhs=False):
    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title="无字幕演示",
        transcript=None,
        content_hash="vision-only-test",
        source_path="clip.mp4",
        source_url=None,
        acquisition_method="local_video",
        platform=SourcePlatform.XIAOHONGSHU if xhs else SourcePlatform.BILIBILI,
        duration_seconds=20.0,
    )
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    monkeypatch.setattr(analyze, "cloud_asr_ready", lambda _store: False)
    monkeypatch.setattr(analyze, "local_asr_ready", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        workflow,
        "_prepare_vision_input",
        lambda *_args, **_kwargs: vision_result,
    )
    summary_calls = []

    def summarize(*args, **kwargs):
        summary_calls.append({"args": args, "kwargs": kwargs})
        return SummaryResult("# 画面总结\n\n展示了代码。", "展示了代码。", ())

    if mock_summary:
        monkeypatch.setattr(workflow, "_summarize_with_ai", summarize)
    monkeypatch.setattr(workflow, "_generate_introduction_with_ai", lambda *_args: "简介")
    _content, _run, job = workflow.submit(
        source,
        AnalysisSettings(model="test-model", vision_enabled=True),
    )
    if xhs:
        job.metadata.update(xhs_video_note=True, xhs_video_material={
            "video_status": "acquired", "asr_status": "no_speech",
            "vision_status": "pending", "caption_available": False,
        })
        store.save_job(job)
    workflow.run(job.id, None)
    return store.get_job(job.id), summary_calls


def test_xhs_video_without_verifiable_material_fails_without_archiving(tmp_path, monkeypatch):
    finished, summary_calls = _run_without_asr(
        tmp_path, monkeypatch, VisionStageResult("skipped"), xhs=True,
    )
    assert finished.state is JobState.FAILED
    assert finished.metadata["failure"]["type"] == "xhs_video_material_insufficient"
    assert finished.metadata["xhs_video_material"]["asr_status"] == "no_speech"
    assert finished.metadata["archive_path"] is None
    assert not summary_calls


def test_cancel_during_vision_worker_shutdown_cleans_handoff_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event
    from concurrent.futures import ThreadPoolExecutor

    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title="暂停后取消清理",
        transcript=None,
        content_hash="pause-cancel-vision-cleanup",
        source_path=None,
        source_url="https://example.test/video.mp4",
        acquisition_method="local_video",
        platform=SourcePlatform.BILIBILI,
        duration_seconds=10.0,
    )
    _content, _run, job = workflow.submit(
        source,
        AnalysisSettings(model="test-model", vision_enabled=True),
    )
    video_dir = tmp_path / "knowledge-xhs-video-race"
    video_dir.mkdir()
    video_path = video_dir / "source.mp4"
    video_path.write_bytes(b"temporary video")
    job.metadata["vision_video_path"] = str(video_path)
    job.metadata["vision_video_is_temp"] = True
    store.save_job(job)

    worker_started = Event()
    allow_worker_pause = Event()
    allow_worker_exit = Event()

    def pause_worker(_job, *_args, **_kwargs):
        assert allow_worker_pause.wait(5)
        latest = store.get_job(job.id)
        latest.transition(JobState.PAUSED)
        store.save_job(latest)
        worker_started.set()
        assert allow_worker_exit.wait(5)
        return VisionStageResult("failed")

    monkeypatch.setattr(analyze, "cloud_asr_ready", lambda _store: False)
    monkeypatch.setattr(analyze, "local_asr_ready", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(workflow, "_prepare_vision_input", pause_worker)
    original_advance = workflow._advance

    def allow_pause_after_transcription(job, state, progress, checkpoint):
        advanced = original_advance(job, state, progress, checkpoint)
        if state is JobState.TRANSCRIBING:
            allow_worker_pause.set()
        return advanced

    monkeypatch.setattr(workflow, "_advance", allow_pause_after_transcription)
    original_shutdown = ThreadPoolExecutor.shutdown

    def cancel_while_worker_stops(executor, wait=True, *, cancel_futures=False):
        latest = store.get_job(job.id)
        assert latest.state is JobState.PAUSED
        latest.transition(JobState.CANCELLED)
        store.save_job(latest)
        allow_worker_exit.set()
        return original_shutdown(executor, wait=wait, cancel_futures=cancel_futures)

    monkeypatch.setattr(ThreadPoolExecutor, "shutdown", cancel_while_worker_stops)

    workflow.run(job.id, None)

    finished = store.get_job(job.id)
    assert worker_started.is_set()
    assert finished.state is JobState.CANCELLED
    assert not video_dir.exists()
    assert "vision_video_path" not in finished.metadata
    assert "vision_video_is_temp" not in finished.metadata


def test_no_asr_with_valid_storyboard_summarizes_as_m1(tmp_path: Path, monkeypatch) -> None:
    image_path = tmp_path / "sheet_01.jpg"
    image_path.write_bytes(b"jpeg-sheet")
    manifest = {
        "algo_ver": "vision-r4-1",
        "visual_config": {},
        "sheets": [
            {
                "sheet_no": 1,
                "file": "storyboard/sheet_01.jpg",
                "frames": [
                    {
                        "sheet_no": 1,
                        "cell_no": 1,
                        "start_seconds": 0.0,
                        "end_seconds": 20.0,
                        "capture_seconds": 10.0,
                    }
                ],
            }
        ],
    }
    probe = ProbeResult(20.0, 1920, 1080, 30.0, "h264", True, 1.0, 20, 0.5, 0)
    storyboard = StoryboardOutput((image_path,), manifest, 32, 85)
    result = VisionStageResult("completed", Path("clip.mp4"), probe, storyboard)

    finished, summary_calls = _run_without_asr(tmp_path, monkeypatch, result)

    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M1"
    assert finished.metadata["material_source"] == "vision_only"
    assert summary_calls and summary_calls[0]["kwargs"]["material_level"] == "M1"
    assert summary_calls[0]["args"][2] == ()
    archive = Path(finished.metadata["archive_path"])
    assert "仅基于画面生成。语音未分析。" in (archive / "index.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("vision_enabled", [False, True])
def test_captioned_xhs_video_falls_back_to_caption_when_asr_and_vision_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vision_enabled: bool,
) -> None:
    from app.knowledge.transcript import transcript_to_dict

    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    caption = Transcript(
        "zh", "text", None, (TranscriptSegment(0.0, 2.0, "配文中保留的事实"),),
    )
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title="配文视频",
        transcript=caption,
        content_hash="xhs-caption-video",
        source_path=None,
        source_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd57",
        acquisition_method="xiaohongshu_embedded_browser",
        platform=SourcePlatform.XIAOHONGSHU,
    )
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    monkeypatch.setattr(analyze, "cloud_asr_ready", lambda _store: False)
    monkeypatch.setattr(analyze, "local_asr_ready", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(workflow, "_prepare_vision_input", lambda *_args, **_kwargs: VisionStageResult("skipped"))
    summaries = []
    monkeypatch.setattr(
        workflow, "_summarize_with_ai",
        lambda *args, **kwargs: summaries.append((args, kwargs))
        or SummaryResult("# 配文总结", "配文总结", ()),
    )
    monkeypatch.setattr(workflow, "_generate_introduction_with_ai", lambda *_args: "配文视频简介")
    _content, _run, job = workflow.submit(
        source, AnalysisSettings(model="test-model", vision_enabled=vision_enabled),
    )
    job.metadata.update({
        "xhs_video_note": True,
        "xhs_video_url": "https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        "deferred_link": True,
        "xhs_caption_transcript": transcript_to_dict(caption),
        "xhs_video_material": {
            "video_status": "acquired",
            "asr_status": "pending",
            "vision_status": "pending" if vision_enabled else "off",
            "caption_available": True,
        },
    })
    store.save_job(job)

    def acquire(_job, _transcript):
        return PreparedSource(
            kind=ContentKind.VIDEO, title="配文视频", transcript=None, content_hash=None,
            source_path=None, source_url=source.source_url, acquisition_method="xiaohongshu_video",
            platform=SourcePlatform.XIAOHONGSHU,
        )

    workflow.run(job.id, caption, acquire_source=acquire)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert summaries, finished.metadata
    summarized_text = " ".join(chunk.text for chunk in summaries[0][0][2])
    assert summarized_text.count("配文中保留的事实") == 1
    assert summaries[0][1]["xhs_video"] is True
    assert summaries[0][1]["xhs_voiceover_available"] is False
    record = json.loads(
        (Path(finished.metadata["archive_path"]) / "record.json").read_text(encoding="utf-8")
    )
    assert record["xhs_video_material"] == finished.metadata["xhs_video_material"]
    assert record["xhs_video_material"]["video_status"] == "acquired"
    assert record["xhs_video_material"]["vision_status"] == ("failed" if vision_enabled else "off")
    assert record["xhs_video_material"]["asr_status"] in {"failed", "unavailable"}



def test_no_asr_and_skipped_vision_archives_specific_m0_preview(tmp_path: Path, monkeypatch) -> None:
    finished, summary_calls = _run_without_asr(
        tmp_path,
        monkeypatch,
        VisionStageResult("skipped"),
    )

    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M0"
    assert finished.metadata["summary_kind"] == "source_preview"
    markdown = (Path(finished.metadata["archive_path"]) / "index.md").read_text(encoding="utf-8")
    assert "无法识别该视频内容" in markdown
    assert summary_calls == []


def test_trusted_bilibili_sprite_skip_does_not_download(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic
    from types import SimpleNamespace

    from app.workflows import analyze

    workflow = object.__new__(analyze.AnalysisWorkflow)
    job = SimpleNamespace(metadata={
        "source_platform": SourcePlatform.BILIBILI.value,
        "source_bvid": "BVtest",
        "source_cid": 42,
    })
    workflow.store = SimpleNamespace(get_bilibili_session_cookie=lambda: "SESSDATA=fixture-cookie")
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    identities = []
    def run_source(operation, args, workspace, *, should_cancel):
        assert operation == "videoshot", "unexpected download"
        identities.append(args)
        return 0.1

    monkeypatch.setattr(analyze, "run_vision_source_isolated", run_source)
    monkeypatch.setattr(workflow, "_assert_current_attempt", lambda job: None)
    transcript = SimpleNamespace(segments=[SimpleNamespace(start_seconds=0, end_seconds=8)])
    stop = Event()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(workflow._prepare_vision_input, job, None, "https://example.test/video", tmp_path, stop)
        result = workflow._complete_vision_stage(job, transcript, 10, tmp_path, executor, future, stop, monotonic() + 1)

    assert identities == [("BVtest", 42, "SESSDATA=fixture-cookie")]
    assert result.status == "skipped"


def test_summary_hard_cap_preserves_endpoints_and_remaps_image_index(monkeypatch):
    from types import SimpleNamespace

    workflow = object.__new__(AnalysisWorkflow)
    monkeypatch.setattr(workflow, "_summary_settings_for_run", lambda run: None)
    monkeypatch.setattr(workflow, "_encode_summary_image_data_url", lambda path: f"data:image/jpeg;base64,{path * 4}")
    monkeypatch.setattr(analyze, "MAX_BASE64_BYTES", 16)
    calls = []
    monkeypatch.setattr(
        analyze, "OpenAICompatibleSummarizer",
        lambda settings: SimpleNamespace(summarize_chunks=lambda **kwargs: calls.append(kwargs)),
    )
    marks = tuple(
        {"sheet_no": number, "start_seconds": number * 10, "end_seconds": number * 10 + 5}
        for number in range(1, 15)
    )
    workflow._summarize_with_ai(
        SimpleNamespace(kind=ContentKind.VIDEO, title="clip"),
        SimpleNamespace(settings_snapshot={}), (), SummaryStrength.STANDARD,
        summary_image_path="Z", summary_image_paths=tuple("ABCDEFGHIJKLMN"), storyboard_index=marks,
    )
    images = calls[0]["image_data_urls"]
    assert len(images) <= 12
    assert sum(len(image.partition(",")[2]) for image in images) <= 16
    assert images[0].endswith("AAAA") and images[-1].endswith("NNNN")
    assert all(not image.endswith("ZZZZ") for image in images)
    assert [item["sheet_no"] for item in calls[0]["storyboard_index"]] == list(range(1, len(images) + 1))
    assert calls[0]["storyboard_index"][-1]["start_seconds"] == 140


def test_successful_and_failed_render_immediately_unlink_only_download(tmp_path, monkeypatch):
    from threading import Event, Lock

    workflow = object.__new__(AnalysisWorkflow)
    workflow.vision_operation_lock = Lock()
    monkeypatch.setattr(workflow, "_assert_current_attempt", lambda job: None)
    downloaded = tmp_path / "download" / "clip.mp4"
    downloaded.parent.mkdir()
    downloaded.touch()
    local = tmp_path / "original.mp4"
    local.touch()
    probe = ProbeResult(20.0, 480, 270, 30.0, "h264", True, 1.0, 20, 0.8, 0)
    monkeypatch.setattr(analyze, "run_storyboard_isolated", lambda *args, **kwargs: "rendered")
    assert workflow._render_vision_storyboard(None, downloaded, probe, tmp_path, Event()) == "rendered"
    assert not downloaded.exists()

    def fail(*args, **kwargs):
        raise RuntimeError("render failed")

    downloaded.touch()
    monkeypatch.setattr(analyze, "run_storyboard_isolated", fail)
    for path in (downloaded, local):
        with pytest.raises(RuntimeError, match="render failed"):
            workflow._render_vision_storyboard(None, path, probe, tmp_path, Event())
    assert not downloaded.exists()
    assert local.exists()

@pytest.fixture
def slow_vision_stream():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    fragment_started = Event()
    finish_request = Event()

    class SlowStream(BaseHTTPRequestHandler):
        def do_GET(self):
            responses = {
                "/master.m3u8": (
                    "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=854x480,"
                    'CODECS="avc1.64001f"\n/media.m3u8\n'
                ).encode(),
                "/media.m3u8": (
                    "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n"
                    "#EXTINF:10,\n/fragment.ts\n#EXT-X-ENDLIST\n"
                ).encode(),
            }
            if self.path in responses:
                body = responses[self.path]
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/fragment.ts":
                self.send_response(200)
                self.send_header("Content-Length", "1048576")
                self.end_headers()
                self.wfile.write(b"x" * 4096)
                self.wfile.flush()
                fragment_started.set()
                finish_request.wait(12)
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowStream)
    serving = Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/master.m3u8", fragment_started
    finally:
        finish_request.set()
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)


@pytest.mark.parametrize(("duration", "expected_deadline"), [
    (1500.0, 1105.0),  # The ASR grace ends before the 120-second vision budget.
    (1000.0, 1080.0),  # The 80-second vision budget ends first.
    (1500.0, None),  # User cancels while yt-dlp is reading the fragment.
])
def test_parallel_cloud_asr_ends_slow_download_and_cleans_workspace(
    tmp_path, monkeypatch, slow_vision_stream, duration, expected_deadline,
):
    from multiprocessing import active_children
    from tempfile import TemporaryDirectory
    from time import monotonic, sleep
    from app.domain.models import Transcript, TranscriptSegment

    source_url, fragment_started = slow_vision_stream
    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    workflow = AnalysisWorkflow(store, tmp_path / "archive")
    clock_at, wall_at = 1000.0, monotonic()
    deadlines, workspaces, download_workers = [], [], []
    monkeypatch.setattr(analyze, "monotonic", lambda: clock_at + monotonic() - wall_at)
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    monkeypatch.setattr(analyze, "cloud_asr_ready", lambda store: True)
    monkeypatch.setattr(analyze, "local_asr_ready", lambda *args, **kwargs: False)
    monkeypatch.setattr(workflow, "_generate_introduction_with_ai", lambda *args: "简介")
    monkeypatch.setattr(workflow, "_summarize_with_ai", lambda *args, **kwargs: SummaryResult("完成", "完成", ()))
    handoff_video_path = tmp_path / "knowledge-xhs-video-active" / "source.mp4"

    def new_workspace(*, prefix):
        workspace = TemporaryDirectory(dir=tmp_path, prefix=prefix)
        workspaces.append(Path(workspace.name))
        return workspace

    def transcribe(job):
        nonlocal clock_at, wall_at
        assert fragment_started.wait(10), "the isolated downloader must be reading a fragment"
        download_workers.extend(process for process in active_children() if process.name == "vision-worker")
        if expected_deadline is None:
            handoff_video_path.parent.mkdir()
            handoff_video_path.write_bytes(b"temporary-video")
            job.metadata["vision_video_path"] = str(handoff_video_path)
            job.metadata["vision_video_is_temp"] = True
            store.save_job(job)
            latest = store.get_job(job.id)
            latest.transition(JobState.CANCELLED)
            store.save_job(latest)
        clock_at, wall_at = 1060.0, monotonic()
        return Transcript("zh-CN", "asr", "cloud", (TranscriptSegment(0, 10, "已经完成转写。"),))

    complete = workflow._complete_vision_stage

    def join_with_controlled_clock(job, transcript, duration, workspace, executor, future, cancel_event, deadline):
        nonlocal clock_at, wall_at
        assert fragment_started.is_set() and not future.done()
        deadlines.append(deadline)
        if expected_deadline is not None:
            clock_at, wall_at = expected_deadline - 0.05, monotonic()
        return complete(job, transcript, duration, workspace, executor, future, cancel_event, deadline)

    monkeypatch.setattr(analyze, "TemporaryDirectory", new_workspace)
    monkeypatch.setattr(workflow, "_transcribe", transcribe)
    monkeypatch.setattr(workflow, "_complete_vision_stage", join_with_controlled_clock)
    source = PreparedSource(
        kind=ContentKind.VIDEO, title="并行转写测试", transcript=None, content_hash="asr-vision-deadline",
        source_path=None, source_url=source_url, acquisition_method="local_video",
        platform=SourcePlatform.BILIBILI,
        duration_seconds=duration, audio_path="audio.wav",
    )
    _content, _run, job = workflow.submit(source, AnalysisSettings(model="test-model", vision_enabled=True))
    workflow.run(job.id, None)
    assert fragment_started.is_set()
    finished = store.get_job(job.id)
    if expected_deadline is None:
        assert finished.state is JobState.CANCELLED
        assert not handoff_video_path.parent.exists()
        assert "vision_video_path" not in finished.metadata
        assert "vision_video_is_temp" not in finished.metadata
    else:
        assert deadlines == [pytest.approx(expected_deadline, abs=0.1)]
        assert finished.metadata["vision"] == "timeout_skipped"
        assert finished.state is JobState.COMPLETED

    assert len(workspaces) == 1
    cleanup_deadline = monotonic() + 3
    while workspaces[0].exists() and monotonic() < cleanup_deadline:
        sleep(0.02)
    assert not workspaces[0].exists(), "the workflow must reap the worker and remove the download directory"
    assert download_workers and all(not process.is_alive() for process in download_workers)


def test_image_only_request_exhausted_by_hard_cap_uses_source_preview(tmp_path, monkeypatch):
    image_path = tmp_path / "sheet_01.jpg"
    image_path.write_bytes(b"\xff\xd8\xff" + b"storyboard")
    entry = {"sheet_no": 1, "file": "storyboard/sheet_01.jpg", "frames": []}
    output = StoryboardOutput((image_path,), {"sheets": [entry], "algo_ver": analyze.VISION_ALGO_VERSION}, 16, 85)
    monkeypatch.setattr(analyze, "MAX_BASE64_BYTES", 1)
    finished, _ = _run_without_asr(
        tmp_path, monkeypatch, VisionStageResult("completed", storyboard=output), mock_summary=False,
    )
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["material_level"] == "M0"
    assert finished.metadata["summary_kind"] == "source_preview"
    markdown = (Path(finished.metadata["archive_path"]) / "index.md").read_text(encoding="utf-8")
    assert "没有可用于总结的画面或转写" in markdown


def test_import_settings_dialog_has_default_off_vision_and_no_helper_copy():
    ui = Path(__file__).resolve().parents[1] / "app" / "ui"
    html = (ui / "index.html").read_text(encoding="utf-8")
    css = (ui / "style.css").read_text(encoding="utf-8")
    dialog = re.search(r'<div class="confirm-dialog import-settings-dialog" id="import-settings-dialog".*?</div>\s*</section>\s*</div>', html, re.S)
    assert dialog is not None
    assert "导入与总结设置" in dialog.group(0)
    assert 'id="import-settings-vision-enabled"' in dialog.group(0)
    assert 'id="import-settings-vision-enabled" checked' not in dialog.group(0)
    assert "<small" not in dialog.group(0)
    assert "增加模型费用和处理时间" not in html
    assert ".intake-vision-control" not in css
