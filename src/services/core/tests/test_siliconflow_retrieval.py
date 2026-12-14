import json

import httpx
import pytest

from app.knowledge import siliconflow_retrieval as cloud


def test_cloud_embedding_and_rerank_contract(mock_http):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions.get("timeout", {}).get("read") == 60
        requests.append((str(request.url), json.loads(request.content), request.headers.get("Authorization")))
        if str(request.url).endswith("/embeddings"):
            payload = {
                "data": [
                    {"index": 1, "embedding": [0.0, 2.0] + [0.0] * (cloud.DIMENSION - 2)},
                    {"index": 0, "embedding": [2.0, 0.0] + [0.0] * (cloud.DIMENSION - 2)},
                ]
            }
        else:
            payload = {"results": [
                {"index": 1, "relevance_score": 0.9},
                {"index": 0, "relevance_score": 0.3},
            ]}
        return httpx.Response(200, json=payload)

    mock_http(handler)
    backend = cloud.SiliconFlowRetrieval("test-key")
    vectors = backend.embed_documents(["第一段", "第二段"])
    assert vectors[0][:2] == [1.0, 0.0]
    assert vectors[1][:2] == [0.0, 1.0]
    assert backend.rerank("提问", ["第一段", "第二段"]) == [(1, 0.9), (0, 0.3)]
    assert requests[0][1] == {
        "model": cloud.EMBEDDING_MODEL,
        "input": ["第一段", "第二段"],
        "dimensions": cloud.DIMENSION,
    }
    assert requests[1][1]["model"] == cloud.RERANK_MODEL
    assert all(auth == "Bearer test-key" for _, _, auth in requests)


def test_cloud_failure_does_not_expose_key(mock_http):
    mock_http(lambda _request: httpx.Response(401, json={"error": "unauthorized"}))
    with pytest.raises(cloud.AskEmbeddingUnavailableError) as error:
        cloud.SiliconFlowRetrieval("sensitive-test-key").embed_query("问题")
    assert "401" in str(error.value)
    assert "sensitive-test-key" not in str(error.value)


def test_cloud_key_is_saved_without_echo_and_selects_new_profile(tmp_path):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    app = create_app("sqlite:///:memory:", tmp_path / "archives")
    with TestClient(app) as client:
        response = client.put(
            "/api/v1/settings",
            json={"ai_ask_siliconflow_api_key": "synthetic-test-key"},
        )
        assert response.status_code == 200
        assert response.json()["ai_ask_cloud_configured"] is True
        assert "synthetic-test-key" not in response.text
        assert client.get("/api/v1/ask/index/status").status_code == 200
        assert app.state.ask_index.vector_profile_id is not None
        assert app.state.ask_index._embedding_backend.config["model_id"] == cloud.EMBEDDING_MODEL
