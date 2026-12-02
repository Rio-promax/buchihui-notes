"""Tests for opt-in Sentry crash reporting and PII redaction."""

from __future__ import annotations

import builtins
import sys
from types import SimpleNamespace

from app.api import error_reporting


def test_install_sentry_reporting_disabled_without_dsn(monkeypatch):
    monkeypatch.delenv("PRODUCT_SENTRY_DSN", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert error_reporting.install_sentry_reporting() is False


def test_install_sentry_reporting_handles_missing_sdk(monkeypatch):
    monkeypatch.setenv("PRODUCT_SENTRY_DSN", "https://public@example.ingest.sentry.io/1")
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentry_sdk":
            raise ImportError("missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "sentry_sdk", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert error_reporting.install_sentry_reporting() is False


def test_install_sentry_reporting_initializes_with_safe_defaults(monkeypatch):
    captured: dict[str, object] = {}

    def fake_init(**kwargs):
        captured.update(kwargs)

    monkeypatch.setenv("PRODUCT_SENTRY_DSN", "https://public@example.ingest.sentry.io/42")
    monkeypatch.setenv("PRODUCT_SENTRY_ENV", "friend-beta")
    monkeypatch.setitem(sys.modules, "sentry_sdk", SimpleNamespace(init=fake_init))

    assert error_reporting.install_sentry_reporting() is True
    assert captured["dsn"] == "https://public@example.ingest.sentry.io/42"
    assert captured["environment"] == "friend-beta"
    assert captured["send_default_pii"] is False
    assert captured["traces_sample_rate"] == 0.0
    assert callable(captured["before_send"])


def test_sanitize_sentry_event_strips_pii_and_credentials():
    raw_event = {
        "user": {"id": "alice", "ip_address": "127.0.0.1"},
        "request": {
            "url": "http://127.0.0.1:8765/api?token=secret123",
            "headers": {"Authorization": "Bearer secret-jwt", "Cookie": "SESSDATA=abc"},
            "cookies": {"SESSDATA": "abc"},
            "data": {"prompt": "private user text"},
        },
        "message": "failed for api_key='sk-1234567890'",
        "exception": {
            "values": [
                {"type": "RuntimeError", "value": "Bearer super-secret-token at C:\\Users\\alice\\secret.db"}
            ]
        },
        "breadcrumbs": {
            "values": [{"message": "loading url=https://www.bilibili.com/video/BV1xx"}]
        },
    }

    cleaned = error_reporting._sanitize_sentry_event(raw_event, {})

    assert "user" not in cleaned
    assert "headers" not in cleaned["request"]
    assert "cookies" not in cleaned["request"]
    assert "data" not in cleaned["request"]
    assert "secret123" not in cleaned["request"]["url"]
    assert "sk-1234567890" not in cleaned["message"]
    exc_text = cleaned["exception"]["values"][0]["value"]
    assert "super-secret-token" not in exc_text
    assert "\\alice\\" not in exc_text
    assert "BV1xx" not in cleaned["breadcrumbs"]["values"][0]["message"]


def test_capture_sentry_client_event_forwards_only_errors(monkeypatch):
    messages: list[tuple[str, str]] = []

    class FakeScope:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def set_tag(self, _k, _v):
            pass

        def set_extra(self, _k, _v):
            pass

    fake_sdk = SimpleNamespace(
        is_initialized=lambda: True,
        new_scope=lambda: FakeScope(),
        capture_message=lambda msg, level="info": messages.append((level, msg)),
    )
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake_sdk)

    action_event = error_reporting.ClientDiagnosticEvent(
        kind="action",
        operation_id="a" * 32,
        page="library",
        action="refresh",
    )
    err_event = error_reporting.ClientDiagnosticEvent(
        kind="error",
        operation_id="b" * 32,
        page="intake",
        action="submit",
        error_type="TypeError",
        line=42,
        source="app.js",
    )

    error_reporting._capture_sentry_client_event(action_event)
    error_reporting._capture_sentry_client_event(err_event)

    assert len(messages) == 1
    assert messages[0][0] == "error"
    assert "intake/submit (TypeError)" in messages[0][1]


def test_capture_sentry_exception_attaches_error_ref(monkeypatch):
    captured: list[tuple[Exception, dict[str, str]]] = []
    tags: dict[str, str] = {}

    class FakeScope:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def set_tag(self, key, value):
            tags[key] = value

    fake_sdk = SimpleNamespace(
        is_initialized=lambda: True,
        new_scope=lambda: FakeScope(),
        capture_exception=lambda err: captured.append((err, dict(tags))),
    )
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake_sdk)

    err = RuntimeError("boom")
    error_reporting._capture_sentry_exception(err, error_ref="E-1201-ABCD1234", route="/api/v1/test")

    assert len(captured) == 1
    assert captured[0][0] is err
    assert captured[0][1] == {"error_ref": "E-1201-ABCD1234", "route": "/api/v1/test"}
