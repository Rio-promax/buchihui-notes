"""Lightweight OpenAPI contract guard for core local API routes and schemas.

Ensures backend refactors do not silently drop core endpoints or rename
fields consumed by the native JS frontend (app/ui/app.js).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.api.main import create_local_app


@pytest.fixture()
def local_openapi_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    data_dir = tmp_path / "data"
    log_dir = tmp_path / "logs"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("PRODUCT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PRODUCT_LOG_DIR", str(log_dir))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(data_dir / 'openapi_contract.db').as_posix()}")
    monkeypatch.delenv("PRODUCT_SENTRY_DSN", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)

    app = create_local_app()
    return app.openapi()


def test_core_routes_exist_in_openapi(local_openapi_schema: dict) -> None:
    paths: dict = local_openapi_schema["paths"]

    required_routes: dict[str, set[str]] = {
        "/health": {"get"},
        "/api/v1/meta": {"get"},
        "/api/v1/environment/check": {"get"},
        "/api/v1/tasks/preflight": {"post"},
        # Intake
        "/api/v1/source-capabilities": {"get"},
        "/api/v1/imports/probe": {"post"},
        "/api/v1/imports/query": {"post"},
        # Tasks / Jobs
        "/api/v1/jobs": {"get"},
        "/api/v1/jobs/duplicate-check": {"post"},
        "/api/v1/jobs/{job_id}": {"get", "delete"},
        "/api/v1/jobs/{job_id}/pause": {"post"},
        "/api/v1/jobs/{job_id}/resume": {"post"},
        "/api/v1/jobs/{job_id}/cancel": {"post"},
        "/api/v1/jobs/{job_id}/retry": {"post"},
        "/api/v1/jobs/{job_id}/switch": {"post"},
        "/api/v1/jobs/{job_id}/priority": {"patch"},
        # Library / History / Contents
        "/api/v1/history": {"get"},
        "/api/v1/history/count": {"get"},
        "/api/v1/contents/{content_id}": {"get", "patch", "delete"},
        "/api/v1/contents/{content_id}/restore": {"post"},
        "/api/v1/trash": {"get"},
        "/api/v1/tags": {"get", "post"},
        # Ask
        "/api/v1/ask/settings": {"get", "put"},
        "/api/v1/ask/sessions": {"get", "post"},
        "/api/v1/ask/queries": {"post"},
        "/api/v1/ask/queries/{query_id}": {"get"},
        "/api/v1/ask/queries/{query_id}/cancel": {"post"},
        # Settings
        "/api/v1/settings": {"get"},
    }

    for route, methods in required_routes.items():
        assert route in paths, f"Missing required OpenAPI route: {route}"
        actual_methods = set(paths[route].keys())
        missing = methods - actual_methods
        assert not missing, f"Route {route} missing HTTP methods: {sorted(missing)}"


def test_core_schemas_preserve_key_fields(local_openapi_schema: dict) -> None:
    schemas: dict = local_openapi_schema["components"]["schemas"]

    required_fields: dict[str, set[str]] = {
        "HealthResponse": {"status", "service", "api_contract_version"},
        "TaskPreflightRequest": {"content_id", "kind", "asr_engine", "model"},
        "TaskPreflightResponse": {"ready", "checks", "estimate"},
        "LinkQueryResponse": {"query_id", "status", "items"},
        "LinkQueryItemResponse": {"item_id", "input_url", "status", "duplicate", "selectable"},
        "JobResponse": {
            "id",
            "type",
            "analysis_run_id",
            "state",
            "execution_state",
            "queue_state",
            "progress",
            "error_code",
            "error_message",
            "stage_results",
            "recovery_action",
            "content_id",
            "created_at",
        },
        "HistoryEntryResponse": {"content", "run", "job"},
        "ContentResponse": {"id", "kind", "title", "platform"},
        "AskQueryAcceptedResponse": {"session_id", "query_id", "status"},
        "SettingsResponse": {
            "archive_root",
            "default_model",
            "summary_configured",
            "asr_configured",
            "asr_engine",
        },
    }

    for schema_name, expected_props in required_fields.items():
        assert schema_name in schemas, f"Missing OpenAPI schema: {schema_name}"
        props = set(schemas[schema_name].get("properties", {}).keys())
        missing = expected_props - props
        assert not missing, f"Schema {schema_name} missing required fields: {sorted(missing)}"
