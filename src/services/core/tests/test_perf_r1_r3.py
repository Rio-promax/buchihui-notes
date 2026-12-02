from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.db.models import AnalysisRunRow, ContentRow, JobRow, RagSessionRow
from app.db.store import SQLiteStore
from app.knowledge import skills as skills_module


def test_r1_skill_catalog_cache_hit_and_invalidation(tmp_path: Path, monkeypatch) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "alpha.md").write_text("# Alpha\nPrompt v1", encoding="utf-8")
    ignored = skills_dir / "node_modules" / "pkg"
    ignored.mkdir(parents=True)
    (ignored / "ignored.md").write_text("should be skipped", encoding="utf-8")
    git_dir = skills_dir / ".git"
    git_dir.mkdir()
    (git_dir / "config.md").write_text("should be skipped", encoding="utf-8")

    read_calls = 0
    original_read = skills_module._read_skill_file

    def counting_read(root: Path, path: Path):
        nonlocal read_calls
        read_calls += 1
        return original_read(root, path)

    monkeypatch.setattr(skills_module, "_read_skill_file", counting_read)

    first = skills_module.list_skill_documents(skills_dir)
    assert [doc.path for doc in first] == ["alpha.md"]
    assert read_calls == 1

    second = skills_module.list_skill_documents(skills_dir)
    assert [doc.path for doc in second] == ["alpha.md"]
    assert read_calls == 1

    # Adding a new file invalidates the cache.
    (skills_dir / "beta.md").write_text("# Beta\nPrompt v2", encoding="utf-8")
    third = skills_module.list_skill_documents(skills_dir)
    assert [doc.path for doc in third] == ["alpha.md", "beta.md"]
    assert read_calls == 3

    # Deleting a file invalidates the cache.
    (skills_dir / "alpha.md").unlink()
    fourth = skills_module.list_skill_documents(skills_dir)
    assert [doc.path for doc in fourth] == ["beta.md"]
    assert read_calls == 4


def test_r2_sqlite_pragmas_and_query_plan_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "perf_r2.db"
    store = SQLiteStore(f"sqlite:///{db_path.as_posix()}")

    with store.engine.connect() as conn:
        journal_mode = conn.exec_driver_sql("PRAGMA journal_mode").scalar_one()
        synchronous = conn.exec_driver_sql("PRAGMA synchronous").scalar_one()
        busy_timeout = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()

        assert str(journal_mode).lower() == "wal"
        assert int(synchronous) == 1  # NORMAL
        assert int(busy_timeout) == 5000

        jobs_plan = " ".join(
            str(row[3])
            for row in conn.exec_driver_sql(
                "EXPLAIN QUERY PLAN SELECT id FROM jobs ORDER BY created_at DESC LIMIT 50"
            ).fetchall()
        )
        assert "ix_jobs_created_at" in jobs_plan
        assert "TEMP B-TREE" not in jobs_plan

        sessions_plan = " ".join(
            str(row[3])
            for row in conn.exec_driver_sql(
                "EXPLAIN QUERY PLAN SELECT id FROM rag_sessions "
                "WHERE deleted_at IS NULL AND archived_at IS NULL "
                "ORDER BY updated_at DESC LIMIT 50"
            ).fetchall()
        )
        assert "ix_rag_sessions_list" in sessions_plan
        assert "TEMP B-TREE" not in sessions_plan

        contents_plan = " ".join(
            str(row[3])
            for row in conn.exec_driver_sql(
                "EXPLAIN QUERY PLAN SELECT id FROM content_items "
                "WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT 50"
            ).fetchall()
        )
        assert "ix_content_items_deleted_created" in contents_plan
        assert "TEMP B-TREE" not in contents_plan


def test_r3_compact_history_jobs_contract_and_gzip(tmp_path: Path) -> None:
    db_path = tmp_path / "perf_r3.db"
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    app = create_app(
        database_url=f"sqlite:///{db_path.as_posix()}",
        archive_root=archive_root,
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    now = datetime.now(UTC)

    with store.session_factory.begin() as session:
        content = ContentRow(
            id="content_r3_1",
            kind="video",
            title="R3 契约测试视频 " + ("长标题" * 20),
            platform="bilibili",
            canonical_url="https://www.bilibili.com/video/BV1xx411c7mD",
            author="测试UP",
            category="未分类",
            favorite=True,
            introduction="简介内容 " + ("A" * 400),
            created_at=now,
            updated_at=now,
        )
        run = AnalysisRunRow(
            id="run_r3_1",
            content_id="content_r3_1",
            status="completed",
            settings_snapshot={"summary_prompt": "X" * 2000, "extra": "Y" * 1000},
            prompt_version="v1",
            created_at=now,
            updated_at=now,
        )
        job = JobRow(
            id="job_r3_1",
            analysis_run_id="run_r3_1",
            type="analyze_url",
            state="completed",
            attempt=1,
            progress=100,
            checkpoint="indexed",
            metadata_json={
                "archive_path": str(archive_root / "2026-12" / "item"),
                "summary_preview": "摘要预览",
                "source_url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "collection_id": "col_1",
                "collection_title": "合集一",
                "collection_total": 3,
                "asr_stats": {
                    "phase_seconds": {"decode": 1.2, "transcribe": 3.4},
                    "batch_selection": "auto:a,b,c",
                },
            },
            created_at=now,
            started_at=now,
            completed_at=now,
            updated_at=now,
        )
        session.add(content)
        session.flush()
        session.add(run)
        session.flush()
        session.add(job)

    client = TestClient(app)

    full_jobs = client.get("/api/v1/jobs").json()
    compact_jobs = client.get("/api/v1/jobs?compact=true").json()
    assert len(full_jobs) == 1 and len(compact_jobs) == 1

    # UI-read fields on JobResponse must match 100%
    ui_job_fields = (
        "id", "type", "analysis_run_id", "state", "execution_state", "queue_state",
        "attempt", "progress", "checkpoint", "summary_preview", "source_url",
        "created_at", "started_at", "completed_at", "content_id", "content_title",
        "content_platform", "content_author", "collection_id", "collection_title",
        "collection_total", "stage_results",
    )
    for field in ui_job_fields:
        assert compact_jobs[0].get(field) == full_jobs[0].get(field), f"Mismatch on job.{field}"

    for omitted in ("archive_path", "asr_phase_seconds", "asr_batch_selection"):
        assert omitted not in compact_jobs[0]
    assert all(value is not None for value in compact_jobs[0].values())

    full_history = client.get("/api/v1/history").json()
    compact_history_resp = client.get(
        "/api/v1/history?compact=true",
        headers={"Accept-Encoding": "gzip"},
    )
    assert compact_history_resp.status_code == 200
    assert compact_history_resp.headers.get("content-encoding") == "gzip"
    compact_history = compact_history_resp.json()
    assert len(full_history) == 1 and len(compact_history) == 1

    assert compact_history[0]["run"]["settings_snapshot"] == {}
    ui_content_fields = (
        "id", "kind", "title", "platform", "canonical_url", "author",
        "favorite", "introduction", "created_at", "updated_at",
    )
    for field in ui_content_fields:
        assert compact_history[0]["content"].get(field) == full_history[0]["content"].get(field)
    for omitted in ("archive_path", "asr_phase_seconds", "asr_batch_selection"):
        assert omitted not in compact_history[0]["job"]
