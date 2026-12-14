from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from time import monotonic

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.api import main as api_main
from app.api.main import create_app
from app.db.models import AnalysisRunRow, ContentRow, JobRow
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows import governance


def _create_task(store: SQLiteStore, title: str, *, state: str = "queued"):
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title=title,
        platform=SourcePlatform.WEB,
        canonical_url=f"https://example.test/{title}",
    )
    run, job = store.create_analysis_run(content.id, AnalysisSettings(model="test"))
    with store.session_factory.begin() as session:
        job_row = session.get(JobRow, job.id)
        run_row = session.get(AnalysisRunRow, run.id)
        assert job_row is not None and run_row is not None
        job_row.state = state
        run_row.status = state
        if state == JobState.COMPLETED.value:
            job_row.completed_at = datetime.now(UTC)
    return content, run, job


def test_r8_history_filters_before_latest_run_deduplication(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'history.db').as_posix()}")
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="先成功后重试失败",
        platform=SourcePlatform.WEB,
        canonical_url="https://example.test/history-filter-order",
    )
    completed_run, completed_job = store.create_analysis_run(
        content.id, AnalysisSettings(model="test"),
    )
    failed_run, failed_job = store.create_analysis_run(
        content.id, AnalysisSettings(model="test"),
    )
    older = datetime.now(UTC) - timedelta(hours=1)
    newer = datetime.now(UTC)
    with store.session_factory.begin() as session:
        session.get(AnalysisRunRow, completed_run.id).created_at = older
        session.get(JobRow, completed_job.id).created_at = older
        session.get(JobRow, completed_job.id).state = JobState.COMPLETED.value
        session.get(JobRow, completed_job.id).completed_at = older
        session.get(AnalysisRunRow, failed_run.id).created_at = newer
        session.get(AnalysisRunRow, failed_run.id).status = JobState.FAILED.value
        session.get(JobRow, failed_job.id).created_at = newer
        session.get(JobRow, failed_job.id).state = JobState.FAILED.value

    archived = store.list_history(archived_only=True, include_deleted=False)
    latest = store.list_history(include_deleted=False)
    assert [entry.content.id for entry in archived] == [content.id]
    assert archived[0].run.id == completed_run.id
    assert latest[0].run.id == failed_run.id


def test_r8_jobs_limit_is_applied_in_sql_and_queue_reads_jobs_once(
    tmp_path: Path, monkeypatch,
) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'queue.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    for index in range(3):
        _create_task(store, f"队列任务{index}")
    sql_statements: list[str] = []

    def capture_sql(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM jobs" in statement:
            sql_statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", capture_sql)
    try:
        with TestClient(app) as client:
            jobs = client.get("/api/v1/jobs?limit=1")
            assert jobs.status_code == 200
            assert len(jobs.json()) == 1
            assert any("LIMIT" in statement.upper() for statement in sql_statements)

            calls: list[dict[str, object]] = []
            original_list_jobs = store.list_jobs

            def count_list_jobs(**kwargs):
                calls.append(kwargs)
                return original_list_jobs(**kwargs)

            monkeypatch.setattr(store, "list_jobs", count_list_jobs)
            queue = client.get("/api/v1/queue")
            assert queue.status_code == 200
            assert len(calls) == 1
    finally:
        event.remove(store.engine, "before_cursor_execute", capture_sql)


def test_r8_ask_index_status_reuses_one_history_snapshot(tmp_path: Path, monkeypatch) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'ask-status.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    snapshots: list[set[str]] = []

    class SnapshotIndex:
        profile_id = "test-profile"
        vector_configured = True
        rerank_backend = None
        vector_profile_id = "test-vector-profile"

        def coverage_snapshot(self, *, content_ids):
            snapshots.append(set(content_ids))
            return {"total_completed": len(content_ids), "pending": 0, "failed": 0}

        def vector_state_coverage_snapshot(self, *, content_ids):
            snapshots.append(set(content_ids))
            return {"total_completed": len(content_ids), "pending": 0, "failed": 0}

    app.state.ask_index = SnapshotIndex()
    app.state.ask_index_backfill_status = {"profile_id": "test-profile", "status": "idle"}
    history_reads = 0
    original_list_history = store.list_history

    def count_history(*args, **kwargs):
        nonlocal history_reads
        history_reads += 1
        return original_list_history(*args, **kwargs)

    monkeypatch.setattr(store, "list_history", count_history)
    response = TestClient(app).get("/api/v1/ask/index/status")
    assert response.status_code == 200
    assert history_reads == 1
    assert snapshots == [set(), set()]


def test_r6_duplicate_check_queries_only_target_content_ids(
    tmp_path: Path, monkeypatch,
) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'duplicate-check.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    content, _completed_run, _completed_job = _create_task(
        store, "已归档", state=JobState.COMPLETED.value,
    )
    failed_run, failed_job = store.create_analysis_run(
        content.id, AnalysisSettings(model="test"),
    )
    with store.session_factory.begin() as session:
        row = session.get(JobRow, failed_job.id)
        assert row is not None
        row.state = JobState.FAILED.value
        row.metadata_json = {**row.metadata_json, "source_url": content.source.canonical_url}
        run_row = session.get(AnalysisRunRow, failed_run.id)
        assert run_row is not None
        run_row.status = JobState.FAILED.value

    checked_ids: list[set[str]] = []
    original_archived_ids = store.archived_content_ids

    def capture_archived_ids(content_ids):
        checked_ids.append(set(content_ids))
        return original_archived_ids(content_ids)

    monkeypatch.setattr(store, "archived_content_ids", capture_archived_ids)
    monkeypatch.setattr(
        store, "list_history",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("full history scan")),
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/jobs/duplicate-check", json={"job_ids": [failed_job.id]},
        )
    assert response.status_code == 200
    assert response.json()["items"][0]["is_duplicate"] is True
    assert checked_ids == [{content.id}]


