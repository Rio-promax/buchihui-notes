import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.archive.schema import build_record
from app.db.orphan_recovery import RecoverySchemaError, recover_orphaned_history
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from tools.recover_orphaned_history import main as recovery_cli


def make_store(tmp_path: Path):
    database = tmp_path / "isolated.db"
    archive_root = tmp_path / "a"
    archive_root.mkdir()
    store = SQLiteStore(f"sqlite:///{database.as_posix()}")
    return store, database, archive_root


def create_content(store: SQLiteStore, title: str):
    return store.create_content(
        kind=ContentKind.VIDEO,
        title=title,
        platform=SourcePlatform.BILIBILI,
        canonical_url=f"https://www.bilibili.com/video/{title}",
        author="isolated-test",
        language="zh-CN",
    )


def create_run(store: SQLiteStore, content_id: str):
    return store.create_analysis_run(content_id, AnalysisSettings(model="test-model"))


def finish_run(store: SQLiteStore, run, status: str = "completed"):
    run.status = status
    run.updated_at = datetime.now(UTC)
    store.save_analysis_run(run)


def remove_job(store: SQLiteStore, job_id: str):
    with store.engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM job_events WHERE job_id = ?", (job_id,))
        connection.exec_driver_sql("DELETE FROM jobs WHERE id = ?", (job_id,))


