from fastapi.testclient import TestClient

from app.api.main import create_app


def _create_content(client: TestClient, title: str) -> str:
    created = client.post(
        "/api/v1/contents",
        json={"kind": "video", "title": title, "platform": "local"},
    )
    assert created.status_code == 201
    content_id = created.json()["id"]
    run = client.post(
        f"/api/v1/contents/{content_id}/analysis-runs",
        json={"model": "test"},
    )
    assert run.status_code == 201
    return content_id


def test_batch_delete_reports_each_outcome_and_continues_after_missing_content(tmp_path):
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    first_id = _create_content(client, "第一条")
    second_id = _create_content(client, "第二条")
    failed_id = _create_content(client, "第三条")
    store = client.app.state.store
    delete_content = store.soft_delete_content

    def fail_one_item(content_id):
        if content_id == failed_id:
            raise RuntimeError("D:/private/database-path")
        return delete_content(content_id)

    store.soft_delete_content = fail_one_item

    response = client.post(
        "/api/v1/contents/batch-delete",
        json={"ids": [first_id, "missing-content", failed_id, second_id]},
    )

    assert response.status_code == 200
    assert response.json() == {
        "succeeded": [first_id, second_id],
        "skipped": [],
        "failed": [
            {"id": "missing-content", "reason": "content_not_found"},
            {"id": failed_id, "reason": "delete_failed"},
        ],
    }
    assert client.app.state.store.get_content(first_id).deleted_at is not None
    assert client.app.state.store.get_content(second_id).deleted_at is not None
    trash = client.get("/api/v1/trash").json()
    assert {entry["content"]["id"] for entry in trash} == {first_id, second_id}


def test_batch_delete_enforces_the_two_hundred_id_limit(tmp_path):
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))

    response = client.post(
        "/api/v1/contents/batch-delete",
        json={"ids": [f"content-{index}" for index in range(201)]},
    )

    assert response.status_code == 422
