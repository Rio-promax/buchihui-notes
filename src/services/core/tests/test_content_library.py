import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from app.api.main import create_app
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings
from fastapi.testclient import TestClient
from sqlalchemy import inspect


def make_client(tmp_path: Path) -> TestClient:
    app = create_app("sqlite:///:memory:", tmp_path / "knowledge-root")
    store = app.state.store
    store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_secret_setting("summary_api_key", "test-key", purpose="总结模型 API Key")
    return TestClient(app)


def install_fake_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.workflows import analyze

    class FakeSummarizer:
        def __init__(self, _settings) -> None:
            pass

        def summarize_chunks(self, chunks, *, title, strength, prompt, skill=None, text_material=False):
            text = "\n".join(chunk.text for chunk in chunks)
            return SimpleNamespace(
                markdown=f"# 内容总结\n\n## 概览\n\n{text}\n",
                overview=text,
            )

    monkeypatch.setattr(analyze, "OpenAICompatibleSummarizer", FakeSummarizer)


def create_content(client: TestClient, title: str, *, category: str = "未分类") -> dict:
    response = client.post(
        "/api/v1/contents",
        json={
            "kind": "video",
            "title": title,
            "platform": "bilibili",
            "canonical_url": f"https://www.bilibili.com/video/{title}",
            "author": "测试作者",
            "language": "zh-CN",
            "duration_seconds": 120,
            "published_at": "2026-08-20T12:00:00Z",
            "category": category,
            "processing_model": "test-model",
        },
    )
    assert response.status_code == 201
    content = response.json()
    run = client.post(
        f"/api/v1/contents/{content['id']}/analysis-runs",
        json={"model": "test-model"},
    )
    assert run.status_code == 201
    return content


def complete_content_job(client: TestClient, content_id: str) -> None:
    job = client.app.state.store.get_history_entry(content_id).job
    for target in (
        JobState.ACQUIRING,
        JobState.EXTRACTING,
        JobState.TRANSCRIBING,
        JobState.CHUNKING,
        JobState.SUMMARIZING,
        JobState.ARCHIVING,
        JobState.INDEXING,
        JobState.COMPLETED,
    ):
        job.transition(target)
    client.app.state.store.save_job(job)


