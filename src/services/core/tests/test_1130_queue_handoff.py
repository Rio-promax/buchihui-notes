from __future__ import annotations

from threading import Event, Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.api.main import _hold_interrupted_jobs, create_app
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows.queue import LocalJobQueue


class _MemoryStore:
    def __init__(self, job_ids: list[str]) -> None:
        self.jobs = {
            job_id: SimpleNamespace(id=job_id, state=JobState.QUEUED, queue_position=None)
            for job_id in job_ids
        }

    def get_job(self, job_id: str):
        try:
            return self.jobs[job_id]
        except KeyError:
            raise LookupError(job_id) from None

    def save_job(self, job) -> None:
        self.jobs[job.id] = job


def _create_job(store, title: str, *, state: JobState = JobState.QUEUED, switch_requeue: bool = False):
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title=title,
        platform=SourcePlatform.LOCAL,
        content_hash=f"queue-handoff-{title}",
    )
    run, job = store.create_analysis_run(content.id, AnalysisSettings("test-model"))
    job.state = state
    if switch_requeue:
        job.metadata["switch_requeue"] = True
    store.save_job(job)
    return run, job


def _app(tmp_path):
    return create_app(
        database_url=f"sqlite:///{(tmp_path / 'queue-handoff.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )


def test_ordinary_queued_jobs_start_in_order_after_runner_failure(tmp_path) -> None:
    app = _app(tmp_path)
    store = app.state.store
    _, first = _create_job(store, "first")
    _, second = _create_job(store, "second")
    _, third = _create_job(store, "third")
    queue = app.state.job_queue
    revived: list[str] = []
    revive_provider = queue.revive_provider
    queue.revive_provider = lambda job_id: (revived.append(job_id), revive_provider(job_id))[1]
    started: list[str] = []

    def runner(job_id: str, _transcript) -> None:
        started.append(job_id)
        if job_id == first.id:
            queue.submit(second.id, None, runner)
            queue.submit(third.id, None, runner)
            raise RuntimeError("first job failed")

    queue.submit(first.id, None, runner)

    assert started == [first.id, second.id, third.id]
    assert revived == [], "普通 queued 任务不应调用抢占恢复检查"
    assert queue.snapshot()["active"] == 0
    assert queue.snapshot()["queued"] == 0


def test_preempted_job_is_reloaded_after_revive_before_queue_position_save(tmp_path) -> None:
    app = _app(tmp_path)
    store = app.state.store
    _, active = _create_job(store, "active")
    paused_run, paused = _create_job(
        store,
        "preempted",
        state=JobState.PAUSED,
        switch_requeue=True,
    )
    queue = app.state.job_queue
    started: list[str] = []

    def runner(job_id: str, _transcript) -> None:
        started.append(job_id)
        if job_id == active.id:
            queue.requeue(paused.id)

    queue.submit(active.id, None, runner)

    revived = store.get_job(paused.id)
    assert started == [active.id, paused.id]
    assert revived.state is JobState.QUEUED
    assert revived.queue_position is None
    assert "switch_requeue" not in revived.metadata
    assert store.get_analysis_run(paused_run.id).status == "queued"


def test_manual_paused_other_states_and_deleted_jobs_are_not_started() -> None:
    job_ids = ["active", "manually-paused", "running", "cancelled", "completed", "failed", "deleted"]
    store = _MemoryStore(job_ids)
    revived: list[str] = []
    queue = LocalJobQueue(store, revive_provider=lambda job_id: revived.append(job_id) or False)
    started: list[str] = []

    def runner(job_id: str, _transcript) -> None:
        started.append(job_id)
        if job_id == "active":
            for candidate_id in job_ids[1:]:
                queue.submit(candidate_id, None, runner)
            for candidate_id, state in {
                "manually-paused": JobState.PAUSED,
                "running": JobState.TRANSCRIBING,
                "cancelled": JobState.CANCELLED,
                "completed": JobState.COMPLETED,
                "failed": JobState.FAILED,
            }.items():
                store.jobs[candidate_id].state = state
            del store.jobs["deleted"]

    queue.submit("active", None, runner)

    assert started == ["active"]
    assert revived == ["manually-paused"]
    assert queue.snapshot()["active"] == 0
    assert queue.snapshot()["queued"] == 0


def test_orphaned_queued_job_can_resume_through_existing_endpoint(tmp_path, monkeypatch) -> None:
    app = _app(tmp_path)
    submitted: list[str] = []
    monkeypatch.setattr(
        app.state.job_queue,
        "submit",
        lambda job_id, _transcript, _runner: submitted.append(job_id),
    )

    with TestClient(app) as client:
        _, job = _create_job(app.state.store, "orphaned-queued")

        response = client.post(f"/api/v1/jobs/{job.id}/resume")

    assert response.status_code == 200
    assert submitted == [job.id]


def test_startup_held_queued_job_can_resume_through_existing_endpoint(tmp_path, monkeypatch) -> None:
    app = _app(tmp_path)
    submitted: list[str] = []
    monkeypatch.setattr(
        app.state.job_queue,
        "submit",
        lambda job_id, _transcript, _runner: submitted.append(job_id),
    )

    with TestClient(app) as client:
        _, job = _create_job(app.state.store, "held-queued")
        assert _hold_interrupted_jobs(app.state.store) == 1
        assert app.state.store.get_job(job.id).state is JobState.PAUSED

        response = client.post(f"/api/v1/jobs/{job.id}/resume")

    assert response.status_code == 200
    assert submitted == [job.id]


def test_queue_move_uses_the_full_order_for_in_memory_and_persisted_waiting_jobs(tmp_path) -> None:
    app = _app(tmp_path)
    store = app.state.store
    _, first = _create_job(store, "memory-first")
    _, persisted = _create_job(store, "persisted-middle")
    _, third = _create_job(store, "memory-third")
    app.state.job_queue.requeue(first.id, index=0)
    app.state.job_queue.requeue(third.id, index=1)

    with TestClient(app) as client:
        initial = client.get("/api/v1/queue").json()
        assert initial["job_ids"] == [first.id, third.id, persisted.id]

        response = client.post(
            "/api/v1/queue/move",
            json={"job_id": first.id, "target_index": 2},
        )

    assert response.status_code == 200
    assert response.json()["job_ids"] == [third.id, persisted.id, first.id]
    assert app.state.job_queue.snapshot()["job_ids"] == [third.id, persisted.id, first.id]


def test_queue_move_does_not_requeue_active_job_still_stored_as_queued(tmp_path, monkeypatch) -> None:
    app = _app(tmp_path)
    store = app.state.store
    _, active = _create_job(store, "active-still-queued")
    _, waiting = _create_job(store, "waiting")
    queue = app.state.job_queue
    started: list[str] = []
    active_started = Event()
    finish_active = Event()

    def runner(job_id: str, _transcript) -> None:
        started.append(job_id)
        if job_id == active.id and len(started) == 1:
            active_started.set()
            assert finish_active.wait(timeout=5)

    worker = Thread(target=lambda: queue.submit(active.id, None, runner))
    worker.start()
    assert active_started.wait(timeout=5)

    try:
        with TestClient(app) as client:
            original_snapshot = queue.snapshot
            stale_snapshot_returned = False

            def snapshot_with_stale_active_id():
                nonlocal stale_snapshot_returned
                snapshot = original_snapshot()
                if not stale_snapshot_returned:
                    stale_snapshot_returned = True
                    snapshot["active_job_id"] = None
                    snapshot["active"] = 0
                return snapshot

            monkeypatch.setattr(queue, "snapshot", snapshot_with_stale_active_id)
            response = client.post(
                "/api/v1/queue/move",
                json={"job_id": waiting.id, "target_index": 0},
            )
            active_response = client.post(
                "/api/v1/queue/move",
                json={"job_id": active.id, "target_index": 0},
            )

        assert response.status_code == 200
        assert response.json()["active_job_id"] == active.id
        assert response.json()["job_ids"] == [waiting.id]
        assert active_response.status_code == 409
    finally:
        finish_active.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert started == [active.id, waiting.id]
