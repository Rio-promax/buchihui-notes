from datetime import UTC, datetime
import json
from pathlib import Path

from alembic import command
from alembic.config import Config
from app.api.main import create_app
from app.db.models import JobRow
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect


def make_client(tmp_path: Path) -> TestClient:
    database_path = tmp_path / "isolated.db"
    return TestClient(
        create_app(f"sqlite:///{database_path.as_posix()}", tmp_path / "knowledge-root")
    )


def create_job(client: TestClient, title: str, *, metadata: dict | None = None):
    store = client.app.state.store
    content_row = store.create_content(
        kind=ContentKind.VIDEO,
        title=title,
        platform=SourcePlatform.BILIBILI,
        canonical_url=f"https://www.bilibili.com/video/{title}",
        author="isolated-test",
        language="zh-CN",
    )
    content = {"id": content_row.id, "title": content_row.title}
    _run, job = store.create_analysis_run(content_row.id, AnalysisSettings(model="test-model"))
    job.metadata.update(metadata or {})
    store.save_job(job)
    return content, job


def complete_job(client: TestClient, job_id: str):
    store = client.app.state.store
    job = store.get_job(job_id)
    for state in (
        JobState.ACQUIRING,
        JobState.EXTRACTING,
        JobState.TRANSCRIBING,
        JobState.CHUNKING,
        JobState.SUMMARIZING,
        JobState.ARCHIVING,
        JobState.INDEXING,
        JobState.COMPLETED,
    ):
        job.transition(state)
    store.save_job(job)
    return job


def attach_archive(client: TestClient, content: dict, job) -> Path:
    archive_dir = client.app.state.archive_root
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / "record.json").write_text(
        json.dumps({"content_id": content["id"], "title": content["title"]}),
        encoding="utf-8",
    )
    (archive_dir / "index.md").write_text("# 保留的归档摘要\n", encoding="utf-8")
    job.metadata["archive_path"] = str(archive_dir)
    client.app.state.store.save_job(job)
    return archive_dir


def test_completed_job_delete_hides_task_but_keeps_history_summary_and_export(tmp_path: Path):
    with make_client(tmp_path) as client:
        content, job = create_job(client, "completed-hidden")
        job = complete_job(client, job.id)
        archive_dir = attach_archive(client, content, job)
        client.app.state.store.upsert_summary(content["id"], "数据库摘要仍保留")

        assert client.delete(f"/api/v1/jobs/{job.id}").status_code == 204
        with client.app.state.store.session_factory() as session:
            hidden_at = session.get(JobRow, job.id).hidden_at
        assert hidden_at is not None
        assert client.delete(f"/api/v1/jobs/{job.id}").status_code == 204
        with client.app.state.store.session_factory() as session:
            assert session.get(JobRow, job.id).hidden_at == hidden_at

        assert job.id not in {item.id for item in client.app.state.store.list_jobs()}
        assert job.id not in {
            item.id
            for item in client.app.state.store.list_jobs(states={JobState.COMPLETED})
        }
        assert content["id"] not in {
            item["content_id"] for item in client.get("/api/v1/jobs").json()
        }
        assert content["id"] not in {
            item["content_id"]
            for item in client.get("/api/v1/jobs", params={"state": "completed"}).json()
        }
        assert client.app.state.store.get_summary(content["id"]) == "数据库摘要仍保留"
        entry = client.app.state.store.get_history_entry(content["id"])
        assert entry.job.id == job.id
        assert entry.job.metadata["archive_path"] == str(archive_dir)
        history = client.get("/api/v1/history", params={"archived_only": "true"})
        assert [item["content"]["id"] for item in history.json()] == [content["id"]]
        assert client.get("/api/v1/history/count").json()["total"] == 1
        exported = client.get(f"/api/v1/contents/{content['id']}/export")
        assert exported.status_code == 200
        assert "保留的归档摘要" in exported.text
        assert (archive_dir / "record.json").is_file()


