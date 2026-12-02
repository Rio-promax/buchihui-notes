from sqlalchemy import event
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform


def _seed_item(store, index: int, *, tag_id: str, folder_id: str):
    content = store.create_content(
        kind=ContentKind.VIDEO,
        title=f"内容 {index}",
        platform=SourcePlatform.BILIBILI,
        canonical_url=f"https://www.bilibili.com/video/BV{index}",
        tag_ids=[tag_id],
        favorite_folder_ids=[folder_id],
    )
    run, job = store.create_analysis_run(content.id, AnalysisSettings(model="test"))
    return content, run, job


def _count_statements(store, operation):
    statements = []
    listener = lambda _conn, _cursor, statement, _params, _context, _many: statements.append(statement)
    event.listen(store.engine, "before_cursor_execute", listener)
    try:
        result = operation()
    finally:
        event.remove(store.engine, "before_cursor_execute", listener)
    return result, statements


def test_history_endpoint_batches_tags_and_folders_for_all_rows(tmp_path):
    app = create_app(
        "sqlite:///:memory:", archive_root=tmp_path / "archives", skills_root=tmp_path / "skills"
    )
    with TestClient(app) as client:
        store = client.app.state.store
        tag = store.create_tag("阅读")
        folder = store.create_favorite_folder("待读")
        for index in range(8):
            _seed_item(store, index, tag_id=tag.id, folder_id=folder.id)

        payload, statements = _count_statements(
            store, lambda: client.get("/api/v1/history?limit=200")
        )

    assert payload.status_code == 200
    entries = payload.json()
    assert len(entries) == 8
    assert all(entry["content"]["tag_ids"] == [tag.id] for entry in entries)
    assert all(entry["content"]["tag_names"] == ["阅读"] for entry in entries)
    assert all(entry["content"]["favorite_folder_ids"] == [folder.id] for entry in entries)
    assert len(statements) <= 3, "history reads should use one list query and two association queries"


def test_jobs_endpoint_batches_run_and_content_lookups(tmp_path):
    app = create_app(
        "sqlite:///:memory:", archive_root=tmp_path / "archives", skills_root=tmp_path / "skills"
    )
    with TestClient(app) as client:
        store = client.app.state.store
        tag = store.create_tag("主题")
        folder = store.create_favorite_folder("收藏")
        expected = []
        for index in range(8):
            content, _run, job = _seed_item(store, index, tag_id=tag.id, folder_id=folder.id)
            expected.append((job.id, content.id, content.title))

        payload, statements = _count_statements(store, lambda: client.get("/api/v1/jobs?limit=200"))

    assert payload.status_code == 200
    jobs = payload.json()
    by_id = {job["id"]: job for job in jobs}
    assert len(by_id) == 8
    for job_id, content_id, title in expected:
        assert by_id[job_id]["content_id"] == content_id
        assert by_id[job_id]["content_title"] == title
    assert len(statements) <= 2, "jobs should use one ordered list query and one relation query"


def test_content_association_batch_chunks_large_id_lists_and_defaults_missing_links(tmp_path):
    app = create_app(
        "sqlite:///:memory:", archive_root=tmp_path / "archives", skills_root=tmp_path / "skills"
    )
    with TestClient(app) as client:
        store = client.app.state.store
        tag = store.create_tag("读物")
        folder = store.create_favorite_folder("稍后")
        content, _run, _job = _seed_item(store, 0, tag_id=tag.id, folder_id=folder.id)
        ids = [content.id, *[f"missing-{index}" for index in range(900)]]

        associations, statements = _count_statements(store, lambda: store.get_content_associations(ids))

    assert len(associations) == len(ids)
    assert associations[content.id] == {
        "favorite_folder_ids": [folder.id],
        "tag_ids": [tag.id],
        "tag_names": ["读物"],
    }
    assert associations["missing-899"] == {
        "favorite_folder_ids": [], "tag_ids": [], "tag_names": []
    }
    assert len(statements) == 4, "901 IDs require two bounded queries for each relation type"