def test_content_library_supports_sort_filter_and_source_metadata(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = create_content(client, "BV-first", category="课程")
    second = create_content(client, "BV-second", category="课程")

    assert first["published_at"] == "2026-08-20T12:00:00Z"
    assert first["acquisition_method"] == "api"
    assert first["processing_model"] == "test-model"

    ascending = client.get(
        "/api/v1/history",
        params={"category": "课程", "sort_by": "created_at", "order": "asc"},
    )
    descending = client.get(
        "/api/v1/history",
        params={"category": "课程", "sort_by": "created_at", "order": "desc"},
    )
    assert ascending.status_code == 200
    assert [item["content"]["id"] for item in descending.json()] == [
        item["content"]["id"] for item in ascending.json()
    ][::-1]
    assert {item["content"]["id"] for item in ascending.json()} == {
        first["id"],
        second["id"],
    }


def test_archived_library_count_is_global_and_excludes_deleted(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = create_content(client, "BV-count-one")
    second = create_content(client, "BV-count-two")
    assert client.get("/api/v1/history/count").json() == {"total": 0}
    complete_content_job(client, first["id"])
    complete_content_job(client, second["id"])
    assert client.get("/api/v1/history/count").json() == {"total": 2}
    assert client.app.state.store.count_archived_contents() == 2
    client.app.state.store.soft_delete_content(first["id"])
    assert client.get("/api/v1/history/count").json() == {"total": 1}


def test_content_delete_restore_categories_and_batch_actions(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = create_content(client, "BV-delete-one")
    second = create_content(client, "BV-delete-two")

    updated = client.patch(
        f"/api/v1/contents/{first['id']}",
        json={"starred": True},
    )
    assert updated.status_code == 200
    assert updated.json()["starred"] is True

    moved = client.post(
        "/api/v1/contents/batch",
        json={"ids": [second["id"]], "action": "move", "category": "稍后阅读"},
    )
    assert moved.status_code == 200
    assert moved.json()[0]["category"] == "稍后阅读"
    assert client.get("/api/v1/history", params={"category": "稍后阅读"}).json()[0]["content"]["id"] == second["id"]

    deleted = client.delete(f"/api/v1/contents/{first['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_at"] is not None
    assert not any(item["content"]["id"] == first["id"] for item in client.get("/api/v1/history").json())
    trash = client.get("/api/v1/trash")
    assert trash.status_code == 200
    assert trash.json()[0]["content"]["id"] == first["id"]

    restored = client.post(f"/api/v1/contents/{first['id']}/restore")
    assert restored.status_code == 200
    assert restored.json()["deleted_at"] is None
    assert any(item["content"]["id"] == first["id"] for item in client.get("/api/v1/history").json())

    batch_deleted = client.post(
        "/api/v1/contents/batch",
        json={"ids": [first["id"], second["id"]], "action": "delete"},
    )
    assert batch_deleted.status_code == 200
    assert len(client.get("/api/v1/trash").json()) == 2


def test_duplicate_actions_and_content_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_summary(monkeypatch)
    client = make_client(tmp_path)
    payload = {"text": "字幕唯一词：保留原始内容。", "max_chunk_tokens": 32}

    first = client.post("/api/v1/imports/local", json=payload)
    assert first.status_code == 201
    first_payload = first.json()
    client.app.state.store.upsert_summary(
        first_payload["content"]["id"],
        "摘要不包含检索词",
        transcript_text="字幕索引独有词",
    )
    searched = client.get("/api/v1/history", params={"q": "字幕索引独有词"})
    assert searched.status_code == 200
    assert searched.json()[0]["content"]["id"] == first_payload["content"]["id"]
    reused = client.post("/api/v1/imports/local", json={**payload, "duplicate_action": "reuse"})
    assert reused.status_code == 201
    assert reused.json()["duplicate"] is True
    assert reused.json()["content"]["id"] == first_payload["content"]["id"]

    regenerated = client.post(
        "/api/v1/imports/local", json={**payload, "duplicate_action": "regenerate"}
    )
    assert regenerated.status_code == 201
    assert regenerated.json()["content"]["id"] != first_payload["content"]["id"]
    assert regenerated.json()["content"]["title"] == first_payload["content"]["title"] + "（1）"
    regenerated_job = client.get(
        f"/api/v1/jobs/{regenerated.json()['job']['id']}"
    ).json()
    assert regenerated.json()["content"]["title"].endswith("（1）")
    assert regenerated.json()["content"]["id"] in regenerated_job["archive_path"]
    assert regenerated_job["archive_path"].endswith("-1--" + regenerated.json()["content"]["id"])

    overwritten = client.post(
        "/api/v1/imports/local", json={**payload, "duplicate_action": "overwrite"}
    )
    assert overwritten.status_code == 201
    assert overwritten.json()["content"]["id"] == regenerated.json()["content"]["id"]
    assert overwritten.json()["run"]["id"] != first_payload["run"]["id"]

    content_id = first_payload["content"]["id"]
    markdown = client.get(f"/api/v1/contents/{content_id}/export", params={"format": "markdown"})
    plain = client.get(f"/api/v1/contents/{content_id}/export", params={"format": "text"})
    subtitle = client.get(f"/api/v1/contents/{content_id}/export", params={"format": "subtitle"})
    structured = client.get(f"/api/v1/contents/{content_id}/export", params={"format": "json"})
    assert markdown.status_code == plain.status_code == subtitle.status_code == structured.status_code == 200
    assert "字幕唯一词" in markdown.text
    assert "字幕唯一词" in plain.text
    assert "-->" in subtitle.text
    assert structured.json()["content_id"] == content_id

    batch_export = client.post(
        "/api/v1/contents/export",
        json={"ids": [content_id], "format": "markdown"},
    )
    assert batch_export.status_code == 200
    with ZipFile(BytesIO(batch_export.content)) as archive:
        assert archive.namelist()
        assert "字幕唯一词" in archive.read(archive.namelist()[0]).decode("utf-8")



def test_product_favorite_folder_contract_is_removed(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    content = create_content(client, "不应保留产品收藏夹关系")
    assert client.post("/api/v1/favorite-folders", json={"name": "旧收藏夹"}).status_code == 422
    assert client.patch("/api/v1/favorite-folders/legacy", json={"name": "旧名称"}).status_code == 422
    assert client.delete("/api/v1/favorite-folders/legacy").status_code == 422
    assert client.patch(
        f"/api/v1/contents/{content['id']}", json={"favorite_folder_ids": ["legacy"]},
    ).status_code == 422
    assert client.post(
        "/api/v1/contents/batch-groups",
        json={"content_ids": [content["id"]], "mode": "append", "folder_ids": ["legacy"]},
    ).status_code == 422
    current = client.get(f"/api/v1/contents/{content['id']}").json()
    assert "favorite_folder_ids" not in current
    assert "favorite" not in current


def test_library_tags_and_stars_share_completed_content_set(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    tagged_and_starred = create_content(client, "完成且多关系")
    tagged_only = create_content(client, "完成仅标签")
    starred_only = create_content(client, "完成仅星标")
    unfinished = create_content(client, "未完成关系")
    deleted = create_content(client, "已删除关系")
    for content in (tagged_and_starred, tagged_only, starred_only, deleted):
        complete_content_job(client, content["id"])

    primary_tag = client.post("/api/v1/tags", json={"name": "主标签"}).json()
    secondary_tag = client.post("/api/v1/tags", json={"name": "副标签"}).json()

    client.patch(
        f"/api/v1/contents/{tagged_and_starred['id']}",
        json={"tag_ids": [primary_tag["id"], secondary_tag["id"]], "starred": True},
    )
    client.patch(
        f"/api/v1/contents/{tagged_only['id']}",
        json={"tag_ids": [primary_tag["id"]]},
    )
    client.patch(f"/api/v1/contents/{starred_only['id']}", json={"starred": True})
    client.patch(f"/api/v1/contents/{unfinished['id']}", json={"tag_ids": [primary_tag["id"]]})
    client.patch(
        f"/api/v1/contents/{deleted['id']}",
        json={"tag_ids": [primary_tag["id"]]},
    )
    assert client.delete(f"/api/v1/contents/{deleted['id']}").status_code == 200

    library = client.get("/api/v1/history", params={"archived_only": "true"}).json()
    library_ids = {item["content"]["id"] for item in library}
    assert library_ids == {
        tagged_and_starred["id"],
        tagged_only["id"],
        starred_only["id"],
    }

    tags = {item["id"]: item for item in client.get("/api/v1/tags").json()}
    assert tags[primary_tag["id"]]["content_count"] == 2
    assert tags[secondary_tag["id"]]["content_count"] == 1
    tagged_ids = {
        item["content"]["id"]
        for item in client.get(
            "/api/v1/history",
            params={"tag_id": primary_tag["id"], "archived_only": "true"},
        ).json()
    }
    assert tagged_ids == {tagged_and_starred["id"], tagged_only["id"]}
    assert len(tagged_ids) == tags[primary_tag["id"]]["content_count"]
    secondary_tag_ids = {
        item["content"]["id"]
        for item in client.get(
            "/api/v1/history",
            params={"tag_id": secondary_tag["id"], "archived_only": "true"},
        ).json()
    }
    assert secondary_tag_ids == {tagged_and_starred["id"]}
    assert len(secondary_tag_ids) == tags[secondary_tag["id"]]["content_count"]
    starred_ids = {item["content"]["id"] for item in library if item["content"]["starred"]}
    assert starred_ids == {tagged_and_starred["id"], starred_only["id"]}

    cleared_tag = client.get("/api/v1/history", params={"archived_only": "true"}).json()
    assert {item["content"]["id"] for item in cleared_tag} == library_ids


def test_tags_introduction_batch_and_job_retention(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = create_content(client, "标签内容一")
    second = create_content(client, "标签内容二")

    tag = client.post("/api/v1/tags", json={"name": "教程"})
    assert tag.status_code == 201
    tag_id = tag.json()["id"]
    updated = client.patch(
        f"/api/v1/contents/{first['id']}",
        json={"tag_ids": [tag_id], "introduction": "三十字以内的内容简介"},
    )
    assert updated.status_code == 200
    assert updated.json()["tag_ids"] == [tag_id]
    assert updated.json()["tag_names"] == ["教程"]
    assert updated.json()["introduction"] == "三十字以内的内容简介"
    assert client.get("/api/v1/history", params={"tag_id": tag_id, "archived_only": "false"}).json()[0]["content"]["id"] == first["id"]

    introduction = "《书名》" + "一" * 96
    assert len(introduction) == 100
    long_introduction = client.patch(
        f"/api/v1/contents/{first['id']}",
        json={"introduction": introduction},
    )
    assert long_introduction.status_code == 200
    assert long_introduction.json()["introduction"] == introduction

    batch = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first["id"], second["id"], "missing"], "operation": "add_tags", "tag_ids": [tag_id]},
    )
    assert batch.status_code == 200
    assert first["id"] in batch.json()["skipped"]
    assert second["id"] in batch.json()["succeeded"]
    assert any(item["id"] == "missing" for item in batch.json()["failed"])

    too_long = client.patch(
        f"/api/v1/contents/{first['id']}",
        json={"introduction": "一" * 101},
    )
    assert too_long.status_code == 422

    run_response = client.post(
        f"/api/v1/contents/{second['id']}/analysis-runs", json={"model": "test-model"}
    )
    assert run_response.status_code == 201
    job = client.app.state.store.get_job(run_response.json()["job"]["id"])
    from app.domain.jobs import JobState
    for target in (JobState.ACQUIRING, JobState.EXTRACTING, JobState.TRANSCRIBING, JobState.CHUNKING, JobState.SUMMARIZING, JobState.ARCHIVING, JobState.INDEXING, JobState.COMPLETED):
        job.transition(target)
    archive_file = tmp_path / "knowledge-root" / "retained" / "record.json"
    archive_file.parent.mkdir(parents=True, exist_ok=True)
    archive_file.write_text('{"content_id": "retained"}', encoding="utf-8")
    job.metadata["archive_path"] = str(archive_file.parent)
    client.app.state.store.save_job(job)
    deleted = client.delete(f"/api/v1/jobs/{job.id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/contents/{second['id']}").status_code == 200
    assert archive_file.is_file()
    assert client.get("/api/v1/history", params={"archived_only": "false"}).json()

    assert client.delete(f"/api/v1/contents/{first['id']}").status_code == 200
    deleted_batch = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first["id"]], "operation": "add_tags", "tag_ids": [tag_id]},
    )
    assert deleted_batch.status_code == 200
    assert deleted_batch.json()["skipped"] == [first["id"]]


