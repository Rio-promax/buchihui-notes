from __future__ import annotations

import json
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from app.api import main as api_main
from app.api.main import create_app
from app.archive.schema import ARCHIVE_SCHEMA_VERSION
from app.archive.writer import render_markdown
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.knowledge.ask_index import AskIndex
from app.knowledge.rag import RagService


def test_r13_edit_full_summary_syncs_summary_archive_and_index_but_not_partial(tmp_path: Path, monkeypatch) -> None:
    archive_root = tmp_path / "archives"
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=archive_root,
    )
    client = TestClient(app)
    store = app.state.store

    content = store.create_content(
        kind=ContentKind.VIDEO,
        title="全量与局部版本同步测试",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1testSync01",
        content_hash="hash-r13",
    )
    _, job = store.create_analysis_run(content.id, AnalysisSettings("test-model"))
    archive_dir = archive_root / "item_r13"
    archive_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": ARCHIVE_SCHEMA_VERSION,
        "content_id": content.id,
        "content_hash": "hash-r13",
        "title": content.title,
        "source_platform": "bilibili",
        "source_url": "https://www.bilibili.com/video/BV1testSync01",
        "transcript_source": "subtitle",
        "analyzed_at": "2026-11-30T10:00:00Z",
        "model": "test-model",
        "prompt_version": "v1",
        "tags": [],
    }
    (archive_dir / "record.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (archive_dir / "index.md").write_text(render_markdown(record, "# 原全文总结"), encoding="utf-8")
    job.metadata["archive_path"] = str(archive_dir)
    job.state = JobState.COMPLETED
    store.save_job(job)
    store.upsert_summary(content.id, "# 原全文总结", transcript_text="原始逐字稿文本", source_note="保留备注")

    full_v1 = store.create_summary_version(content.id, "# 原全文总结", template="general", origin="original")
    partial_v2 = store.create_summary_version(
        content.id,
        "## 第一章局部总结",
        template="general",
        origin="partial",
        chapter_title=None,
        source_start_seconds=0.0,
        source_end_seconds=30.0,
    )

    synced_ids: list[str] = []
    client.get("/api/v1/ask/catalog")
    monkeypatch.setattr(app.state.ask_index, "sync_latest", lambda cid: synced_ids.append(cid))

    # Editing a chapter-less partial version must NOT overwrite full summary, index.md, or AskIndex.
    partial_edit = client.put(
        f"/api/v1/contents/{content.id}/summary-versions/{partial_v2.id}",
        json={"markdown": "## 修改后的局部总结"},
    )
    assert partial_edit.status_code == 201, partial_edit.text
    assert store.get_summary(content.id) == "# 原全文总结"
    assert store.get_transcript_text(content.id) == "原始逐字稿文本"
    assert "# 原全文总结" in (archive_dir / "index.md").read_text(encoding="utf-8")
    assert synced_ids == []

    # Editing a full version syncs summary_text (preserving transcript_text), index.md, and AskIndex.
    full_edit = client.put(
        f"/api/v1/contents/{content.id}/summary-versions/{full_v1.id}",
        json={"markdown": "# 更新后的全文总结"},
    )
    assert full_edit.status_code == 201, full_edit.text
    assert store.get_summary(content.id) == "# 更新后的全文总结"
    assert store.get_transcript_text(content.id) == "原始逐字稿文本"
    index_text = (archive_dir / "index.md").read_text(encoding="utf-8")
    assert "# 更新后的全文总结" in index_text
    assert synced_ids == [content.id]


def test_r14_freeze_scope_supports_untagged_and_legacy_favorite_snapshots(tmp_path: Path) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    store = app.state.store
    tag = store.create_tag("AI")

    c_tagged = store.create_content(
        kind=ContentKind.ARTICLE,
        title="有标签文章",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h1",
    )
    c_untagged_legacy_saved = store.create_content(
        kind=ContentKind.ARTICLE,
        title="无标签收藏文章",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h2",
    )
    store.update_content(c_tagged.id, tag_ids=[tag.id])

    for idx, cid in enumerate((c_tagged.id, c_untagged_legacy_saved.id), start=1):
        _, job = store.create_analysis_run(cid, AnalysisSettings("test-model"))
        archive_dir = tmp_path / "archives" / f"a{idx}"
        archive_dir.mkdir(parents=True, exist_ok=True)
        job.metadata["archive_path"] = str(archive_dir)
        job.state = JobState.COMPLETED
        store.save_job(job)

    rag = RagService(store, AskIndex(store, archive_root=tmp_path / "archives"))
    untagged_scope = rag.freeze_scope({"kind": "all", "untagged": True})
    assert untagged_scope["untagged"] is True
    assert untagged_scope["content_ids"] == [c_untagged_legacy_saved.id]

    tag_scope = rag.freeze_scope({"kind": "all", "tag_ids": [tag.id]})
    assert tag_scope["content_ids"] == [c_tagged.id]

    fav_scope = rag.freeze_scope({
        "kind": "favorites",
        "content_ids": [c_untagged_legacy_saved.id],
        "favorite_folder_ids": ["legacy-folder-id"],
    })
    assert fav_scope["kind"] == "selected"
    assert fav_scope["content_ids"] == [c_untagged_legacy_saved.id]


def test_r14_followup_dispatches_saved_legacy_scope(tmp_path: Path, monkeypatch) -> None:
    archive_root = tmp_path / "archives"
    app = create_app(database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
                     archive_root=archive_root)
    store = app.state.store
    tag = store.create_tag("scope")
    scoped = store.create_content(kind=ContentKind.ARTICLE, title="Scoped", platform=SourcePlatform.LOCAL)
    outside = store.create_content(kind=ContentKind.ARTICLE, title="Outside", platform=SourcePlatform.LOCAL)
    store.update_content(scoped.id, tag_ids=[tag.id])
    for content in (scoped, outside):
        _, job = store.create_analysis_run(content.id, AnalysisSettings("test-model"))
        directory = archive_root / content.id
        directory.mkdir(parents=True)
        job.metadata["archive_path"] = str(directory)
        job.state = JobState.COMPLETED
        store.save_job(job)
    service = RagService(store, AskIndex(store, archive_root=archive_root))
    app.state.rag_service = service
    legacy_scope = {"kind": "all", "tag_ids": [tag.id]}
    session_id = service.rag_store.create_session("Legacy session", legacy_scope)["id"]
    dispatched = Event()
    worker_input = []
    monkeypatch.setattr(api_main, "_read_ask_siliconflow_key", lambda store: ("test-only", "configured"))
    monkeypatch.setattr(service, "ask_settings", lambda: {"configured": True})

    def capture_query(query_id):
        worker_input.append(service.rag_store.get_query(query_id)["scope"])
        dispatched.set()

    monkeypatch.setattr(service, "run_query", capture_query)
    with TestClient(app) as client:
        response = client.post("/api/v1/ask/queries", json={"session_id": session_id, "question": "Continue"})
        assert response.status_code == 202, response.text
        assert dispatched.wait(5)
    assert worker_input[0]["content_ids"] == [scoped.id]
    assert service.rag_store.get_session(session_id)["scope"]["content_ids"] == [scoped.id]