def test_batch_organize_reads_existing_tag_links_in_one_batch(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'batch-organize.db').as_posix()}")
    tag_a = store.create_tag("现有标签")
    tag_b = store.create_tag("新增标签")
    content_ids = []
    for index in range(4):
        content = store.create_content(
            kind=ContentKind.ARTICLE,
            title=f"批量整理{index}",
            platform=SourcePlatform.WEB,
            canonical_url=f"https://example.test/batch-organize/{index}",
            tag_ids=[tag_a.id],
        )
        content_ids.append(content.id)
    read_statements: list[str] = []

    def capture_reads(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and (
            "content_tags" in statement
        ):
            read_statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", capture_reads)
    try:
        result = store.batch_organize(
            content_ids,
            operation="add_tags",
            tag_ids=[tag_b.id],
        )
    finally:
        event.remove(store.engine, "before_cursor_execute", capture_reads)
    assert set(result["succeeded"]) == set(content_ids)
    assert len(read_statements) == 1
    assert all(set(store.tag_ids(content_id)) == {tag_a.id, tag_b.id} for content_id in content_ids)

    store.soft_delete_content(content_ids[0])
    result = store.batch_organize(
        [content_ids[0], content_ids[1], "missing"],
        operation="replace_tags",
        tag_ids=[tag_a.id],
    )
    assert result == {
        "operation": "replace_tags",
        "succeeded": [content_ids[1]],
        "skipped": [content_ids[0]],
        "failed": [{"id": "missing", "reason": "content_not_found"}],
    }
    assert set(store.tag_ids(content_ids[0])) == {tag_a.id, tag_b.id}
    assert store.tag_ids(content_ids[1]) == [tag_a.id]


def test_r6_triage_receipt_is_readable_while_archive_sync_is_slow(
    tmp_path: Path, monkeypatch,
) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'triage-lock.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    store: SQLiteStore = app.state.store
    tag = store.create_tag("分拣目标")
    content, _run, _job = _create_task(store, "待分拣")
    payload = {
        "apply_token": "receipt-before-archive",
        "target_kind": "tag",
        "groups": [{"client_id": "g1", "existing_id": tag.id, "name": tag.name, "kind": "tag"}],
        "assignments": [{"group_client_id": "g1", "content_id": content.id}],
    }
    entered_sync = Event()
    release_sync = Event()
    original_sync = api_main._sync_content_organization_metadata

    def slow_sync(database, content_id, tag_names=None):
        entered_sync.set()
        if not release_sync.wait(5):
            raise TimeoutError("triage archive sync test timed out")
        return original_sync(database, content_id, tag_names)

    monkeypatch.setattr(api_main, "_sync_content_organization_metadata", slow_sync)
    client = TestClient(app)
    with ThreadPoolExecutor(max_workers=2) as executor:
        apply_future = executor.submit(
            client.post, "/api/v1/triage/apply", json=payload,
        )
        assert entered_sync.wait(3)
        try:
            receipt_future = executor.submit(
                client.get, "/api/v1/triage/apply/receipt-before-archive",
            )
            receipt = receipt_future.result(timeout=2)
            assert receipt.status_code == 200
            assert receipt.json()["status"] == "completed"
        finally:
            release_sync.set()
        assert apply_future.result(timeout=5).status_code == 200


def test_r6_link_query_ttl_sweep_is_throttled_and_runs_after_interval(
    tmp_path: Path,
) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'link-cleanup.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    now = datetime.now(UTC)
    app.state.link_queries.update({
        "old": {
            "query_id": "old", "created_at": now - timedelta(hours=2),
            "status": "completed", "items": {},
        },
        "fresh": {
            "query_id": "fresh", "created_at": now,
            "status": "completed", "items": {},
        },
    })
    app.state.link_query_last_cleanup_at = monotonic()
    with TestClient(app) as client:
        assert client.get("/api/v1/imports/query/fresh").status_code == 200
        assert "old" in app.state.link_queries
        app.state.link_query_last_cleanup_at = monotonic() - 6
        assert client.get("/api/v1/imports/query/fresh").status_code == 200
    assert "old" not in app.state.link_queries


def test_r6_cleanup_scans_files_with_one_stat_and_builds_one_report(
    tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "archive"
    source_dir = root / "source"
    source_dir.mkdir(parents=True)
    old_file = source_dir / "old.mp4"
    old_file.write_bytes(b"source")
    root = root.resolve()
    old_file = old_file.resolve()

    original_lstat = Path.lstat
    file_lstat_calls = 0

    def count_lstat(path: Path):
        nonlocal file_lstat_calls
        if path == old_file:
            file_lstat_calls += 1
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", count_lstat)
    scan_time = datetime.now(UTC) + timedelta(days=1)
    report = governance.retention_report(
        root, source_days=0, cache_days=0, now=scan_time,
    )
    assert report["candidate_count"] == 1
    assert file_lstat_calls == 1

    original_report = governance.retention_report
    report_calls = 0

    def count_report(*args, **kwargs):
        nonlocal report_calls
        report_calls += 1
        return original_report(*args, **kwargs)

    monkeypatch.setattr(governance, "retention_report", count_report)
    cleanup = governance.cleanup_retention(
        root, source_days=0, cache_days=0, execute=True, now=scan_time,
    )
    assert report_calls == 1
    assert cleanup["moved"] == ["source/old.mp4"]
