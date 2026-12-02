from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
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
