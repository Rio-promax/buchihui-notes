from __future__ import annotations

from datetime import UTC, datetime
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api import main as api_main
from app.archive.schema import render_markdown
from app.archive import purge as archive_purge
from app.db.models import AnalysisRunRow, ContentRow, JobRow
from app.db.store import SQLiteStore


def _seed_trash_item(
    store: SQLiteStore,
    archive_root: Path,
    *,
    content_id: str,
    title: str,
) -> Path:
    now = datetime.now(UTC)
    item_dir = archive_root / "2026-12" / content_id
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "index.md").write_text(f"# {title}\n", encoding="utf-8")
    (item_dir / "record.json").write_text("{}", encoding="utf-8")
    with store.session_factory.begin() as session:
        content = ContentRow(
            id=content_id,
            kind="article",
            title=title,
            platform="web",
            canonical_url=f"https://example.test/{content_id}",
            category="未分类",
            deleted_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(content)
        session.flush()
        run = AnalysisRunRow(
            id=f"run_{content_id}",
            content_id=content_id,
            status="completed",
            settings_snapshot={},
            prompt_version="v1",
            created_at=now,
            updated_at=now,
        )
        session.add(run)
        session.flush()
        job = JobRow(
            id=f"job_{content_id}",
            analysis_run_id=f"run_{content_id}",
            type="analyze_url",
            state="completed",
            attempt=1,
            progress=100,
            checkpoint="indexed",
            metadata_json={"archive_path": str(item_dir)},
            created_at=now,
            started_at=now,
            completed_at=now,
            updated_at=now,
        )
        session.add(job)
    return item_dir


def test_r7_confirm_scan_import_marks_candidates_unselectable(
    tmp_path: Path, monkeypatch
) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r7.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    app.state.store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    app.state.store.set_setting("summary_model", "gpt-4o-mini")
    app.state.store.set_setting("summary_api_key", "secret")
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *args, **kwargs: None)

    scan_id = "scan-r7-1"
    app.state.favorite_scans[scan_id] = {
        "scan_id": scan_id,
        "status": "running",
        "total": 3,
        "fetched_count": 2,
        "candidates": [
            {
                "candidate_id": "video:BV1",
                "url": "https://www.bilibili.com/video/BV1",
                "title": "视频1",
                "selectable": True,
                "duplicate_status": "new",
            },
            {
                "candidate_id": "video:BV2",
                "url": "https://www.bilibili.com/video/BV2",
                "title": "视频2",
                "selectable": True,
                "duplicate_status": "new",
            },
        ],
    }

    client = TestClient(app)
    resp = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json={"scan_id": scan_id, "candidate_ids": ["video:BV1"]},
    )
    assert resp.status_code == 201
    assert len(resp.json()["accepted"]) == 1

    # Subsequent scan poll state keeps BV1 unselectable & processing while BV2 remains selectable.
    cands = {c["candidate_id"]: c for c in app.state.favorite_scans[scan_id]["candidates"]}
    assert cands["video:BV1"]["selectable"] is False
    assert cands["video:BV1"]["duplicate_status"] == "processing"
    assert cands["video:BV2"]["selectable"] is True
    assert cands["video:BV2"]["duplicate_status"] == "new"


def test_r8_trash_restore_all_and_purge_all(tmp_path: Path, monkeypatch) -> None:
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r8.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    client = TestClient(app)

    # Empty trash is safe
    assert client.post("/api/v1/trash/restore-all").json() == {"succeeded": 0, "failed": []}
    assert client.post("/api/v1/trash/purge-all").json() == {"succeeded": 0, "failed": []}

    # Seed two trashed items and restore all
    _seed_trash_item(store, archive_root, content_id="c_r8_1", title="条目1")
    _seed_trash_item(store, archive_root, content_id="c_r8_2", title="条目2")
    assert len(client.get("/api/v1/trash").json()) == 2

    restore_resp = client.post("/api/v1/trash/restore-all")
    assert restore_resp.status_code == 200
    assert restore_resp.json() == {"succeeded": 2, "failed": []}
    assert client.get("/api/v1/trash").json() == []
    assert len(client.get("/api/v1/history").json()) == 2

    # Soft delete again, then purge all with one locked archive directory
    assert client.delete("/api/v1/contents/c_r8_1").status_code == 200
    assert client.delete("/api/v1/contents/c_r8_2").status_code == 200

    orig_stage = archive_purge.stage

    def flaky_stage(root, cid, dirs):
        if cid == "c_r8_1":
            raise archive_purge.PurgeStagingError("locked")
        return orig_stage(root, cid, dirs)

    monkeypatch.setattr(archive_purge, "stage", flaky_stage)
    purge_resp = client.post("/api/v1/trash/purge-all")
    assert purge_resp.status_code == 200
    data = purge_resp.json()
    assert data["succeeded"] == 1
    assert len(data["failed"]) == 1
    assert data["failed"][0]["content_id"] == "c_r8_1"

    # c_r8_2 is purged, c_r8_1 remains in trash
    remaining = client.get("/api/v1/trash").json()
    assert [item["content"]["id"] for item in remaining] == ["c_r8_1"]
    assert not (archive_root / "2026-12" / "c_r8_2").exists()
    assert (archive_root / "2026-12" / "c_r8_1").exists()


