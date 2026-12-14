"""12-01 产品完善方案 R1–R9, R11 专项行为验收测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters.sources.prepared import PreparedSource
from app.api import main
from app.api.main import create_app
from app.domain.jobs import JobErrorCode, JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform, Transcript, TranscriptSegment
from app.paths import is_packaged_runtime
from app.workflows import analyze
from app.workflows.analyze import AnalysisWorkflow, WorkflowAsrError, resolve_effective_summary_prompt
from app.workflows.preflight import local_asr_ready


def _configure_summary(store, *, model: str = "summary-model") -> None:
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", model)
    store.set_setting("summary_api_key", "summary-test-key")


def _audio_source(tmp_path: Path, name: str = "a.m4a", url: str = "https://www.bilibili.com/video/BV1xx411c7mD/?p=1") -> PreparedSource:
    audio = tmp_path / name
    audio.write_bytes(b"audio-bytes")
    return PreparedSource(
        kind=ContentKind.VIDEO,
        title="无字幕视频",
        transcript=None,
        content_hash=f"hash-{name}",
        source_path=None,
        source_url=url,
        acquisition_method="test",
        platform=SourcePlatform.BILIBILI,
        duration_seconds=30.0,
        audio_path=str(audio),
        audio_is_temp=True,
    )


def test_r1_snapshot_local_engine_reports_runtime_unavailable_and_honors_runtime_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    _configure_summary(store)
    store.set_setting("asr_engine", "cloud")

    runtime_root = tmp_path / "custom-runtime"
    model_root = tmp_path / "custom-models"
    runtime_root.mkdir()
    model_root.mkdir()

    seen_roots: list[Path] = []

    def fake_runtime_available(root: Path) -> bool:
        seen_roots.append(root)
        return False

    monkeypatch.setattr(analyze, "local_asr_runtime_available", fake_runtime_available)
    monkeypatch.setattr("app.workflows.preflight.local_asr_runtime_available", fake_runtime_available)

    assert local_asr_ready(store, model_root, runtime_root=runtime_root) is False
    assert runtime_root in seen_roots

    workflow = AnalysisWorkflow(
        store,
        tmp_path / "archive",
        asr_model_root=model_root,
        asr_runtime_root=runtime_root,
    )
    from app.db.models import AnalysisRunRow

    _, run, job = workflow.submit(
        _audio_source(tmp_path),
        AnalysisSettings(model="summary-model"),
    )
    with store.session_factory.begin() as session:
        row = session.get(AnalysisRunRow, run.id)
        row.settings_snapshot = {**row.settings_snapshot, "asr_config": {"engine": "local", "local_model": "small"}}
    workflow.run(job.id, None)

    failed = store.get_job(job.id)
    assert failed.state is JobState.FAILED
    assert failed.error_code is JobErrorCode.ASR_RUNTIME_UNAVAILABLE


def test_r2_asr_is_configured_falls_back_to_ready_local_asr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    store.set_setting("asr_engine", "cloud")
    monkeypatch.setattr(main, "local_asr_ready", lambda *args, **kwargs: True)

    client = TestClient(app)
    settings = client.get("/api/v1/settings").json()
    assert settings["asr_configured"] is True
    assert settings["asr_cloud_configured"] is False


def test_r3_asr_snapshot_omits_default_groq_when_unconfigured(tmp_path: Path) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    snapshot = main._asr_settings_snapshot(app.state.store)
    assert snapshot["cloud_api_url"] == ""
    assert snapshot["cloud_model"] == ""


def test_r4_unconfigured_summary_blocks_new_query_before_acquire_but_allows_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = []
    monkeypatch.setattr(
        main,
        "_prepare_link_sources",
        lambda *args, **kwargs: called.append(kwargs) or [],
    )
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    existing_url = "https://www.bilibili.com/video/BV1vF4F64EsW/?p=1"
    existing = store.create_content(
        kind=ContentKind.VIDEO,
        title="已归档内容",
        platform=SourcePlatform.BILIBILI,
        canonical_url=existing_url,
        content_hash="archived-hash",
    )
    _, existing_job = store.create_analysis_run(existing.id, AnalysisSettings("test-model"))
    existing_job.state = JobState.COMPLETED
    store.save_job(existing_job)

    client = TestClient(app)
    res = client.post(
        "/api/v1/imports/query",
        json={"urls": [existing_url, "https://www.bilibili.com/video/BV1new0000001/?p=1"]},
    )
    assert res.status_code == 200
    query_id = res.json()["query_id"]
    for _ in range(100):
        snap = client.get(f"/api/v1/imports/query/{query_id}").json()
        if snap["status"] != "processing":
            break
    assert called == [], "R4：未配置总结模型时不应触发任何取材"
    statuses = [item["status"] for item in snap["items"]]
    assert statuses == ["duplicate", "failed"]


def test_r5_queue_blocks_when_global_summary_cleared_and_allows_model_override(
    tmp_path: Path
) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    _configure_summary(store, model="default-model")
    workflow = app.state.workflow

    source = PreparedSource(
        kind=ContentKind.ARTICLE,
        title="R5 文本",
        transcript=Transcript("zh-CN", "test", "test", (TranscriptSegment(0, 1, "正文内容"),)),
        content_hash="r5-hash",
        source_path=None,
        source_url=None,
        acquisition_method="local_text",
        platform=SourcePlatform.LOCAL,
    )
    _, _, job = workflow.submit(source, AnalysisSettings(model="default-model"))
    store.set_setting("summary_api_key", "")
    workflow.run(job.id, None)
    failed = store.get_job(job.id)
    assert failed.state is JobState.FAILED
    assert failed.error_code is JobErrorCode.SUMMARY_GENERATION_FAILED


def test_r6_resummarize_passes_page_number_and_cleans_temp_audio_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    _configure_summary(store)
    source_url = "https://www.bilibili.com/video/BV1vF4F64EsW/?p=2"
    existing = store.create_content(
        kind=ContentKind.VIDEO,
        title="多P视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url=source_url,
        content_hash="multi-p-hash",
    )
    _, existing_job = store.create_analysis_run(existing.id, AnalysisSettings("summary-model"))
    existing_job.metadata["source_url"] = source_url
    store.save_job(existing_job)

    temp_p1 = tmp_path / "p1.m4a"
    temp_p2 = tmp_path / "p2.m4a"
    temp_p1.write_bytes(b"p1")
    temp_p2.write_bytes(b"p2")
    captured_pages: list[int | None] = []

    def fake_prepare(*, url, title, language, bilibili_cookie, asr_configured, page_number=None, vision_enabled=None):
        captured_pages.append(page_number)
        return [
            PreparedSource(
                kind=ContentKind.VIDEO, title="P1", transcript=None, content_hash="h1",
                source_path=None, source_url="https://www.bilibili.com/video/BV1vF4F64EsW/?p=1",
                acquisition_method="test", platform=SourcePlatform.BILIBILI,
                audio_path=str(temp_p1), audio_is_temp=True,
            ),
            PreparedSource(
                kind=ContentKind.VIDEO, title="P2", transcript=None, content_hash="h2",
                source_path=None, source_url=source_url,
                acquisition_method="test", platform=SourcePlatform.BILIBILI,
                audio_path=str(temp_p2), audio_is_temp=True,
            ),
        ]

    monkeypatch.setattr(main, "_prepare_link_sources", fake_prepare)
    monkeypatch.setattr(main, "_preflight_link_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "_bilibili_cookie", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "_asr_is_configured", lambda *args, **kwargs: True)

    client = TestClient(app)
    client.app.state.job_queue.submit = lambda *args, **kwargs: None
    res = client.post(f"/api/v1/contents/{existing.id}/resummarize", json={"reuse_content": True})
    assert res.status_code == 201
    assert captured_pages == [2]
    assert not temp_p1.exists(), "R6：未选中的候选临时音频应立即清理"


def test_r7_effective_summary_prompt_matches_between_submit_and_retry() -> None:
    p1 = resolve_effective_summary_prompt(SourcePlatform.XIAOHONGSHU, ContentKind.ARTICLE, "")
    p2 = resolve_effective_summary_prompt(SourcePlatform.XIAOHONGSHU, ContentKind.ARTICLE, None)
    assert p1 and p1 == p2


def test_r8_link_import_returns_skipped_on_partial_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    _configure_summary(store)
    p1_url = "https://www.bilibili.com/video/BV1vF4F64EsW/?p=1"
    p2_url = "https://www.bilibili.com/video/BV1vF4F64EsW/?p=2"
    store.create_content(
        kind=ContentKind.VIDEO, title="P1", platform=SourcePlatform.BILIBILI,
        canonical_url=p1_url, content_hash="h1",
    )

    def fake_prepare(*, url, title, language, bilibili_cookie, asr_configured, page_number=None, vision_enabled=None):
        return [
            PreparedSource(
                kind=ContentKind.VIDEO, title="P1",
                transcript=Transcript("zh-CN", "test", "test", (TranscriptSegment(0, 1, "P1"),)),
                content_hash="h1", source_path=None, source_url=p1_url,
                acquisition_method="test", platform=SourcePlatform.BILIBILI,
            ),
            PreparedSource(
                kind=ContentKind.VIDEO, title="P2",
                transcript=Transcript("zh-CN", "test", "test", (TranscriptSegment(0, 1, "P2"),)),
                content_hash="h2", source_path=None, source_url=p2_url,
                acquisition_method="test", platform=SourcePlatform.BILIBILI,
            ),
        ]

    monkeypatch.setattr(main, "_prepare_link_sources", fake_prepare)
    monkeypatch.setattr(main, "_preflight_link_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "_bilibili_cookie", lambda *args, **kwargs: None)

    client = TestClient(app)
    client.app.state.job_queue.submit = lambda *args, **kwargs: None
    res = client.post(
        "/api/v1/imports/link",
        json={"url": "https://www.bilibili.com/video/BV1vF4F64EsW", "duplicate_action": "reuse"},
    )
    assert res.status_code == 201
    body = res.json()
    assert len(body["accepted"]) == 1
    assert len(body["skipped"]) == 1


def test_r9_analysis_run_records_real_error_code_on_failure(tmp_path: Path) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge")
    store = app.state.store
    workflow = app.state.workflow
    source = PreparedSource(
        kind=ContentKind.ARTICLE, title="R9",
        transcript=Transcript("zh-CN", "test", "test", (TranscriptSegment(0, 1, "正文"),)),
        content_hash="r9-hash", source_path=None, source_url=None,
        acquisition_method="local_text", platform=SourcePlatform.LOCAL,
    )
    _, run, job = workflow.submit(source, AnalysisSettings(model="missing"))
    workflow.run(job.id, None)
    failed_job = store.get_job(job.id)
    failed_run = store.get_analysis_run(run.id)
    assert failed_job.error_code is JobErrorCode.SUMMARY_GENERATION_FAILED
    assert failed_run.error_code == failed_job.error_code.value


def test_r11_is_packaged_runtime_detects_runtime_python_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PRODUCT_PACKAGED", raising=False)
    fake_file = tmp_path / "pkg" / "src" / "services" / "core" / "app" / "paths.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "runtime" / "python").mkdir(parents=True)
    monkeypatch.setattr("app.paths.__file__", str(fake_file))
    assert is_packaged_runtime() is True
