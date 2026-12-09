from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.adapters.sources.prepared import PreparedSource
from app.api import main as main_mod
from app.api.main import create_app
from app.domain.models import (
    AnalysisSettings,
    ContentKind,
    SourcePlatform,
    SummaryStrength,
    Transcript,
    TranscriptSegment,
)
from app.workflows.usage_telemetry import build_usage_report, record_experience_event


def test_r9_experience_counts_idempotency_and_diagnostic_export(tmp_path: Path) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r9.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    store = app.state.store

    # Idempotent per entity_id
    record_experience_event(store, "import_success", entity_id="job-1")
    record_experience_event(store, "import_success", entity_id="job-1")
    record_experience_event(store, "import_success", entity_id="job-2")
    record_experience_event(store, "summary_success", entity_id="job-1")
    record_experience_event(store, "summary_success", entity_id="job-1")
    record_experience_event(store, "archive_success", entity_id="content-1")
    record_experience_event(store, "ai_ask_enable")
    first_report = build_usage_report(store)
    first_enabled_at = first_report["experience_counts"]["ai_ask_first_enabled_at"]
    assert first_enabled_at is not None
    record_experience_event(store, "ai_ask_enable")
    record_experience_event(store, "ai_ask_submit", entity_id="q-1")
    record_experience_event(store, "ai_ask_submit", entity_id="q-1")

    client = TestClient(app)
    resp = client.post("/api/v1/diagnostics/export")
    assert resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        usage = json.loads(zf.read("usage_report.json").decode("utf-8"))
    counts = usage["experience_counts"]
    assert counts["app_version"] == usage["app_version"]
    assert counts["since"] is not None
    assert counts["until"] is not None
    assert counts["import_success_count"] == 2
    assert counts["summary_success_count"] == 1
    assert counts["archive_success_count"] == 1
    assert counts["ai_ask_enable_count"] == 2
    assert counts["ai_ask_first_enabled_at"] == first_enabled_at
    assert counts["ai_ask_submit_count"] == 1