def test_hidden_completed_job_archive_moves_with_archive_root(tmp_path: Path):
    with make_client(tmp_path) as client:
        content, job = create_job(client, "hidden-archive-migration")
        job = complete_job(client, job.id)
        old_root = client.app.state.archive_root
        archive_dir = old_root / "2026" / "local" / f"{content['id']}"
        archive_dir.mkdir(parents=True)
        (archive_dir / "record.json").write_text(
            json.dumps({"content_id": content["id"], "title": content["title"]}),
            encoding="utf-8",
        )
        (archive_dir / "index.md").write_text("# 可打开的隐藏归档\n", encoding="utf-8")
        job.metadata["archive_path"] = str(archive_dir)
        client.app.state.store.save_job(job)
        client.app.state.store.upsert_summary(content["id"], "数据库摘要仍保留")

        assert client.delete(f"/api/v1/jobs/{job.id}").status_code == 204
        assert job.id not in {item.id for item in client.app.state.store.list_jobs()}

        new_root = (tmp_path / "new-root").resolve()
        moved_archive = new_root / archive_dir.relative_to(old_root)
        response = client.put("/api/v1/settings", json={"archive_root": str(new_root)})

        assert response.status_code == 200, response.text
        assert not archive_dir.exists()
        assert (moved_archive / "index.md").is_file()
        assert (moved_archive / "record.json").is_file()
        entry = client.app.state.store.get_history_entry(content["id"])
        assert Path(entry.job.metadata["archive_path"]) == moved_archive
        assert job.id not in {item.id for item in client.app.state.store.list_jobs()}

        opened = client.get(f"/api/v1/contents/{content['id']}/result")
        assert opened.status_code == 200, opened.text
        exported = client.get(f"/api/v1/contents/{content['id']}/export")
        assert exported.status_code == 200, exported.text
        assert "可打开的隐藏归档" in exported.text


def test_failed_and_cancelled_job_deletes_remain_physical(tmp_path: Path):
    for state in (JobState.FAILED, JobState.CANCELLED):
        case_dir = tmp_path / state.value
        case_dir.mkdir()
        with make_client(case_dir) as client:
            _content, job = create_job(client, f"{state.value}-physical")
            job.state = state
            job.completed_at = datetime.now(UTC)
            client.app.state.store.save_job(job)

            assert client.delete(f"/api/v1/jobs/{job.id}").status_code == 204
            try:
                client.app.state.store.get_job(job.id)
            except LookupError:
                pass
            else:
                raise AssertionError("failed/cancelled task row should be physically deleted")


def test_collection_delete_hides_completed_job_and_preserves_archived_history(tmp_path: Path):
    with make_client(tmp_path) as client:
        content, job = create_job(client, "collection-hidden", metadata={"season_id": 812})
        job = complete_job(client, job.id)
        attach_archive(client, content, job)

        response = client.post("/api/v1/job-collections/season:812/delete")

        assert response.status_code == 200
        assert response.json() == {"cancelled": 0, "deleted": 1}
        assert job.id not in {item.id for item in client.app.state.store.list_jobs()}
        assert [
            item["content"]["id"]
            for item in client.get("/api/v1/history", params={"archived_only": "true"}).json()
        ] == [content["id"]]


def test_legacy_runtime_column_and_0017_migration_are_idempotent(tmp_path: Path):
    database_path = tmp_path / "legacy-hidden-at.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    core_root = Path(__file__).parents[1]
    config = Config(str(core_root / "alembic.ini"))
    config.set_main_option("script_location", str(core_root / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "0016_summary_style")
    engine = create_engine(database_url)
    assert "hidden_at" not in {
        column["name"] for column in inspect(engine).get_columns("jobs")
    }
    engine.dispose()

    store = SQLiteStore(database_url)
    assert "hidden_at" in {
        column["name"] for column in inspect(store.engine).get_columns("jobs")
    }
    store.engine.dispose()

    command.upgrade(config, "head")
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    assert "hidden_at" in {
        column["name"] for column in inspect(engine).get_columns("jobs")
    }
    engine.dispose()
