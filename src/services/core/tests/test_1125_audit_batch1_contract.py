"""11-25 代码审核第一批修复的回归测试（R1、R3、R4、R5、R6、R10、R14）。

R9（链接确认失败后保留原因并可重试）的接口级测试放在 test_link_import.py 旁，
复用那里的链接查询替身。
"""

from __future__ import annotations

import importlib
import io
import socket
import ssl
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from app.adapters.sources import bilibili, link
from app.adapters.sources.network_errors import is_transient_network_error
from app.api.main import create_app
from app.db.store import SQLiteStore
from app.knowledge import siliconflow_retrieval as cloud
from app.knowledge.ask_index import AskIndex
from app.knowledge.rag import RagService
from app.workflows.queue import LocalJobQueue
from fastapi.testclient import TestClient

PRODUCT_ROOT = Path(__file__).resolve().parents[4]


# R14 ---------------------------------------------------------------------


def test_r14_importing_main_does_not_build_the_local_app() -> None:
    module = importlib.import_module("app.api.main")

    assert not hasattr(module, "app"), "导入模块不能再在真实数据库上创建应用"
    assert callable(module.create_local_app)
    script = (PRODUCT_ROOT / "start-product.cmd").read_text(encoding="utf-8", errors="replace")
    assert "--factory app.api.main:create_local_app" in script


# R1 ----------------------------------------------------------------------


class _QueueStore:
    def __init__(self, job_ids: str) -> None:
        self.jobs = {
            job_id: SimpleNamespace(state="queued", queue_position=None) for job_id in job_ids
        }

    def get_job(self, job_id: str):
        try:
            return self.jobs[job_id]
        except KeyError:
            raise LookupError(job_id) from None

    def save_job(self, job) -> None:
        pass


def test_r1_queue_continues_after_running_job_row_is_deleted() -> None:
    store = _QueueStore("ABC")
    queue = LocalJobQueue(store)
    ran: list[str] = []

    def runner(job_id: str, _transcript) -> None:
        ran.append(job_id)
        if job_id == "A":
            queue.submit("B", None, runner)
            queue.submit("C", None, runner)
            del store.jobs["A"]  # 取消后立即删除 / 删除合集 / 彻底删除

    queue.submit("A", None, runner)

    assert ran == ["A", "B", "C"]
    assert queue.active_job_id() is None


def test_r1_queue_skips_waiting_job_whose_row_was_deleted() -> None:
    store = _QueueStore("ABC")
    queue = LocalJobQueue(store)
    ran: list[str] = []

    def runner(job_id: str, _transcript) -> None:
        ran.append(job_id)
        if job_id == "A":
            queue.submit("B", None, runner)
            queue.submit("C", None, runner)
            del store.jobs["B"]

    queue.submit("A", None, runner)

    assert ran == ["A", "C"]
    assert queue.active_job_id() is None


# R3 ----------------------------------------------------------------------