def write_archive(
    archive_root: Path,
    content,
    *,
    folder: str | None = None,
    include_summary: bool = True,
    include_transcript: bool = True,
    analyzed_at: datetime | None = None,
):
    directory = archive_root / folder if folder else archive_root
    directory.mkdir(parents=True, exist_ok=True)
    record = build_record(
        content,
        model="archive-model",
        prompt_version="archive-prompt-v3",
        transcript_source="asr",
        analyzed_at=analyzed_at or datetime.now(UTC),
    )
    (directory / "record.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )
    if include_summary:
        (directory / "index.md").write_text("# Isolated summary\n", encoding="utf-8")
    if include_transcript:
        (directory / "transcript.json").write_text('{"segments": []}', encoding="utf-8")
    return directory


def test_preview_is_read_only_and_apply_restores_hidden_history_idempotently(tmp_path, capsys):
    store, database, archive_root = make_store(tmp_path)
    content = create_content(store, "completed-orphan")
    run, job = create_run(store, content.id)
    finish_run(store, run)
    store.upsert_summary(content.id, "Persisted summary")
    archive = write_archive(archive_root, content)
    remove_job(store, job.id)

    deleted_content = create_content(store, "soft-deleted-orphan")
    deleted_run, deleted_job = create_run(store, deleted_content.id)
    finish_run(store, deleted_run)
    remove_job(store, deleted_job.id)
    store.soft_delete_content(deleted_content.id)

    assert recovery_cli(
        ["--database", str(database), "--archive-root", str(archive_root)]
    ) == 0
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["mode"] == "preview"
    assert cli_result["candidate_count"] == 1
    assert cli_result["recovered_count"] == 0
    assert store.list_content_jobs(content.id) == []

    preview = recover_orphaned_history(database, archive_root)
    assert preview[0]["action"] == "reuse_completed_run"
    assert preview[0]["status"] == "ready"
    assert preview[0]["completed_run_id"] == run.id

    applied = recover_orphaned_history(database, archive_root, apply=True)
    assert applied[0]["status"] == "restored"
    assert applied[0]["analysis_run_id"] == run.id
    assert recover_orphaned_history(database, archive_root, apply=True) == []

    restored_job = store.get_job(applied[0]["job_id"])
    assert restored_job.state is JobState.COMPLETED
    assert restored_job.progress == 100
    assert restored_job.metadata["recovery_source"] == "orphan_recovery"
    assert restored_job.metadata["archive_path"] == str(archive)
    assert restored_job.metadata["summary_path"] == str(archive / "index.md")
    assert restored_job.metadata["transcript_path"] == str(archive / "transcript.json")
    assert restored_job.started_at is None
    assert restored_job.completed_at.isoformat() == json.loads(
        (archive / "record.json").read_text(encoding="utf-8")
    )["analyzed_at"]
    assert restored_job.metadata["completion_time_source"] == "archive_analyzed_at"
    assert store.list_jobs() == []
    assert store.count_archived_contents() == 1
    assert [entry.content.id for entry in store.list_history(archived_only=True)] == [content.id]
    assert store.get_history_entry(content.id).job.id == restored_job.id
    store.engine.dispose()


def test_completed_run_without_archive_restores_database_history_only(tmp_path):
    store, database, archive_root = make_store(tmp_path)
    content = create_content(store, "no-archive-orphan")
    run, job = create_run(store, content.id)
    finish_run(store, run)
    remove_job(store, job.id)

    preview = recover_orphaned_history(database, archive_root)
    assert preview[0]["status"] == "ready_db_only"
    assert preview[0]["reason"] == "archive_missing"
    assert preview[0]["file_capability_missing"] == ["archive", "summary", "transcript"]

    result = recover_orphaned_history(database, archive_root, apply=True)[0]
    assert result["status"] == "restored_db_only"
    restored = store.get_job(result["job_id"])
    assert "archive_path" not in restored.metadata
    assert restored.metadata["recovery_source"] == "orphan_recovery"
    assert restored.started_at is None
    assert restored.metadata["completion_time_source"] == "analysis_run_updated_at"
    assert store.count_archived_contents() == 1
    assert [entry.content.id for entry in store.list_history(archived_only=True)] == [content.id]
    store.engine.dispose()


def test_multiple_valid_archives_are_reported_as_ambiguous_and_not_applied(tmp_path):
    store, database, archive_root = make_store(tmp_path)
    content = create_content(store, "ambiguous-orphan")
    run, job = create_run(store, content.id)
    finish_run(store, run)
    remove_job(store, job.id)
    write_archive(archive_root, content, folder="a")
    write_archive(archive_root, content, folder="b")

    preview = recover_orphaned_history(database, archive_root)
    assert preview[0]["status"] == "ambiguous_archive"
    assert len(preview[0]["archive_candidates"]) == 2
    applied = recover_orphaned_history(database, archive_root, apply=True)
    assert applied[0]["status"] == "ambiguous_archive"
    assert store.list_content_jobs(content.id) == []
    store.engine.dispose()


def test_summary_only_candidates_get_recovery_runs_or_specific_evidence_reasons(tmp_path):
    store, database, archive_root = make_store(tmp_path)

    summary_only = create_content(store, "summary-only")
    store.upsert_summary(summary_only.id, "Durable summary")
    write_archive(
        archive_root,
        summary_only,
        folder="a",
        analyzed_at=datetime(2020, 1, 2, tzinfo=UTC),
    )

    failed_content = create_content(store, "failed-run-preserved")
    store.upsert_summary(failed_content.id, "Durable summary")
    failed_run, failed_job = create_run(store, failed_content.id)
    finish_run(store, failed_run, "failed")
    failed_job.state = JobState.FAILED
    failed_job.completed_at = datetime.now(UTC)
    store.save_job(failed_job)
    write_archive(archive_root, failed_content, folder="b")

    running_content = create_content(store, "running-run-preserved")
    store.upsert_summary(running_content.id, "Durable summary")
    running_run, running_job = create_run(store, running_content.id)
    finish_run(store, running_run, "running")
    running_job.attempt = 1
    running_job.state = JobState.TRANSCRIBING
    running_job.started_at = datetime.now(UTC)
    running_job.worker_id = "isolated-worker"
    running_job.lease_until = datetime.now(UTC) + timedelta(minutes=1)
    store.save_job(running_job)
    write_archive(archive_root, running_content, folder="c")

    no_archive = create_content(store, "summary-without-evidence")
    store.upsert_summary(no_archive.id, "Durable summary")
    invalid_archive = create_content(store, "summary-with-invalid-record")
    store.upsert_summary(invalid_archive.id, "Durable summary")
    invalid_dir = archive_root / "d"
    invalid_dir.mkdir()
    (invalid_dir / "record.json").write_text(
        json.dumps({"content_id": invalid_archive.id}), encoding="utf-8"
    )

    preview = recover_orphaned_history(database, archive_root)
    by_content = {item["content_id"]: item for item in preview}
    assert by_content[summary_only.id]["action"] == "create_recovery_run"
    assert by_content[failed_content.id]["action"] == "create_recovery_run"
    assert by_content[running_content.id]["action"] is None
    assert by_content[running_content.id]["status"] == "active_analysis_run_present"
    assert by_content[running_content.id]["reason"] == "nonterminal_analysis_run_present"
    assert by_content[no_archive.id]["reason"] == "archive_required_for_recovery_run"
    assert by_content[invalid_archive.id]["reason"] == "invalid_archive_record"

    applied = recover_orphaned_history(database, archive_root, apply=True)
    applied_by_content = {item["content_id"]: item for item in applied}
    for content in (summary_only, failed_content):
        result = applied_by_content[content.id]
        assert result["status"] == "restored"
        assert result["created_recovery_run"] is True
        recovered_run = store.get_analysis_run(result["analysis_run_id"])
        assert recovered_run.status == "completed"
        assert recovered_run.settings_snapshot["recovery_source"] == "orphan_recovery"
        assert recovered_run.created_at.year != 2020
        recovered_job = store.get_job(result["job_id"])
        assert recovered_job.metadata["recovery_source"] == "orphan_recovery"
        assert recovered_job.metadata["archive_path"]
        assert recovered_job.started_at is None
        assert recovered_job.completed_at.isoformat() == json.loads(
            (archive_root / ("a" if content.id == summary_only.id else "b") / "record.json")
            .read_text(encoding="utf-8")
        )["analyzed_at"]
        assert recovered_job.metadata["completion_time_source"] == "archive_analyzed_at"

    assert store.get_analysis_run(failed_run.id).status == "failed"
    assert store.get_job(failed_job.id).state is JobState.FAILED
    assert store.get_analysis_run(running_run.id).status == "running"
    assert store.get_job(running_job.id).state is JobState.TRANSCRIBING
    running_run.status = "completed"
    running_run.updated_at = datetime.now(UTC)
    store.save_analysis_run(running_run)
    running_job.state = JobState.COMPLETED
    running_job.completed_at = datetime.now(UTC)
    store.save_job(running_job)
    assert store.get_history_entry(running_content.id).job.id == running_job.id
    assert no_archive.id not in {
        item["content_id"] for item in store.list_content_jobs(no_archive.id)
    }
    assert invalid_archive.id not in {
        item["content_id"] for item in store.list_content_jobs(invalid_archive.id)
    }
    assert store.count_archived_contents() == 3
    assert {entry.content.id for entry in store.list_history(archived_only=True)} == {
        summary_only.id,
        failed_content.id,
        running_content.id,
    }
    store.engine.dispose()


def test_preview_of_pre_migration_db_is_read_only_and_apply_requires_0017(tmp_path, capsys):
    store, database, archive_root = make_store(tmp_path)
    content = create_content(store, "pre-migration-orphan")
    run, job = create_run(store, content.id)
    finish_run(store, run)
    remove_job(store, job.id)
    store.engine.dispose()

    with sqlite3.connect(database) as connection:
        connection.execute("ALTER TABLE jobs DROP COLUMN hidden_at")

    preview = recover_orphaned_history(database, archive_root)
    assert preview[0]["status"] == "ready_db_only"
    with pytest.raises(RecoverySchemaError, match="0017_hidden_jobs"):
        recover_orphaned_history(database, archive_root, apply=True)
    with pytest.raises(SystemExit) as error:
        recovery_cli(
            ["--database", str(database), "--archive-root", str(archive_root), "--apply"]
        )
    assert error.value.code == 2
    assert "0017_hidden_jobs" in capsys.readouterr().err
    with sqlite3.connect(database) as connection:
        assert "hidden_at" not in {
            row[1] for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
        }
