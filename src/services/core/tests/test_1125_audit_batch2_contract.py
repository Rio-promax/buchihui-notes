"""11-25 代码审核第二批的回归测试：R15 远程访问令牌与 Host/Origin 校验、R18。"""

from __future__ import annotations

from pathlib import Path

import pytest
from app.api import access
from app.api.access import ACCESS_COOKIE, host_allowed, install_access_control, origin_allowed
from app.api.main import create_app
from fastapi.testclient import TestClient

UI_DIRECTORY = Path(__file__).resolve().parents[1] / "app" / "ui"
LOCAL = "http://127.0.0.1:8765"
REMOTE = "http://192.168.1.20:8765"


@pytest.fixture
def served_app(tmp_path: Path, monkeypatch):
    from app.db import store as store_module

    # 与其他设置测试一致：用可逆的假保护替代 DPAPI/Fernet，测试与平台无关。
    monkeypatch.setattr(store_module, "protect_secret", lambda value, *, purpose: "dpapi:" + value)
    monkeypatch.setattr(
        store_module, "unprotect_secret", lambda value, *, purpose: value.removeprefix("dpapi:"),
    )
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    install_access_control(app, extra_hosts=frozenset())
    return app


def _local(app) -> TestClient:
    return TestClient(app, base_url=LOCAL, client=("127.0.0.1", 50000))


def _remote(app) -> TestClient:
    return TestClient(app, base_url=REMOTE, client=("192.168.1.30", 50000))


@pytest.mark.parametrize(("host", "allowed"), [
    ("127.0.0.1:8765", True),
    ("192.168.1.20:8765", True),
    ("[::1]:8765", True),
    ("localhost:8765", True),
    ("laptop-uh6820un:8765", True),
    ("laptop-uh6820un.local", True),
    ("laptop.tailnet-abc.ts.net:8765", True),
    ("evil.example:8765", False),
    ("127.0.0.1.evil.example", False),
    ("", False),
    (None, False),
])
def test_r15_host_allowlist(host, allowed) -> None:
    assert host_allowed(host) is allowed


def test_r15_extra_allowed_host() -> None:
    assert host_allowed("kb.example.com:443", frozenset({"kb.example.com"}))


@pytest.mark.parametrize(("origin", "allowed"), [
    (None, True),
    ("http://192.168.1.20:8765", True),
    ("null", False),
    ("http://evil.example", False),
    ("http://192.168.1.20:9999", False),
])
def test_r15_origin_must_be_same_host(origin, allowed) -> None:
    assert origin_allowed(origin, "192.168.1.20:8765") is allowed


def test_r15_loopback_needs_no_token(served_app) -> None:
    assert _local(served_app).get("/api/v1/settings").status_code == 200