def test_tag_batch_rename_delete_sync_archives_without_losing_unparsed_body(
    tmp_path: Path,
) -> None:
    from app.archive.schema import render_markdown

    client = make_client(tmp_path)
    contents = []
    for title in ("标签归档一", "标签归档二", "标签归档旧格式"):
        response = client.post(
            "/api/v1/contents",
            json={
                "kind": "video",
                "title": title,
                "platform": "bilibili",
                "canonical_url": f"https://www.bilibili.com/video/{title}",
            },
        )
        assert response.status_code == 201
        content = response.json()
        client.app.state.store.create_analysis_run(
            content["id"], AnalysisSettings(model="test-model"),
        )
        contents.append(content)
    archive_files: dict[str, tuple[Path, Path, str | None]] = {}
    for index, content in enumerate(contents):
        directory = tmp_path / "tag-archives" / content["id"]
        directory.mkdir(parents=True)
        record = {
            "schema_version": "archive-v1",
            "content_id": content["id"],
            "title": content["title"],
            "source_url": content["canonical_url"],
            "source_platform": "bilibili",
            "analyzed_at": "2026-11-30T00:00:00+00:00",
            "model": "test-model",
            "prompt_version": "test-prompt",
            "transcript_source": "subtitle",
            "content_hash": f"hash-{content['id']}",
            "tags": [],
        }
        record_path = directory / "record.json"
        index_path = directory / "index.md"
        record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        body = f"归档正文 {index + 1}\n保留第二行"
        if index == 0:
            body += "\n\n---\n\ncontent body marker should survive"
        if index == 2:
            original_index = (
                f"# {content['title']}\n\n{body}\n\n---\n\n"
                "unparsed body after embedded separator\n"
            )
            index_path.write_text(original_index, encoding="utf-8")
            expected_body = None
        else:
            index_path.write_text(render_markdown(record, body), encoding="utf-8")
            expected_body = body
        job = client.app.state.store.get_history_entry(content["id"]).job
        job.metadata["archive_path"] = str(directory)
        client.app.state.store.save_job(job)
        archive_files[content["id"]] = (record_path, index_path, expected_body)

    original_unparsed_index = archive_files[contents[2]["id"]][1].read_text(encoding="utf-8")
    first_content_id = contents[0]["id"]
    first_record_path, first_index_path, _ = archive_files[first_content_id]
    first_record = json.loads(first_record_path.read_text(encoding="utf-8"))
    legacy_introduction = "legacy introduction line one\n\n---\n\nlegacy line two"
    first_record["introduction"] = legacy_introduction
    first_record_path.write_text(json.dumps(first_record, ensure_ascii=False), encoding="utf-8")
    legacy_lines = first_index_path.read_text(encoding="utf-8").splitlines()
    legacy_lines.insert(1, f"- 简介：{legacy_introduction}")
    first_index_path.write_text("\n".join(legacy_lines).rstrip() + "\n", encoding="utf-8")
    introduction_text = "generated introduction line one\n\n---\n\nline two"
    introduction = client.patch(
        f"/api/v1/contents/{first_content_id}",
        json={"introduction": introduction_text},
    )
    assert introduction.status_code == 200
    introduced_index = archive_files[first_content_id][1].read_text(encoding="utf-8")
    assert f"- 简介：{introduction_text}" in introduced_index
    assert legacy_introduction not in introduced_index
    assert introduced_index.endswith(f"{archive_files[first_content_id][2]}\n")
    replacement_introduction = "replacement introduction line one\n\nreplacement line two"
    replaced_introduction = client.patch(
        f"/api/v1/contents/{first_content_id}",
        json={"introduction": replacement_introduction},
    )
    assert replaced_introduction.status_code == 200
    replaced_index = archive_files[first_content_id][1].read_text(encoding="utf-8")
    assert f"- 简介：{replacement_introduction}" in replaced_index
    assert introduction_text not in replaced_index
    assert replaced_index == render_markdown(
        json.loads(archive_files[first_content_id][0].read_text(encoding="utf-8")),
        archive_files[first_content_id][2],
    )
    tag = client.post("/api/v1/tags", json={"name": "待改名"}).json()
    assigned = client.post(
        "/api/v1/contents/batch-organize",
        json={
            "ids": [content["id"] for content in contents],
            "operation": "add_tags",
            "tag_ids": [tag["id"]],
        },
    )
    assert assigned.status_code == 200
    assert set(assigned.json()["succeeded"]) == {content["id"] for content in contents}

    for content in contents:
        record_path, index_path, expected_body = archive_files[content["id"]]
        assert json.loads(record_path.read_text(encoding="utf-8"))["tags"] == ["待改名"]
        if expected_body is not None:
            index_text = index_path.read_text(encoding="utf-8")
            assert index_text.endswith(f"{expected_body}\n")
            if content["id"] == first_content_id:
                assert index_text == render_markdown(
                    json.loads(record_path.read_text(encoding="utf-8")), expected_body,
                )

    renamed = client.patch(f"/api/v1/tags/{tag['id']}", json={"name": "已改名"})
    assert renamed.status_code == 200
    for content in contents:
        record_path, index_path, expected_body = archive_files[content["id"]]
        assert json.loads(record_path.read_text(encoding="utf-8"))["tags"] == ["已改名"]
        if expected_body is not None:
            index_text = index_path.read_text(encoding="utf-8")
            assert "- 标签：已改名" in index_text
            assert index_text.endswith(f"{expected_body}\n")
            if content["id"] == first_content_id:
                assert index_text == render_markdown(
                    json.loads(record_path.read_text(encoding="utf-8")), expected_body,
                )
    assert archive_files[contents[2]["id"]][1].read_text(encoding="utf-8") == original_unparsed_index

    removed = client.post(
        "/api/v1/contents/batch-organize",
        json={
            "ids": [content["id"] for content in contents],
            "operation": "remove_tags",
            "tag_ids": [tag["id"]],
        },
    )
    assert removed.status_code == 200
    for content in contents:
        record_path, index_path, expected_body = archive_files[content["id"]]
        assert json.loads(record_path.read_text(encoding="utf-8"))["tags"] == []
        if expected_body is not None:
            index_text = index_path.read_text(encoding="utf-8")
            assert "- 标签：" not in index_text
            assert index_text.endswith(f"{expected_body}\n")
            if content["id"] == first_content_id:
                assert index_text == render_markdown(
                    json.loads(record_path.read_text(encoding="utf-8")), expected_body,
                )
    assert archive_files[contents[2]["id"]][1].read_text(encoding="utf-8") == original_unparsed_index

    reassigned = client.post(
        "/api/v1/contents/batch-organize",
        json={
            "ids": [content["id"] for content in contents],
            "operation": "add_tags",
            "tag_ids": [tag["id"]],
        },
    )
    assert reassigned.status_code == 200
    assert set(reassigned.json()["succeeded"]) == {content["id"] for content in contents}
    for content in contents:
        record_path, index_path, expected_body = archive_files[content["id"]]
        assert json.loads(record_path.read_text(encoding="utf-8"))["tags"] == ["已改名"]
        if expected_body is not None:
            index_text = index_path.read_text(encoding="utf-8")
            assert "- 标签：已改名" in index_text
            assert index_text.endswith(f"{expected_body}\n")
            if content["id"] == first_content_id:
                assert index_text == render_markdown(
                    json.loads(record_path.read_text(encoding="utf-8")), expected_body,
                )

    deleted = client.delete(f"/api/v1/tags/{tag['id']}")
    assert deleted.status_code == 204
    for content in contents:
        record_path, index_path, expected_body = archive_files[content["id"]]
        assert json.loads(record_path.read_text(encoding="utf-8"))["tags"] == []
        if expected_body is not None:
            index_text = index_path.read_text(encoding="utf-8")
            assert "- 标签：" not in index_text
            assert index_text.endswith(f"{expected_body}\n")
            if content["id"] == first_content_id:
                assert index_text == render_markdown(
                    json.loads(record_path.read_text(encoding="utf-8")), expected_body,
                )
    assert archive_files[contents[2]["id"]][1].read_text(encoding="utf-8") == original_unparsed_index


