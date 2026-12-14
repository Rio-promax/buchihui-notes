"""11-25 代码审核第三批的回归测试：R2 切换归档目录时自动迁移、R7 彻底删除先暂存。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.api.main import create_app
from app.archive import purge
from app.archive.relocation import ArchiveMigrationError, plan_migration
from app.db.models import JobRow
from app.domain.jobs import JobState
from fastapi.testclient import TestClient


def _client(tmp_path: Path, database: str = "sqlite:///:memory:") -> TestClient:
    app = create_app(database, tmp_path / "old-root")
    app.state.store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "test-key")
    app.state.store.set_setting("summary_model", "test-model")
    return TestClient(app)


def _create_content(client: TestClient, title: str) -> str:
    response = client.post(
        "/api/v1/contents", json={"kind": "video", "title": title, "platform": "local"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _create_job(client: TestClient, content_id: str) -> str:
    response = client.post(
        f"/api/v1/contents/{content_id}/analysis-runs",
        json={"model": "test-model", "strength": "quick"},
    )
    assert response.status_code == 201
    return response.json()["job"]["id"]


def _set_job(client: TestClient, job_id: str, *, state: str | None = None, **metadata) -> None:
    with client.app.state.store.session_factory.begin() as session:
        row = session.get(JobRow, job_id)
        row.metadata_json = {**(row.metadata_json or {}), **metadata}
        if state is not None:
            row.state = state


def _job_metadata(client: TestClient, job_id: str) -> dict:
    with client.app.state.store.session_factory() as session:
        return dict(session.get(JobRow, job_id).metadata_json or {})


def _archived_job(client: TestClient, title: str) -> tuple[str, str, Path]:
    root = client.app.state.archive_root
    content_id = _create_content(client, title)
    job_id = _create_job(client, content_id)
    archive = root / "2026" / "local" / f"{title}--{content_id}"
    archive.mkdir(parents=True)
    (archive / "index.md").write_text(title, encoding="utf-8")
    checkpoints = root / ".checkpoints" / job_id
    checkpoints.mkdir(parents=True, exist_ok=True)
    (checkpoints / "transcript.json").write_text("{}", encoding="utf-8")
    _set_job(
        client, job_id, state=JobState.COMPLETED.value,
        archive_path=str(archive), checkpoint_dir=str(checkpoints),
    )
    return content_id, job_id, archive


# R2 ----------------------------------------------------------------------


def test_r2_switching_root_moves_registered_archives_and_keeps_user_files(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    old_root = client.app.state.archive_root
    _content_id, job_id, archive = _archived_job(client, "第一条")
    user_file = old_root / "我的笔记.txt"
    user_file.write_text("用户自己的文件", encoding="utf-8")
    new_root = (tmp_path / "new-root").resolve()
    moved = new_root / archive.relative_to(old_root)

    response = client.put("/api/v1/settings", json={"archive_root": str(new_root)})

    assert response.status_code == 200, response.text
    assert (moved / "index.md").read_text(encoding="utf-8") == "第一条"
    assert not archive.exists()
    assert user_file.exists(), "旧根目录中的用户文件不能被删除"
    assert "1 项" in response.json()["archive_migration_note"]
    metadata = _job_metadata(client, job_id)
    assert Path(metadata["archive_path"]) == moved
    assert Path(metadata["checkpoint_dir"]) == new_root / ".checkpoints" / job_id
    assert client.app.state.archive_root == new_root
    assert client.app.state.workflow.archive_root == new_root
    assert client.app.state.store.get_setting("archive_root") == str(new_root)


def test_r2_no_note_when_old_root_holds_only_app_files(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _archived_job(client, "只有应用文件")

    response = client.put(
        "/api/v1/settings", json={"archive_root": str(tmp_path / "new-root")},
    )

    assert response.status_code == 200, response.text
    assert response.json()["archive_migration_note"] is None


def test_r2_ask_index_is_rebuilt_on_the_new_root(tmp_path: Path) -> None:
    client = _client(tmp_path)
    content_id = _create_content(client, "索引")
    client.app.state.ask_index = object()  # 切换前的旧索引
    new_root = (tmp_path / "new-root").resolve()

    assert client.put("/api/v1/settings", json={"archive_root": str(new_root)}).status_code == 200
    assert client.app.state.ask_index is None
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200  # 触发重建索引

    assert client.app.state.ask_index.archive_root == new_root


def test_r2_purge_works_after_migration(tmp_path: Path) -> None:
    client = _client(tmp_path)
    content_id, _job_id, archive = _archived_job(client, "迁移后删除")
    new_root = (tmp_path / "new-root").resolve()
    moved = new_root / archive.relative_to(client.app.state.archive_root)
    assert client.put("/api/v1/settings", json={"archive_root": str(new_root)}).status_code == 200
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 200, response.text
    assert not moved.exists()


def test_r2_switch_is_refused_while_a_job_is_queued(tmp_path: Path) -> None:
    client = _client(tmp_path)
    old_root = client.app.state.archive_root
    _content_id, job_id, archive = _archived_job(client, "排队中")
    _set_job(client, job_id, state=JobState.QUEUED.value)

    response = client.put("/api/v1/settings", json={"archive_root": str(tmp_path / "new-root")})

    assert response.status_code == 409
    assert archive.exists()
    assert client.app.state.archive_root == old_root
    assert client.app.state.store.get_setting("archive_root") is None


def test_r2_target_must_be_empty(tmp_path: Path) -> None:
    client = _client(tmp_path)
    target = tmp_path / "busy"
    target.mkdir()
    (target / "something.txt").write_text("x", encoding="utf-8")

    response = client.put("/api/v1/settings", json={"archive_root": str(target)})

    assert response.status_code == 422
    assert "空目录" in response.json()["detail"]


def test_r2_nested_roots_are_rejected(tmp_path: Path) -> None:
    old_root = tmp_path / "old"
    inside = old_root / "inner"
    inside.mkdir(parents=True)

    with pytest.raises(ArchiveMigrationError, match="互相包含"):
        plan_migration(old_root, inside, [])


def test_r2_failed_database_write_discards_the_copy(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    _content_id, job_id, archive = _archived_job(client, "写库失败")
    new_root = tmp_path / "new-root"

    def fail(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client.app.state.store, "set_settings_atomically", fail)
    with pytest.raises(RuntimeError):
        client.put("/api/v1/settings", json={"archive_root": str(new_root)})

    assert (archive / "index.md").exists(), "提交前旧目录不能被动"
    assert not any(new_root.rglob("index.md")), "新目录中的副本要撤回"
    assert Path(_job_metadata(client, job_id)["archive_path"]) == archive


def test_r2_job_starting_during_copy_rolls_back(tmp_path: Path, monkeypatch) -> None:
    from app.api import main as main_module

    client = _client(tmp_path)
    _content_id, job_id, archive = _archived_job(client, "复制期间开始")
    new_root = tmp_path / "new-root"
    original_copy = main_module.copy_plan

    def copy_then_start_job(plan):
        original_copy(plan)
        _set_job(client, job_id, state=JobState.QUEUED.value)

    monkeypatch.setattr(main_module, "copy_plan", copy_then_start_job)

    response = client.put("/api/v1/settings", json={"archive_root": str(new_root)})

    assert response.status_code == 409
    assert (archive / "index.md").exists()
    assert not any(new_root.rglob("index.md"))
    assert Path(_job_metadata(client, job_id)["archive_path"]) == archive
    assert client.app.state.store.get_setting("archive_root") is None


# R7 ----------------------------------------------------------------------


def _trashed_content_with_archives(client: TestClient, count: int):
    root = client.app.state.archive_root
    content_id = _create_content(client, "多目录")
    directories = []
    for index in range(count):
        job_id = _create_job(client, content_id)
        directory = root / "2026" / "local" / f"{index:02d}_多目录--{content_id}"
        directory.mkdir(parents=True)
        (directory / "index.md").write_text(str(index), encoding="utf-8")
        _set_job(client, job_id, state=JobState.COMPLETED.value, archive_path=str(directory))
        directories.append(directory)
    assert client.delete(f"/api/v1/contents/{content_id}").status_code == 200
    return root, content_id, directories


def test_r7_second_directory_locked_keeps_everything(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    root, content_id, directories = _trashed_content_with_archives(client, 2)
    real_move = purge._move
    calls = []

    def move(source, target):
        calls.append(source)
        if len(calls) == 2:
            raise PermissionError("locked by explorer")
        real_move(source, target)

    monkeypatch.setattr(purge, "_move", move)

    response = client.delete(f"/api/v1/contents/{content_id}/purge")

    assert response.status_code == 409
    assert "被占用" in response.json()["detail"]
    assert all((directory / "index.md").exists() for directory in directories)
    assert not any((root / purge.STAGING_DIRECTORY).glob("*/manifest.json"))
    assert client.get(f"/api/v1/contents/{content_id}").status_code == 200


def test_r7_database_failure_restores_staged_directories(tmp_path: Path, monkeypatch) -> None:
    client = _client(tmp_path)
    _root, content_id, directories = _trashed_content_with_archives(client, 2)

    def fail(_content_id):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(client.app.state.store, "purge_content", fail)
    with pytest.raises(RuntimeError):
        client.delete(f"/api/v1/contents/{content_id}/purge")

    assert all((directory / "index.md").exists() for directory in directories)


def test_r7_successful_purge_leaves_no_staging(tmp_path: Path) -> None:
    client = _client(tmp_path)
    root, content_id, directories = _trashed_content_with_archives(client, 2)

    assert client.delete(f"/api/v1/contents/{content_id}/purge").status_code == 200

    assert not any(directory.exists() for directory in directories)
    purge.drain()
    assert not any((root / purge.STAGING_DIRECTORY).glob("*"))


def _staged_operation(root: Path, originals: list[Path]) -> Path:
    for original in originals:
        original.mkdir(parents=True)
        (original / "index.md").write_text("archive", encoding="utf-8")
    return purge.stage(root, "content-1", originals)


def _always(value: bool):
    return lambda _content_id: value


def test_r7_recover_restores_when_content_still_exists(tmp_path: Path) -> None:
    root = tmp_path / "root"
    originals = [root / "a", root / "b"]
    operation = _staged_operation(root, originals)

    purge.recover(root, _always(True))

    assert all((original / "index.md").exists() for original in originals)
    assert not operation.exists()


def test_r7_recover_deletes_when_content_is_gone(tmp_path: Path) -> None:
    root = tmp_path / "root"
    originals = [root / "a"]
    operation = _staged_operation(root, originals)

    purge.recover(root, _always(False))

    assert not operation.exists()
    assert not originals[0].exists()


def test_r7_recover_handles_partially_staged_operation(tmp_path: Path) -> None:
    root = tmp_path / "root"
    originals = [root / "a", root / "b"]
    operation = _staged_operation(root, originals)
    # 模拟只移动了第一个目录就退出：把第二个移回原位。
    manifest = json.loads((operation / purge.MANIFEST_NAME).read_text(encoding="utf-8"))
    second = manifest["items"][1]
    Path(second["staged"]).rename(second["original"])

    purge.recover(root, _always(True))

    assert all((original / "index.md").exists() for original in originals)
    assert not operation.exists()


def _lookup_fails(_content_id: str) -> bool:
    raise RuntimeError("database unavailable")


@pytest.mark.parametrize("case", ["broken_manifest", "lookup_fails", "original_occupied"])
def test_r7_recover_keeps_files_when_not_provably_safe(tmp_path: Path, case: str) -> None:
    root = tmp_path / "root"
    originals = [root / "a"]
    operation = _staged_operation(root, originals)
    content_exists = _always(True)
    if case == "broken_manifest":
        (operation / purge.MANIFEST_NAME).write_text("{not json", encoding="utf-8")
    elif case == "lookup_fails":
        content_exists = _lookup_fails
    else:
        originals[0].mkdir()

    purge.recover(root, content_exists)

    assert operation.exists()
    assert any(operation.rglob("index.md"))


def test_r7_startup_restores_purge_interrupted_before_commit(tmp_path: Path) -> None:
    database = f"sqlite:///{(tmp_path / 'knowledge.db').as_posix()}"
    client = _client(tmp_path, database)
    root, content_id, directories = _trashed_content_with_archives(client, 1)
    purge.stage(root, content_id, directories)  # 已移入暂存区，数据库尚未删除就退出
    assert not directories[0].exists()
    client.app.state.store.engine.dispose()

    restarted = create_app(database, root)

    assert (directories[0] / "index.md").exists()
    assert not any((root / purge.STAGING_DIRECTORY).glob("*"))
    restarted.state.store.engine.dispose()