def test_r15_remote_needs_token_and_session_cookie_works(served_app) -> None:
    remote = _remote(served_app)

    denied = remote.get("/api/v1/settings")
    assert denied.status_code == 401
    assert denied.json()["detail"] == "access_token_required"
    page = remote.get("/", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == access.ACCESS_PAGE
    assert remote.get(access.ACCESS_PAGE).status_code == 200

    assert remote.post("/api/v1/access/session", json={"token": "wrong"}).status_code == 401
    token = _local(served_app).get("/api/v1/access/token").json()["token"]
    opened = remote.post("/api/v1/access/session", json={"token": token})
    assert opened.status_code == 204
    cookie = opened.headers["set-cookie"].lower()
    assert ACCESS_COOKIE in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert token not in opened.headers["set-cookie"], "Cookie 只存令牌的 HMAC"
    assert remote.get("/api/v1/settings").status_code == 200


def test_r15_bearer_token_works(served_app) -> None:
    token = _local(served_app).get("/api/v1/access/token").json()["token"]
    response = _remote(served_app).get(
        "/api/v1/settings", headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200


def test_r15_token_management_is_local_only(served_app) -> None:
    token = _local(served_app).get("/api/v1/access/token").json()["token"]
    remote = _remote(served_app)
    headers = {"Authorization": f"Bearer {token}"}

    assert remote.get("/api/v1/access/token", headers=headers).status_code == 403
    assert remote.post("/api/v1/access/token/reset", headers=headers).status_code == 403
    assert remote.get("/api/v1/access/info", headers=headers).status_code == 403


def test_r15_reset_invalidates_old_token_and_cookie(served_app) -> None:
    local = _local(served_app)
    remote = _remote(served_app)
    old = local.get("/api/v1/access/token").json()["token"]
    assert remote.post("/api/v1/access/session", json={"token": old}).status_code == 204

    new = local.post("/api/v1/access/token/reset").json()["token"]

    assert new != old
    assert remote.get("/api/v1/settings").status_code == 401
    assert remote.get(
        "/api/v1/settings", headers={"Authorization": f"Bearer {old}"},
    ).status_code == 401
    assert remote.get(
        "/api/v1/settings", headers={"Authorization": f"Bearer {new}"},
    ).status_code == 200


def test_r15_token_survives_restart(tmp_path: Path, monkeypatch) -> None:
    from app.db import store as store_module

    monkeypatch.setattr(store_module, "protect_secret", lambda value, *, purpose: "dpapi:" + value)
    monkeypatch.setattr(
        store_module, "unprotect_secret", lambda value, *, purpose: value.removeprefix("dpapi:"),
    )
    database = f"sqlite:///{(tmp_path / 'knowledge.db').as_posix()}"
    first = create_app(database, tmp_path / "archive")
    install_access_control(first, extra_hosts=frozenset())
    token = _local(first).get("/api/v1/access/token").json()["token"]
    first.state.store.engine.dispose()

    second = create_app(database, tmp_path / "archive")
    install_access_control(second, extra_hosts=frozenset())

    assert _local(second).get("/api/v1/access/token").json()["token"] == token
    second.state.store.engine.dispose()


def test_r15_dns_rebinding_host_is_rejected_even_from_loopback(served_app) -> None:
    response = _local(served_app).get(
        "/api/v1/settings", headers={"Host": "evil.example:8765"},
    )
    assert response.status_code == 400


@pytest.mark.parametrize("origin", ["null", "http://evil.example"])
def test_r15_cross_origin_requests_are_rejected_even_from_loopback(served_app, origin) -> None:
    response = _local(served_app).put(
        "/api/v1/settings", json={"enable_ai_ask": True}, headers={"Origin": origin},
    )
    assert response.status_code == 403
    assert served_app.state.store.get_setting("enable_ai_ask") is None


def test_r15_cross_site_fetch_is_rejected(served_app) -> None:
    response = _local(served_app).get(
        "/api/v1/settings", headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403


def test_r15_same_origin_request_is_accepted(served_app) -> None:
    response = _local(served_app).get("/api/v1/settings", headers={"Origin": LOCAL})
    assert response.status_code == 200


def test_r15_qrcode_points_to_access_page(served_app) -> None:
    local = _local(served_app)

    response = local.get("/api/v1/access/qrcode", params={"host": "192.168.1.20"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert local.get("/api/v1/access/qrcode", params={"host": "evil.example"}).status_code == 422


def test_r15_create_app_no_longer_allows_null_origin(tmp_path: Path) -> None:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))

    preflight = client.options(
        "/api/v1/settings",
        headers={"Origin": "null", "Access-Control-Request-Method": "GET"},
    )

    assert "access-control-allow-origin" not in preflight.headers


def test_r18_unreplaced_contract_placeholder_counts_as_mismatch() -> None:
    script = (UI_DIRECTORY / "app.js").read_text(encoding="utf-8")

    assert 'CONTRACT.startsWith("__")' not in script
    assert "health.api_contract_version === CONTRACT" in script