@pytest.mark.parametrize("sync_kind", ["introduction", "tags"])
@pytest.mark.parametrize(
    "failed_file",
    ["record-stage", "index-stage", "backup-stage", "index-commit", "record-commit"],
)
def test_archive_metadata_sync_recovers_after_staged_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sync_kind: str,
    failed_file: str,
) -> None:
    from app.api import main as main_module
    from app.archive.schema import render_markdown

    client = make_client(tmp_path)
    response = client.post(
        "/api/v1/contents",
        json={
            "kind": "video",
            "title": f"归档同步失败-{sync_kind}-{failed_file}",
            "platform": "bilibili",
            "canonical_url": f"https://www.bilibili.com/video/archive-sync-{sync_kind}-{failed_file}",
        },
    )
    assert response.status_code == 201
    content = response.json()
    store = client.app.state.store
    store.create_analysis_run(content["id"], AnalysisSettings(model="test-model"))
    directory = tmp_path / "archive-sync" / content["id"]
    directory.mkdir(parents=True)
    record_path = directory / "record.json"
    index_path = directory / "index.md"
    record = {
        "schema_version": "archive-v1",
        "content_id": content["id"],
        "title": content["title"],
        "source_url": content["canonical_url"],
        "source_platform": "bilibili",
        "analyzed_at": "2026-11-30T00:00:00+00:00",
        "model": "test-model",
        "prompt_version": "test-prompt",
        "transcript_source": "subtitle",
        "content_hash": f"hash-{content['id']}",
        "tags": [],
        "introduction": "",
    }
    body = "正文第一行\n\n---\n\n正文分隔符之后仍是正文"
    record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    index_path.write_text(render_markdown(record, body), encoding="utf-8")
    entry = store.get_history_entry(content["id"])
    entry.job.metadata["archive_path"] = str(directory)
    store.save_job(entry.job)
    original_record = record_path.read_text(encoding="utf-8")
    original_index = index_path.read_text(encoding="utf-8")
    expected_record = dict(record)
    if sync_kind == "introduction":
        introduction = "更新简介第一行\n\n更新简介第二行"
        expected_record["introduction"] = introduction
        sync = lambda: main_module._sync_content_introduction(
            store, content["id"], introduction,
        )
    else:
        expected_record["tags"] = ["新标签"]
        expected_record.update({
            "starred": False,
            "purposes": [],
            "domains": {"ids": [], "state": "auto"},
        })
        sync = lambda: main_module._sync_content_tags(store, content["id"], ["新标签"])

    failure_used = False
    if failed_file.endswith("-commit"):
        original_replace = main_module.os.replace
        target_path = index_path if failed_file == "index-commit" else record_path

        def fail_commit_replace(source, destination):
            nonlocal failure_used
            if not failure_used and Path(destination) == target_path:
                failure_used = True
                raise OSError("injected archive file replace failure")
            return original_replace(source, destination)

        with monkeypatch.context() as injected:
            injected.setattr(main_module.os, "replace", fail_commit_replace)
            sync()
    else:
        original_write_bytes = Path.write_bytes

        def fail_staged_write(path: Path, payload: bytes) -> int:
            nonlocal failure_used
            target_prefix = {
                "record-stage": ".r",
                "index-stage": ".i",
                "backup-stage": ".b",
            }[failed_file]
            if not failure_used and path.name.startswith(target_prefix):
                failure_used = True
                original_write_bytes(path, payload[: max(1, len(payload) // 2)])
                raise OSError("injected partial archive file write failure")
            return original_write_bytes(path, payload)

        with monkeypatch.context() as injected:
            injected.setattr(Path, "write_bytes", fail_staged_write)
            sync()
    assert failure_used
    assert record_path.read_text(encoding="utf-8") == original_record
    assert index_path.read_text(encoding="utf-8") == original_index

    sync()
    assert json.loads(record_path.read_text(encoding="utf-8")) == expected_record
    assert index_path.read_text(encoding="utf-8") == render_markdown(expected_record, body)

    original_unlink = Path.unlink
    cleanup_failed = False

    def fail_rollback_cleanup(path: Path, *args, **kwargs) -> None:
        nonlocal cleanup_failed
        if not cleanup_failed and path.name.startswith(".b") and path.name.endswith("r"):
            cleanup_failed = True
            raise OSError("injected archive rollback cleanup failure")
        original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as injected:
        injected.setattr(Path, "unlink", fail_rollback_cleanup)
        sync()
    assert cleanup_failed
    rollback_files = list(directory.glob(".b*r"))
    assert len(rollback_files) == 1
    assert json.loads(record_path.read_text(encoding="utf-8")) == expected_record
    assert index_path.read_text(encoding="utf-8") == render_markdown(expected_record, body)

    sync()
    assert list(directory.glob(".b*r")) == []
    assert json.loads(record_path.read_text(encoding="utf-8")) == expected_record
    assert index_path.read_text(encoding="utf-8") == render_markdown(expected_record, body)


def test_archive_sync_does_not_restore_backup_over_a_different_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import main as main_module
    from app.archive.schema import render_markdown

    client = make_client(tmp_path)
    response = client.post(
        "/api/v1/contents",
        json={
            "kind": "video",
            "title": "归档未知身份不回滚",
            "platform": "bilibili",
            "canonical_url": "https://www.bilibili.com/video/archive-unknown-record",
        },
    )
    assert response.status_code == 201
    content = response.json()
    store = client.app.state.store
    store.create_analysis_run(content["id"], AnalysisSettings(model="test-model"))
    directory = tmp_path / "a" / content["id"]
    directory.mkdir(parents=True)
    record_path = directory / "record.json"
    index_path = directory / "index.md"
    record = {
        "schema_version": "archive-v1",
        "content_id": content["id"],
        "title": content["title"],
        "source_url": content["canonical_url"],
        "source_platform": "bilibili",
        "analyzed_at": "2026-11-30T00:00:00+00:00",
        "model": "test-model",
        "prompt_version": "test-prompt",
        "transcript_source": "subtitle",
        "content_hash": f"hash-{content['id']}",
        "tags": [],
        "introduction": "",
    }
    body = "原始归档正文\n\n---\n\n正文分隔符之后仍是正文"
    record_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    index_path.write_text(render_markdown(record, body), encoding="utf-8")
    entry = store.get_history_entry(content["id"])
    entry.job.metadata["archive_path"] = str(directory)
    store.save_job(entry.job)

    original_replace = main_module.os.replace
    index_replacements = 0

    def fail_record_and_rollback_replace(source, destination):
        nonlocal index_replacements
        if Path(destination) == record_path:
            raise OSError("injected archive record commit failure")
        if Path(destination) == index_path:
            index_replacements += 1
            if index_replacements == 2:
                raise OSError("injected archive rollback replace failure")
        return original_replace(source, destination)

    with monkeypatch.context() as injected:
        injected.setattr(main_module.os, "replace", fail_record_and_rollback_replace)
        main_module._sync_content_tags(store, content["id"], ["本轮标签"])

    assert index_replacements == 2
    assert len(list(directory.glob(".b*r"))) == 1
    external_record = dict(record, tags=["其他归档路径更新的标签"])
    external_body = "另一条归档路径写入的正文\n\n---\n\n后续内容保留"
    record_path.write_text(
        json.dumps(external_record, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    external_index = render_markdown(external_record, external_body)
    index_path.write_text(external_index, encoding="utf-8")
    record_before_retry = record_path.read_text(encoding="utf-8")
    index_before_retry = index_path.read_text(encoding="utf-8")

    main_module._sync_content_tags(store, content["id"], ["后续标签"])

    assert record_path.read_text(encoding="utf-8") == record_before_retry
    assert index_path.read_text(encoding="utf-8") == index_before_retry
    assert index_path.read_text(encoding="utf-8") == external_index
    assert index_path.read_text(encoding="utf-8").endswith(f"{external_body}\n")
    assert len(list(directory.glob(".b*r"))) == 1


def test_tag_save_failure_leaves_existing_content_unchanged(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    content = create_content(client, "归类失败回归")

    missing_tag = client.patch(
        f"/api/v1/contents/{content['id']}",
        json={"tag_ids": ["missing-tag"]},
    )

    assert missing_tag.status_code == 404
    unchanged = client.get(f"/api/v1/contents/{content['id']}")
    assert unchanged.status_code == 200
    assert "favorite_folder_ids" not in unchanged.json()
    assert unchanged.json()["tag_ids"] == []


def test_runtime_schema_keeps_empty_legacy_folder_tables() -> None:
    store = SQLiteStore("sqlite:///:memory:")
    assert "ix_content_tags_tag_id" in {
        index["name"] for index in inspect(store.engine).get_indexes("content_tags")
    }
    for table in ("favorite_folders", "content_favorite_folders"):
        assert table in inspect(store.engine).get_table_names()
        with store.engine.connect() as connection:
            assert connection.exec_driver_sql(f"SELECT COUNT(*) FROM {table}").scalar_one() == 0


def test_non_archived_history_is_deduplicated_by_content(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    content = create_content(client, "多次处理但一张卡")
    rerun = client.post(
        f"/api/v1/contents/{content['id']}/analysis-runs", json={"model": "test-model"}
    )
    assert rerun.status_code == 201

    response = client.get("/api/v1/history", params={"archived_only": "false"})
    assert response.status_code == 200
    assert [item["content"]["id"] for item in response.json()] == [content["id"]]


def test_queue_reorder_and_priority_contract(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = create_content(client, "队列一")
    second = create_content(client, "队列二")
    jobs = client.get("/api/v1/jobs", params={"state": "queued"}).json()
    assert len(jobs) == 2
    ids = [jobs[1]["id"], jobs[0]["id"]]
    reordered = client.post("/api/v1/queue/reorder", json={"job_ids": ids})
    assert reordered.status_code == 200
    promoted = client.patch(
        f"/api/v1/jobs/{ids[1]}/priority",
        json={"priority": 1},
    )
    assert promoted.status_code == 200
    assert promoted.json()["priority"] == 1
    listed = client.get("/api/v1/jobs", params={"state": "queued"}).json()
    assert listed[0]["id"] == ids[1]
    assert {item["content_id"] for item in listed} == {first["id"], second["id"]}


def test_archived_history_deduplicates_retried_content(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    content = create_content(client, "重复归档")
    first_job = client.app.state.store.list_jobs()[0]
    from app.domain.jobs import JobState

    for target in (
        JobState.ACQUIRING,
        JobState.EXTRACTING,
        JobState.TRANSCRIBING,
        JobState.CHUNKING,
        JobState.SUMMARIZING,
        JobState.ARCHIVING,
        JobState.INDEXING,
        JobState.COMPLETED,
    ):
        first_job.transition(target)
    client.app.state.store.save_job(first_job)
    second_run = client.post(
        f"/api/v1/contents/{content['id']}/analysis-runs", json={"model": "test-model"}
    )
    assert second_run.status_code == 201
    second_job = client.app.state.store.get_job(second_run.json()["job"]["id"])
    for target in (
        JobState.ACQUIRING,
        JobState.EXTRACTING,
        JobState.TRANSCRIBING,
        JobState.CHUNKING,
        JobState.SUMMARIZING,
        JobState.ARCHIVING,
        JobState.INDEXING,
        JobState.COMPLETED,
    ):
        second_job.transition(target)
    client.app.state.store.save_job(second_job)

    archived = client.get("/api/v1/history", params={"archived_only": "true"})
    assert archived.status_code == 200
    assert [item["content"]["id"] for item in archived.json()] == [content["id"]]


def test_archived_history_paginates_after_content_deduplication(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    from app.domain.jobs import JobState

    content_ids = []
    for index in range(3):
        content = create_content(client, f"分页内容 {index}")
        content_ids.append(content["id"])
        job = client.app.state.store.list_jobs()[-1]
        for target in (
            JobState.ACQUIRING,
            JobState.EXTRACTING,
            JobState.TRANSCRIBING,
            JobState.CHUNKING,
            JobState.SUMMARIZING,
            JobState.ARCHIVING,
            JobState.INDEXING,
            JobState.COMPLETED,
        ):
            job.transition(target)
        client.app.state.store.save_job(job)

    first = client.get(
        "/api/v1/history",
        params={"archived_only": "true", "limit": 2, "offset": 0},
    )
    second = client.get(
        "/api/v1/history",
        params={"archived_only": "true", "limit": 2, "offset": 2},
    )
    assert first.status_code == second.status_code == 200
    assert len(first.json()) == 2
    assert len(second.json()) == 1
    assert set(item["content"]["id"] for item in first.json() + second.json()) == set(content_ids)



def test_xhs_access_urls_preserve_identity_and_refresh_existing_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_summary(monkeypatch)
    client = make_client(tmp_path)
    canonical = "https://www.xiaohongshu.com/explore/6ae481aa00000000060320a2"
    original = (
        "https://www.xiaohongshu.com/user/profile/user123/6ae481aa00000000060320a2"
        "?xsec_token=abc%3D&xsec_source=pc_collect"
    )
    endpoint = "/api/v1/imports/local"

    def submit(url: str) -> dict:
        response = client.post(endpoint, json={
            "xiaohongshu_source": {"url": url, "title": "A note", "text": "The original content."},
            "duplicate_action": "reuse",
        })
        assert response.status_code == 201, response.text
        return response.json()

    legacy = submit(canonical)
    content_id = legacy["content"]["id"]
    assert legacy["content"]["access_url"] is None
    refresh_endpoint = "/api/v1/imports/xiaohongshu/access-urls"
    unmatched = original.replace("060320a2", "060320a3")
    foreign = original.replace("www.xiaohongshu.com", "example.com")
    response = client.post(refresh_endpoint, json=[original, unmatched, foreign])
    assert response.json() == {"updated": 1}
    content = client.get(f"/api/v1/contents/{content_id}").json()
    assert content["access_url"] == original
    assert content["canonical_url"] == canonical
    assert client.post(refresh_endpoint, json=[canonical, original]).json() == {"updated": 0}

    refreshed = canonical + "?xsec_source=pc_collect&xsec_token=refreshed"
    reused = submit(refreshed)
    assert reused["content"]["id"] == content_id
    assert reused["job"]["id"] == legacy["job"]["id"]
    assert reused["content"]["access_url"] == refreshed
    assert submit(canonical)["content"]["access_url"] == refreshed
    created = submit(unmatched)
    assert created["content"]["id"] != content_id
    assert created["content"]["access_url"] == unmatched