def test_r10_archive_succeeds_without_embedding_and_handles_retry(
    tmp_path: Path, monkeypatch
) -> None:
    original_ask_index = main_mod.AskIndex

    def local_only_ask_index(store, archive_root, **kwargs):
        kwargs["chunk_boundary_proposer"] = None
        kwargs["chunking_model"] = None
        return original_ask_index(store, archive_root, **kwargs)

    monkeypatch.setattr(main_mod, "AskIndex", local_only_ask_index)
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r10.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store = app.state.store
    store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    store.set_setting("summary_model", "gpt-4o-mini")
    store.set_setting("summary_api_key", "secret")

    # Stub summary generation so workflow runs deterministically offline.
    from app.adapters.summary.openai_compatible import OpenAICompatibleSummarizer, SummaryResult

    monkeypatch.setattr(
        OpenAICompatibleSummarizer,
        "summarize_chunks",
        lambda self, *args, **kwargs: SummaryResult(
            overview="总结概览",
            key_points=("要点1",),
            markdown="# 测试标题\n\n## 概览\n\n总结概览\n",
        ),
    )
    monkeypatch.setattr(
        OpenAICompatibleSummarizer,
        "generate_introduction",
        lambda self, *args, **kwargs: "这是一段简介。",
    )
    from app.knowledge.rag import RagService
    monkeypatch.setattr(
        RagService, "run_tagging", lambda self, content_id: {"status": "complete"},
    )

    source = PreparedSource(
        kind=ContentKind.ARTICLE,
        title="R10 测试文章",
        transcript=Transcript(
            "zh-CN",
            "web",
            "test",
            (TranscriptSegment(0, 1, "第一段正文内容用于归档测试。"),),
        ),
        content_hash="r10-hash-1",
        source_path=None,
        source_url="https://example.test/r10",
        acquisition_method="test",
        platform=SourcePlatform.WEB,
    )
    settings = AnalysisSettings(
        summary_provider="openai-compatible",
        model="gpt-4o-mini",
        strength=SummaryStrength.QUICK,
    )
    content, _run, job = app.state.workflow.submit(source, settings)
    app.state.workflow.run(job.id, transcript=source.transcript)
    app.state.ask_index_content_futures[content.id].result(timeout=10)

    # Without retrieval key: archive succeeded, embedding disabled, content browsable!
    saved_job = store.get_job(job.id)
    assert saved_job.state.value == "completed"
    assert saved_job.metadata["stage_results"]["archive"] == "completed"
    assert saved_job.metadata["stage_results"]["embedding"] == "disabled"
    assert app.state.ask_index.search_keyword("第一段正文内容用于归档测试")

    client = TestClient(app)
    history = client.get("/api/v1/history").json()
    assert len(history) == 1
    assert history[0]["content"]["id"] == content.id

    # Now configure retrieval key, simulate embedding failure then retry success.
    store.set_secret_setting("ai_ask_siliconflow_api_key", "sf-test-key", purpose="AI 问答硅基流动 API Key")

    class FakeResult:
        def __init__(self, ok: bool) -> None:
            self.status = "indexed" if ok else "failed"
            self.vector_status = "indexed" if ok else "failed"
            self.error_code = None if ok else "vector_unavailable"
            self.vector_error_code = None if ok else "vector_unavailable"

    class FakeIndex:
        profile_id = "prof-1"
        vector_configured = True
        rerank_backend = None
        _new_profile = False
        vector_error_message = None

        def close(self) -> None:
            pass

        def __init__(self) -> None:
            self.should_fail = True

        def sync_latest(self, cid: str):
            return FakeResult(not self.should_fail)

        def read_content_spans(self, cid: str, *, evidence_kind: str):
            return ()

        def coverage_snapshot(self):
            return {"total_completed": 1, "pending": 0, "failed": 0, "indexed": 1, "partial": 0}

        def vector_state_coverage_snapshot(self):
            return {"total_completed": 1, "pending": 0, "failed": 0, "indexed": 1, "partial": 0, "errors": []}

        def backfill(self):
            return {"indexed": 1, "failed": 0}

    fake_index = FakeIndex()
    monkeypatch.setattr(app.state, "ask_index", fake_index)

    # Trigger async embedding directly via retry endpoint with failure -> job stays completed!
    retry_fail = client.post(f"/api/v1/jobs/{job.id}/embedding/retry")
    assert retry_fail.status_code == 202
    app.state.rag_tag_executor.shutdown(wait=True)
    # Re-create executor for subsequent submit in test
    from concurrent.futures import ThreadPoolExecutor
    app.state.rag_tag_executor = ThreadPoolExecutor(max_workers=1)

    after_fail = store.get_job(job.id)
    assert after_fail.state.value == "completed"
    assert after_fail.metadata["stage_results"]["embedding"] == "failed"

    # Now succeed on retry
    fake_index.should_fail = False
    retry_ok = client.post(f"/api/v1/jobs/{job.id}/embedding/retry")
    assert retry_ok.status_code == 202
    app.state.rag_tag_executor.shutdown(wait=True)
    app.state.rag_tag_executor = ThreadPoolExecutor(max_workers=1)

    after_ok = store.get_job(job.id)
    assert after_ok.state.value == "completed"
    assert after_ok.metadata["stage_results"]["embedding"] == "completed"

    # Simulate interrupted embedding ("running") across app restart -> startup recovery re-enqueues it.
    after_ok.metadata["stage_results"]["embedding"] = "running"
    store.save_job(after_ok)
    restarted_app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r10.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    monkeypatch.setattr(restarted_app.state, "ask_index", fake_index)
    with TestClient(restarted_app):
        restarted_app.state.rag_tag_executor.shutdown(wait=True)
    recovered_job = restarted_app.state.store.get_job(job.id)
    assert recovered_job.state.value == "completed"
    assert recovered_job.metadata["stage_results"]["embedding"] == "completed"
