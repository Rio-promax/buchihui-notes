"""R3 / M7：回收站彻底删除的后端契约。"""
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.db.models import JobFeedbackRow, JobRow
from app.domain.models import AnalysisSettings


def _create_content(client: TestClient, title: str) -> str:
    response = client.post(
        "/api/v1/contents",
        json={"kind": "video", "title": title, "platform": "local"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _create_job(client: TestClient, content_id: str) -> str:
    _run, job = client.app.state.store.create_analysis_run(
        content_id,
        AnalysisSettings(model="test-model"),
    )
    return job.id


def _set_archive_path(app, job_id: str, directory: Path) -> None:
    with app.state.store.session_factory.begin() as session:
        job = session.get(JobRow, job_id)
        metadata = dict(job.metadata_json or {})
        metadata["archive_path"] = str(directory)
        job.metadata_json = metadata


def test_purge_removes_only_its_own_archive_directory(tmp_path: Path) -> None:
    app = create_app("sqlite:///:memory:")
    app.state.archive_root = tmp_path
    client = TestClient(app)
    first = _create_content(client, "第一条")
    second = _create_content(client, "第二条")
    batch = tmp_path / "2026" / "local" / "batch_x"
    own = batch / f"01_first--{first}"
    sibling = batch / f"02_second--{second}"
    own.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (own / "index.md").write_text("first", encoding="utf-8")
    (sibling / "index.md").write_text("second", encoding="utf-8")
    job_id = _create_job(client, first)
    _set_archive_path(app, job_id, own)
    assert client.delete(f"/api/v1/contents/{first}").status_code == 200

    response = client.delete(f"/api/v1/contents/{first}/purge")

    assert response.status_code == 200
    assert not own.exists()
    assert sibling.exists() and (sibling / "index.md").read_text(encoding="utf-8") == "second"
    assert batch.exists()
    assert client.get(f"/api/v1/contents/{first}").status_code == 404
    assert client.get(f"/api/v1/contents/{second}").status_code == 200
    trash_ids = [
        item.get("content", {}).get("id")
        for item in client.get("/api/v1/trash").json()
    ]
    assert first not in trash_ids


def test_purge_rejects_content_not_in_trash() -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "未删除")

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 409
    assert client.get(f"/api/v1/contents/{content_id}").status_code == 200


def test_purge_deletes_job_feedback_before_jobs(monkeypatch) -> None:
    from app.db import store as store_module

    app = create_app("sqlite:///:memory:")
    client = TestClient(app, raise_server_exceptions=False)
    content_id = _create_content(client, "含任务反馈")
    other_content_id = _create_content(client, "旁观内容")
    _run, job = app.state.store.create_analysis_run(
        content_id, AnalysisSettings(model="test-model")
    )
    job_id = job.id
    feedback = app.state.store.create_job_feedback(
        job_id,
        content_id=content_id,
        category="incorrect",
        note="isolated purge regression",
    )
    mislinked_feedback = app.state.store.create_job_feedback(
        job_id,
        content_id=other_content_id,
        category="incorrect",
        note="job_id must also select feedback",
    )

    def unexpected_vector_load(_connection):
        raise AssertionError("purge must not load sqlite-vec when no vector table exists")

    monkeypatch.setattr(store_module, "load_sqlite_vec", unexpected_vector_load)
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 200
    with app.state.store.session_factory() as session:
        assert session.get(JobFeedbackRow, feedback.id) is None
        assert session.get(JobFeedbackRow, mislinked_feedback.id) is None
        assert session.get(JobRow, job_id) is None


def test_vector_cleanup_failure_rolls_back_database_and_restores_archive(
    tmp_path: Path, monkeypatch
) -> None:
    import struct

    from app.db import store as store_module
    from app.db.sqlite_vec import load_sqlite_vec
    from app.db.models import ContentRow

    app = create_app("sqlite:///:memory:")
    archive_root = tmp_path / "archives"
    archive_root.mkdir()
    app.state.archive_root = archive_root
    client = TestClient(app, raise_server_exceptions=False)
    content_id = _create_content(client, "向量清理失败")
    _run, job = app.state.store.create_analysis_run(
        content_id, AnalysisSettings(model="test-model")
    )
    own_archive = archive_root / "target-archive"
    own_archive.mkdir()
    (own_archive / "index.md").write_text("preserve on rollback", encoding="utf-8")
    _set_archive_path(app, job.id, own_archive)
    feedback = app.state.store.create_job_feedback(
        job.id,
        content_id=content_id,
        category="incorrect",
    )
    with app.state.store.engine.begin() as connection:
        dbapi_connection = connection.connection.driver_connection
        load_sqlite_vec(dbapi_connection)
        dbapi_connection.execute(
            "CREATE VIRTUAL TABLE ask_index_vectors_d3 USING vec0("
            "point_id INTEGER PRIMARY KEY, embedding FLOAT[3], profile_id TEXT, "
            "content_id TEXT, active BOOLEAN, source_kind TEXT, +stable_id TEXT)"
        )
        dbapi_connection.execute(
            "INSERT INTO ask_index_vectors_d3 "
            "(point_id, embedding, profile_id, content_id, active, source_kind, stable_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                struct.pack("3f", 1.0, 0.0, 0.0),
                "old-profile",
                content_id,
                1,
                "summary",
                "span-1",
            ),
        )
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200

    def fail_vector_load(_connection):
        raise RuntimeError("injected sqlite-vec load failure")

    monkeypatch.setattr(store_module, "load_sqlite_vec", fail_vector_load)
    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 500
    assert own_archive.exists()
    with app.state.store.session_factory() as session:
        content = session.get(ContentRow, content_id)
        assert content is not None and content.deleted_at is not None
        assert session.get(JobRow, job.id) is not None
        assert session.get(JobFeedbackRow, feedback.id) is not None
    with app.state.store.engine.connect() as connection:
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM ask_index_vectors_d3 WHERE content_id = ?",
            (content_id,),
        ).scalar_one() == 1


def test_purge_rejects_archive_path_outside_root(tmp_path: Path) -> None:
    app = create_app("sqlite:///:memory:")
    app.state.archive_root = tmp_path / "root"
    (tmp_path / "root").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    client = TestClient(app)
    content_id = _create_content(client, "越界")
    job_id = _create_job(client, content_id)
    _set_archive_path(app, job_id, outside)
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 409
    assert outside.exists()
    assert client.get(f"/api/v1/contents/{content_id}").status_code == 200


def test_purge_keeps_record_when_archive_delete_fails(tmp_path: Path, monkeypatch) -> None:
    from app.archive import purge as purge_module

    app = create_app("sqlite:///:memory:")
    app.state.archive_root = tmp_path
    client = TestClient(app)
    content_id = _create_content(client, "删不掉")
    own = tmp_path / "2026" / "local" / f"01_locked--{content_id}"
    own.mkdir(parents=True)
    (own / "index.md").write_text("locked", encoding="utf-8")
    job_id = _create_job(client, content_id)
    _set_archive_path(app, job_id, own)
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200

    def fail(_source, _target):
        raise OSError("archive directory is locked")

    # 11-25 R7：彻底删除先把目录移入暂存区；文件被占用时移动失败，什么都不删。
    monkeypatch.setattr(purge_module, "_move", fail)

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 409
    assert own.exists()
    assert client.get(f"/api/v1/contents/{content_id}").status_code == 200
    assert content_id in [
        item.get("content", {}).get("id")
        for item in client.get("/api/v1/trash").json()
    ]