def test_r1_trash_bulk_actions_process_each_duplicate_content_id(tmp_path: Path) -> None:
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r1-duplicate-trash.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    for content_id in ("c_r1_dup_1", "c_r1_dup_2"):
        _seed_trash_item(
            store, archive_root, content_id=content_id, title="同源重复内容",
        )
    with store.session_factory.begin() as session:
        for content_id in ("c_r1_dup_1", "c_r1_dup_2"):
            row = session.get(ContentRow, content_id)
            assert row is not None
            row.platform = "bilibili"
            row.canonical_url = "https://www.bilibili.com/video/BV1PXxd6vEaM?p=1"

    with TestClient(app) as client:
        assert len(client.get("/api/v1/trash").json()) == 1

        restored = client.post("/api/v1/trash/restore-all")
        assert restored.status_code == 200
        assert restored.json() == {"succeeded": 2, "failed": []}
        assert all(store.get_content(item_id).deleted_at is None for item_id in (
            "c_r1_dup_1", "c_r1_dup_2",
        ))

        for content_id in ("c_r1_dup_1", "c_r1_dup_2"):
            store.soft_delete_content(content_id)
        purged = client.post("/api/v1/trash/purge-all")
        assert purged.status_code == 200
        assert purged.json() == {"succeeded": 2, "failed": []}
        with store.session_factory() as session:
            assert session.get(ContentRow, "c_r1_dup_1") is None
            assert session.get(ContentRow, "c_r1_dup_2") is None


def test_r7_archive_tag_and_introduction_writes_keep_both_updates(
    tmp_path: Path, monkeypatch,
) -> None:
    archive_root = tmp_path / "archive"
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r7-archive.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    item_dir = _seed_trash_item(
        store, archive_root, content_id="c_r7_archive", title="并发归档",
    )
    with store.session_factory.begin() as session:
        row = session.get(ContentRow, "c_r7_archive")
        assert row is not None
        row.deleted_at = None
        job = session.get(JobRow, "job_c_r7_archive")
        assert job is not None
        job.metadata_json = {**job.metadata_json, "archive_path": str(item_dir)}
    record = {
        "schema_version": "archive-v1",
        "content_id": "c_r7_archive",
        "title": "并发归档",
        "source_url": "https://example.test/c_r7_archive",
        "source_platform": "web",
        "analyzed_at": datetime.now(UTC).isoformat(),
        "model": "test",
        "prompt_version": "v1",
        "transcript_source": "web",
        "content_hash": None,
        "tags": [],
        "introduction": "",
    }
    (item_dir / "record.json").write_text(json.dumps(record), encoding="utf-8")
    (item_dir / "index.md").write_text(
        render_markdown(record, "正文。"), encoding="utf-8",
    )
    tag_a = store.create_tag("并发标签A")
    tag_b = store.create_tag("并发标签B")
    store.update_content("c_r7_archive", tag_ids=[tag_a.id], introduction="简介A")

    entered_write = Event()
    release_write = Event()
    original_write = api_main._write_archive_record_and_index

    def pause_first_write(record_path, index_path, record, markdown):
        if not entered_write.is_set():
            entered_write.set()
            if not release_write.wait(5):
                raise TimeoutError("archive write test timed out")
        return original_write(record_path, index_path, record, markdown)

    monkeypatch.setattr(api_main, "_write_archive_record_and_index", pause_first_write)
    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(api_main._sync_content_tags, store, "c_r7_archive", None)
        assert entered_write.wait(3)
        store.update_content(
            "c_r7_archive", tag_ids=[tag_a.id, tag_b.id], introduction="简介B",
        )
        tag_sync_started = Event()
        introduction_sync_started = Event()

        def sync_latest_tags() -> None:
            tag_sync_started.set()
            api_main._sync_content_tags(store, "c_r7_archive", None)

        def sync_latest_introduction() -> None:
            introduction_sync_started.set()
            api_main._sync_content_introduction(store, "c_r7_archive", None)

        second = executor.submit(sync_latest_tags)
        third = executor.submit(sync_latest_introduction)
        assert tag_sync_started.wait(2)
        assert introduction_sync_started.wait(2)
        assert not second.done() and not third.done()
        release_write.set()
        first.result(timeout=5)
        second.result(timeout=5)
        third.result(timeout=5)

    record = json.loads((item_dir / "record.json").read_text(encoding="utf-8"))
    markdown = (item_dir / "index.md").read_text(encoding="utf-8")
    assert set(record["tags"]) == {tag_a.name, tag_b.name}
    assert record["introduction"] == "简介B"
    assert tag_a.name in markdown and tag_b.name in markdown
    assert "简介B" in markdown


def test_batch_soft_delete_and_async_purge_all(tmp_path: Path) -> None:
    archive_root = tmp_path / "archive"
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'batch-delete-purge.db').as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    content_ids = [f"c_batch_{i}" for i in range(12)]
    for cid in content_ids:
        _seed_trash_item(store, archive_root, content_id=cid, title=f"批量条目{cid}")
    with store.session_factory.begin() as session:
        for cid in content_ids:
            row = session.get(ContentRow, cid)
            assert row is not None
            row.deleted_at = None

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/contents/batch-delete",
            json={"ids": [*content_ids, "c_missing_999"]},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["succeeded"] == content_ids
        assert payload["failed"] == [{"id": "c_missing_999", "reason": "content_not_found"}]
        assert len(client.get("/api/v1/trash").json()) == len(content_ids)

        purge_resp = client.post("/api/v1/trash/purge-all")
        assert purge_resp.status_code == 200
        assert purge_resp.json() == {"succeeded": len(content_ids), "failed": []}
        assert client.get("/api/v1/trash").json() == []
        for cid in content_ids:
            assert not (archive_root / "2026-12" / cid).exists()
        archive_purge.drain()
        staging = archive_root / archive_purge.STAGING_DIRECTORY
        if staging.exists():
            assert not any(staging.iterdir())
