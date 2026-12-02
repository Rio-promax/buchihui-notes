import logging
import re

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.error_reporting import install_client_diagnostics, install_error_reporting
from app.logging_config import configure_logging


def test_unexpected_error_returns_same_ref_in_body_headers_and_log(tmp_path) -> None:
    log_path = configure_logging(tmp_path)
    app = FastAPI()

    @app.get("/explode/{job_id}")
    def explode(job_id: str):
        raise RuntimeError("upstream api_key=sk-test-secret C:\\Users\\Jane Doe\\private.txt")

    install_error_reporting(app)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/explode/job-1")
    for handler in logging.getLogger().handlers:
        handler.flush()

    error_ref = response.json()["error_ref"]
    assert response.status_code == 500
    assert re.fullmatch(r"E-\d{4}-[A-F0-9]{8}", error_ref)
    assert response.json()["detail"] == "internal_error"
    assert response.headers["X-Error-Ref"] == error_ref
    assert response.headers["X-Request-Id"] == error_ref
    log_text = log_path.read_text(encoding="utf-8")
    assert error_ref in log_text
    assert "RuntimeError" in log_text
    assert "sk-test-secret" not in log_text
    assert "Jane Doe" not in log_text


def test_http_exception_response_stays_unchanged() -> None:
    app = FastAPI()

    @app.get("/expected-error")
    def expected_error():
        raise HTTPException(status_code=409, detail="known_conflict")

    install_error_reporting(app)
    response = TestClient(app).get("/expected-error")

    assert response.status_code == 409
    assert response.json() == {"detail": "known_conflict"}
    assert response.headers["X-Request-Id"].startswith("E-")
    assert "X-Error-Ref" not in response.headers


def test_request_log_links_operation_and_template_without_query_or_identifier(tmp_path):
    log_path = configure_logging(tmp_path)
    app = FastAPI()

    @app.get("/jobs/{job_id}")
    def read_job(job_id: str):
        return {"ok": True}

    install_error_reporting(app)
    response = TestClient(app).get(
        "/jobs/private-title?token=secret-query", headers={"X-Operation-Id": "a" * 32}
    )
    for handler in logging.getLogger().handlers:
        handler.flush()
    text = log_path.read_text(encoding="utf-8")
    assert response.status_code == 200
    assert "op=" + "a" * 32 in text
    assert "route=/jobs/{job_id}" in text
    assert "elapsed_ms=" in text
    assert response.headers["X-Request-Id"] in text
    assert "secret-query" not in text


def test_client_diagnostics_accepts_only_bounded_operational_fields(tmp_path):
    log_path = configure_logging(tmp_path)
    app = FastAPI()
    install_client_diagnostics(app)
    client = TestClient(app)
    event = {"kind": "action", "operation_id": "b" * 32, "page": "settings", "action": "save-settings"}
    assert client.post("/api/v1/diagnostics/events", json=event).status_code == 204
    assert client.post("/api/v1/diagnostics/events", json={**event, "body": "secret"}).status_code == 422
    assert client.post("/api/v1/diagnostics/events", json={**event, "action": "a\ninjected"}).status_code == 422
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert '"operation_id":"' + "b" * 32 in log_path.read_text(encoding="utf-8")


def test_create_app_and_local_wrapper_register_client_diagnostics_once(monkeypatch, tmp_path):
    from app.api import main

    app = main.create_app("sqlite:///:memory:")
    diagnostic_path = "/api/v1/diagnostics/events"
    assert sum(
        getattr(route, "path", None) == diagnostic_path
        and "POST" in getattr(route, "methods", set())
        for route in app.routes
    ) == 1

    monkeypatch.setattr(main, "configure_logging", lambda _path: tmp_path / "api.log")
    monkeypatch.setattr(main, "resolve_log_dir", lambda: tmp_path)
    monkeypatch.setattr(main, "create_app", lambda: app)
    monkeypatch.setattr(main, "install_access_control", lambda _app: None)
    monkeypatch.setattr(main, "install_error_reporting", lambda _app: None)
    local_app = main.create_local_app()

    diagnostic_routes = [
        route for route in local_app.routes
        if getattr(route, "path", None) == diagnostic_path
        and "POST" in getattr(route, "methods", set())
    ]
    assert len(diagnostic_routes) == 1
    event = {"kind": "action", "operation_id": "c" * 32, "page": "library", "action": "open-library"}
    assert TestClient(local_app).post(diagnostic_path, json=event).status_code == 204