def test_r3_saved_siliconflow_key_reaches_the_reranker(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(cloud.API_KEY_ENV, raising=False)
    app = create_app("sqlite:///:memory:", tmp_path / "archives")
    with TestClient(app) as client:
        stale_service = object()
        app.state.rag_service = stale_service

        response = client.put(
            "/api/v1/settings",
            json={"ai_ask_siliconflow_api_key": "synthetic-test-key"},
        )

        assert response.status_code == 200
        assert app.state.rag_service is not stale_service, "只改 Key 时也要重建问答服务"
        assert client.get("/api/v1/ask/index/status").status_code == 200
        service = RagService(app.state.store, app.state.ask_index)
        assert isinstance(service.reranker, cloud.SiliconFlowRetrieval)


def test_r3_index_without_cloud_backend_has_no_reranker(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(cloud.API_KEY_ENV, raising=False)
    store = SQLiteStore("sqlite:///:memory:")

    assert RagService(store, AskIndex(store, tmp_path / "archive")).reranker is None


# R4 / R5 -----------------------------------------------------------------


def _service_with_query(tmp_path: Path):
    store = SQLiteStore("sqlite:///:memory:")
    service = RagService(store, AskIndex(store, tmp_path / "archive"))
    scope = {"kind": "all", "content_ids": [], "content_set_id": "SET_A", "source_versions": {}}
    session = service.rag_store.create_session("test", scope)
    query = service.rag_store.create_query(session["id"], "问题", scope)
    return store, service, query


def test_r4_rebuilding_the_service_keeps_running_queries(tmp_path: Path) -> None:
    store, service, query = _service_with_query(tmp_path)
    service.rag_store.update_query(query["id"], status="running")

    RagService(store, AskIndex(store, tmp_path / "archive"))  # 运行中重建（例如改总结模型）

    assert service.rag_store.get_query(query["id"])["status"] == "running"
    assert RagService.recover_interrupted_queries(store) == 1  # 真正启动时才恢复
    assert service.rag_store.get_query(query["id"])["status"] == "paused"


@pytest.mark.parametrize("failing_step", ["_changed_scope_source_ids", "_recent_history"])
def test_r5_preparation_failure_marks_query_failed(
    tmp_path: Path, monkeypatch, failing_step: str,
) -> None:
    _store, service, query = _service_with_query(tmp_path)

    def fail(*_args, **_kwargs):
        raise RuntimeError("preparation failed")

    if failing_step == "_recent_history":
        scope = {**query["scope"], "content_ids": ["sample-content"]}
        service.rag_store.update_query(query["id"], status="queued", scope=scope)
        monkeypatch.setattr(service, "_changed_scope_source_ids", lambda *_args: [])
    monkeypatch.setattr(service, failing_step, fail)

    service.run_query(query["id"])

    stored = service.rag_store.get_query(query["id"])
    assert stored["status"] == "failed"
    assert stored["trace"]["failed_stage"] == "P-PREPARE"


def test_r5_deleted_query_ends_quietly(tmp_path: Path) -> None:
    _store, service, _query = _service_with_query(tmp_path)

    service.run_query("missing-query-id")  # 不抛错，也没有可写入的状态


# R6 ----------------------------------------------------------------------


def test_r6_submit_without_retrieval_key_does_not_initialize_rag(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(cloud.API_KEY_ENV, raising=False)
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    with TestClient(app) as client:
        index_before = app.state.ask_index
        service_before = app.state.rag_service

        response = client.post("/api/v1/ask/queries", json={"question": "隔离测试问题"})

        assert response.status_code == 409
        assert "无法使用 AI 问答" in response.json()["detail"]
        assert app.state.ask_index is index_before
        assert app.state.rag_service is service_before
        assert app.state.ask_workers == set()


def test_r6_invalid_saved_key_ignores_environment_for_settings_index_and_submit(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv(cloud.API_KEY_ENV, "environment-only-test-key")
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    store = app.state.store
    raw_secret = "dpapi:not-a-usable-ask-secret"
    store.set_setting("ai_ask_siliconflow_api_key", raw_secret)
    client = TestClient(app)

    settings = client.get("/api/v1/settings")
    assert settings.status_code == 200
    assert settings.json()["ai_ask_cloud_configured"] is False
    assert settings.json()["ai_ask_cloud_key_status"] == "invalid"

    blocked_query = client.post("/api/v1/ask/queries", json={"question": "不可启动"})
    assert blocked_query.status_code == 409
    assert "无法使用 AI 问答" in blocked_query.json()["detail"]

    content = client.post(
        "/api/v1/contents",
        json={"kind": "video", "title": "损坏密钥时初始化索引", "platform": "local"},
    )
    assert content.status_code == 201
    deleted = client.delete(f"/api/v1/contents/{content.json()['id']}")
    assert deleted.status_code == 200
    assert app.state.ask_index.vector_configured is False
    assert app.state.ask_index.rerank_backend is None
    assert store.get_setting("ai_ask_siliconflow_api_key") == raw_secret


def test_r6_environment_key_is_shared_by_settings_index_submit_and_continue(
    tmp_path: Path, monkeypatch,
) -> None:
    from app.api import main as main_module

    monkeypatch.setenv(cloud.API_KEY_ENV, "environment-only-test-key")
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    thread_starts = []

    class RecordingThread:
        def __init__(self, *, target, **_kwargs):
            self.target = target

        def start(self):
            thread_starts.append(True)

    monkeypatch.setattr(main_module, "Thread", RecordingThread)
    with TestClient(app) as client:
        store = app.state.store
        store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
        store.set_setting("summary_model", "summary-test-model")
        store.set_setting("summary_api_key", "summary-test-key")

        settings = client.get("/api/v1/settings")
        assert settings.status_code == 200
        assert settings.json()["ai_ask_cloud_configured"] is True
        assert settings.json()["ai_ask_cloud_key_status"] == "configured"

        submitted = client.post("/api/v1/ask/queries", json={"question": "隔离测试问题"})
        assert submitted.status_code == 202
        index = app.state.ask_index
        service = app.state.rag_service
        assert index.vector_configured is True
        assert isinstance(index.rerank_backend, cloud.SiliconFlowRetrieval)
        assert isinstance(service.reranker, cloud.SiliconFlowRetrieval)

        env_only_service, query, resumed = _paused_rerank_service(lambda _query_id: None)
        app.state.rag_service = env_only_service
        continued = client.post(f"/api/v1/ask/queries/{query['id']}/continue")

    assert continued.status_code == 200, continued.text
    assert continued.json()["status"] == "queued"
    assert resumed == [query["id"]]
    assert thread_starts == [True, True]


def _paused_rerank_service(run_query):
    query = {
        "id": "query-transient-rerank",
        "session_id": "session-test",
        "status": "paused",
        "result": {"answer": "部分回答"},
        "trace": {"answer_rerank": {"status": "unavailable"}},
    }
    resumed = []

    class FakeRagStore:
        def resume_query(self, query_id):
            resumed.append(query_id)
            query["status"] = "queued"

        def get_query(self, query_id):
            assert query_id == query["id"]
            return dict(query)

    return SimpleNamespace(rag_store=FakeRagStore(), run_query=run_query), query, resumed


def test_r6_continue_with_invalid_saved_key_ignores_environment_fallback(
    tmp_path: Path, monkeypatch,
) -> None:
    from app.api import main as main_module

    monkeypatch.setenv(cloud.API_KEY_ENV, "environment-only-test-key")
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    raw_secret = "dpapi:not-a-usable-ask-secret"
    app.state.store.set_setting("ai_ask_siliconflow_api_key", raw_secret)
    service, query, resumed = _paused_rerank_service(lambda _query_id: None)
    app.state.rag_service = service
    thread_starts = []

    class RecordingThread:
        def __init__(self, *, target, **_kwargs):
            self.target = target

        def start(self):
            thread_starts.append(True)

    monkeypatch.setattr(main_module, "Thread", RecordingThread)
    with TestClient(app) as client:
        response = client.post(f"/api/v1/ask/queries/{query['id']}/continue")

    assert response.status_code == 409
    assert resumed == []
    assert thread_starts == []
    assert query["status"] == "paused"
    assert app.state.store.get_setting("ai_ask_siliconflow_api_key") == raw_secret


def test_r6_configured_key_allows_retry_after_transient_rerank_failure(
    tmp_path: Path, monkeypatch,
) -> None:
    from app.api import main as main_module

    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    app.state.store.set_setting("ai_ask_siliconflow_api_key", "synthetic-test-key")
    run_calls = []
    service, query, resumed = _paused_rerank_service(run_calls.append)
    app.state.rag_service = service

    class InlineThread:
        def __init__(self, *, target, **_kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(main_module, "Thread", InlineThread)
    with TestClient(app) as client:
        response = client.post(f"/api/v1/ask/queries/{query['id']}/continue")

    assert response.status_code == 200
    assert resumed == [query["id"]]
    assert run_calls == [query["id"]]
    assert response.json()["status"] == "queued"


def test_r6_failed_local_asr_check_leaves_archive_root_unchanged(
    tmp_path: Path, monkeypatch,
) -> None:
    from app.api import main as main_module

    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    client = TestClient(app)
    store = app.state.store
    before = app.state.archive_root
    monkeypatch.setattr(main_module, "local_asr_runtime_available", lambda _root=None: False)

    response = client.put(
        "/api/v1/settings",
        json={"archive_root": str(tmp_path / "new-archive"), "asr_engine": "local"},
    )

    assert response.status_code == 422
    assert "本地 ASR 组件" in response.json()["detail"]
    assert store.get_setting("archive_root") is None
    assert app.state.archive_root == before
    assert store.get_setting("asr_engine") is None


def test_r6_secret_protection_failure_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    from app.db import store as store_module
    from app.platforms.secrets import SecretStorageError

    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    client = TestClient(app)
    store = app.state.store
    before = app.state.archive_root

    def fail(_value: str, *, purpose: str) -> str:
        raise SecretStorageError(f"无法保护{purpose}")

    monkeypatch.setattr(store_module, "protect_secret", fail)
    response = client.put(
        "/api/v1/settings",
        json={
            "archive_root": str(tmp_path / "new-archive"),
            "asr_engine": "cloud",
            "asr_api_key": "synthetic-asr-key",
        },
    )

    assert response.status_code == 422
    assert store.get_setting("archive_root") is None
    assert store.get_setting("asr_engine") is None
    assert app.state.archive_root == before


# R10 ---------------------------------------------------------------------


class _Response(io.BytesIO):
    headers: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def _counting_transport(mock_http, error: BaseException | None = None, body: bytes = b""):
    import httpx

    calls: list[float | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.extensions.get("timeout", {}).get("read"))
        if error is not None:
            transport_err = httpx.ConnectError(str(error), request=request)
            transport_err.__cause__ = error
            raise transport_err
        return httpx.Response(200, content=body)

    mock_http(handler)
    return calls


@pytest.mark.parametrize("reason", [
    socket.gaierror(11001, "getaddrinfo failed"),
    ssl.SSLCertVerificationError("certificate verify failed"),
])
def test_r10_link_permanent_network_errors_are_not_retried(monkeypatch, mock_http, reason) -> None:
    calls = _counting_transport(mock_http, reason)
    monkeypatch.setattr(link.time, "sleep", lambda _seconds: None)

    with pytest.raises(link.LinkImportError, match="无法连接"):
        link.fetch_public_page("https://example.test/page")

    assert len(calls) == 1


def test_r10_link_connection_reset_is_retried(monkeypatch, mock_http) -> None:
    calls = _counting_transport(mock_http, ConnectionResetError())
    monkeypatch.setattr(link.time, "sleep", lambda _seconds: None)

    with pytest.raises(link.LinkImportError, match="无法连接"):
        link.fetch_public_page("https://example.test/page")

    assert len(calls) == link._TRANSIENT_RETRIES + 1


def test_r10_bilibili_format_error_is_not_retried(monkeypatch, mock_http) -> None:
    calls = _counting_transport(mock_http, body=b"not json")
    monkeypatch.setattr(bilibili.time, "sleep", lambda _seconds: None)

    with pytest.raises(URLError) as error:
        bilibili._http_json("https://api.bilibili.com/x/test")

    assert error.value.reason == "bilibili_response_format"
    assert len(calls) == 1


def test_r10_certificate_errors_are_not_transient() -> None:
    assert not is_transient_network_error(URLError(ssl.SSLCertVerificationError("bad cert")))
    assert is_transient_network_error(URLError(ConnectionResetError()))


# R9 ----------------------------------------------------------------------


def test_r9_link_confirmation_preserves_audio_and_item_for_retry(tmp_path, monkeypatch):
    from app.adapters.sources.prepared import PreparedSource
    from app.api import main
    from app.domain.models import ContentKind, SourcePlatform

    from .test_link_import import make_client, wait_for_link_query

    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"temporary audio")
    url = "https://example.test/video"
    source = PreparedSource(
        kind=ContentKind.VIDEO, title="video", transcript=None, content_hash="r9-video",
        source_path=None, source_url=url, acquisition_method="test",
        platform=SourcePlatform.WEB, audio_path=str(audio), audio_is_temp=True,
    )
    monkeypatch.setattr(main, "_prepare_link_sources", lambda **_kwargs: [source])
    # 查询阶段已经会检查 ASR（未配置时条目直接标为失败），所以确认阶段的 ASR
    # 失败只发生在"查询通过后 ASR 配置失效"的情况：查询时可用，确认前不可用。
    monkeypatch.setattr(main, "_asr_is_configured", lambda *_args, **_kwargs: True)
    client = make_client(tmp_path)
    monkeypatch.setattr(client.app.state.job_queue, "submit", lambda *_args, **_kwargs: None)
    query = client.post("/api/v1/imports/query", json={"urls": [url]})
    snapshot = wait_for_link_query(client, query)
    query_id = snapshot["query_id"]
    item_id = snapshot["items"][0]["item_id"]
    payload = {"query_id": query_id, "item_ids": [item_id]}
    assert snapshot["items"][0]["status"] == "ready"

    monkeypatch.setattr(main, "_asr_is_configured", lambda *_args, **_kwargs: False)
    first = client.post("/api/v1/imports/query/confirm", json=payload)
    assert first.status_code == 201
    assert "未配置 ASR" in first.json()["failed"][0]["reason"]
    remaining = client.get(f"/api/v1/imports/query/{query_id}")
    assert remaining.status_code == 200
    assert any(item["item_id"] == item_id for item in remaining.json()["items"])
    assert audio.exists()

    monkeypatch.setattr(main, "_asr_is_configured", lambda *_args, **_kwargs: True)
    retry = client.post("/api/v1/imports/query/confirm", json=payload)
    assert retry.status_code == 201
    assert len(retry.json()["accepted"]) == 1
    assert retry.json()["failed"] == []
