"""Network access policy for the locally served product (11-25 R15).

``start-product.cmd`` listens on 0.0.0.0 so phones and other computers can
reach the service over the LAN or Tailscale.  The policy here keeps that
reachable without leaving the knowledge base open to the network:

* Loopback callers (the desktop shell, the local browser) need no token.
* Every other caller must hold the access token, either as the HttpOnly
  session cookie issued by ``POST /api/v1/access/session`` or as
  ``Authorization: Bearer``.  Only ``/api/`` paths carry data, so pages under
  ``/ui`` stay readable and the access page itself can load.
* Host and Origin checks apply to everyone.  They stop DNS rebinding and
  cross-site requests, which would otherwise ride on the loopback exemption.

``create_app`` does not install this policy: tests build many apps through it
with in-memory databases.  The served entry ``create_local_app`` installs it.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
from threading import Lock
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.adapters.sources.bilibili import _render_qr_svg
from app.adapters.sources.link import LinkImportError

ACCESS_TOKEN_SETTING = "access_token"
ACCESS_TOKEN_PURPOSE = "远程访问令牌"
ACCESS_COOKIE = "kb_access"
ACCESS_COOKIE_MAX_AGE = 180 * 24 * 3600
ACCESS_PAGE = "/ui/access.html"
ALLOWED_HOSTS_ENV = "PRODUCT_ALLOWED_HOSTS"
_SESSION_PATH = "/api/v1/access/session"
_COOKIE_CONTEXT = b"kb-access-session-v1"


def _host_name(host: str) -> str | None:
    value = host.strip().lower()
    if not value:
        return None
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else None
    name, separator, port = value.rpartition(":")
    if separator and port.isdigit():
        return name or None
    return value


def host_allowed(host: str | None, extra_hosts: frozenset[str] = frozenset()) -> bool:
    """Accept names an internet site cannot point at this machine.

    DNS rebinding needs a public domain name.  IP literals, ``localhost``,
    single-label LAN names, ``*.local`` (mDNS) and ``*.ts.net`` (Tailscale
    MagicDNS) cannot be controlled that way; other names must be listed in
    ``PRODUCT_ALLOWED_HOSTS``.
    """

    name = _host_name(host or "")
    if name is None:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name == "localhost" or "." not in name:
        return True
    if name.endswith((".local", ".ts.net")):
        return True
    return name in extra_hosts


def origin_allowed(origin: str | None, host: str | None) -> bool:
    """A browser-sent Origin must be this service itself; ``null`` never is."""

    if origin is None:
        return True
    parts = urlsplit(origin)
    same_host = parts.netloc.lower() == (host or "").strip().lower()
    return parts.scheme in {"http", "https"} and same_host


def is_loopback(request: Request) -> bool:
    client = request.client
    if client is None:
        return False
    try:
        address = ipaddress.ip_address(client.host)
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def allowed_hosts_from_environment() -> frozenset[str]:
    raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
    return frozenset(item.strip().lower() for item in raw.split(",") if item.strip())


class AccessTokens:
    """The persisted access token; the session cookie only carries its HMAC."""

    def __init__(self, store) -> None:
        self._store = store
        self._lock = Lock()
        self._token: str | None = None

    def current(self) -> str:
        with self._lock:
            if self._token is None:
                token = self._store.get_secret_setting(
                    ACCESS_TOKEN_SETTING, purpose=ACCESS_TOKEN_PURPOSE,
                )
                if not token:
                    token = self._save(secrets.token_urlsafe(32))
                self._token = token
            return self._token

    def reset(self) -> str:
        with self._lock:
            self._token = self._save(secrets.token_urlsafe(32))
            return self._token

    def _save(self, token: str) -> str:
        self._store.set_secret_setting(ACCESS_TOKEN_SETTING, token, purpose=ACCESS_TOKEN_PURPOSE)
        return token

    def cookie_value(self) -> str:
        return hmac.new(self.current().encode(), _COOKIE_CONTEXT, hashlib.sha256).hexdigest()

    def matches(self, token: str) -> bool:
        return hmac.compare_digest(token.strip().encode(), self.current().encode())

    def accepts(self, request: Request) -> bool:
        scheme, _, credential = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and credential.strip() and self.matches(credential):
            return True
        cookie = request.cookies.get(ACCESS_COOKIE)
        return bool(cookie) and hmac.compare_digest(cookie.encode(), self.cookie_value().encode())


class AccessControlMiddleware:
    """Pure ASGI middleware so streaming and background tasks are untouched."""

    def __init__(self, app, *, tokens: AccessTokens, extra_hosts: frozenset[str]) -> None:
        self.app = app
        self.tokens = tokens
        self.extra_hosts = extra_hosts

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rejection = self._rejection(Request(scope))
        if rejection is None:
            await self.app(scope, receive, send)
        else:
            await rejection(scope, receive, send)

    def _rejection(self, request: Request) -> Response | None:
        host = request.headers.get("host")
        if not host_allowed(host, self.extra_hosts):
            return JSONResponse({"detail": "host_not_allowed"}, status_code=400)
        if not origin_allowed(request.headers.get("origin"), host):
            return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
        path = request.url.path
        is_api = path.startswith("/api/")
        if is_api and request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "cross_site_request"}, status_code=403)
        if is_loopback(request) or path == _SESSION_PATH:
            return None
        if is_api:
            if self.tokens.accepts(request):
                return None
            return JSONResponse({"detail": "access_token_required"}, status_code=401)
        if path == "/" and not self.tokens.accepts(request):
            return RedirectResponse(ACCESS_PAGE, status_code=303)
        return None


class AccessSessionRequest(BaseModel):
    token: str = Field(min_length=1, max_length=200)


def _local_addresses() -> list[str]:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        # A machine without a resolvable host name simply offers no address.
        return []
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if not ipaddress.ip_address(address).is_loopback and address not in addresses:
            addresses.append(address)
    return addresses


def install_access_control(app: FastAPI, *, extra_hosts: frozenset[str] | None = None) -> None:
    """Add the access policy and its token endpoints to a served app."""

    tokens = AccessTokens(app.state.store)
    allowed = allowed_hosts_from_environment() if extra_hosts is None else extra_hosts
    app.state.access_tokens = tokens

    def require_loopback(request: Request) -> None:
        if not is_loopback(request):
            raise HTTPException(status_code=403, detail="access_local_only")

    @app.post(_SESSION_PATH, status_code=204)
    def open_access_session(body: AccessSessionRequest) -> Response:
        if not tokens.matches(body.token):
            raise HTTPException(status_code=401, detail="access_token_invalid")
        response = Response(status_code=204)
        response.set_cookie(
            ACCESS_COOKIE,
            tokens.cookie_value(),
            max_age=ACCESS_COOKIE_MAX_AGE,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.get("/api/v1/access/info")
    def access_info(request: Request) -> dict[str, object]:
        require_loopback(request)
        if os.getenv("PRODUCT_PACKAGED") == "1":
            raise HTTPException(status_code=404, detail="access_settings_unavailable")
        return {"addresses": _local_addresses(), "port": request.url.port or 8765}

    @app.get("/api/v1/access/token")
    def access_token(request: Request) -> dict[str, str]:
        require_loopback(request)
        return {"token": tokens.current()}

    @app.post("/api/v1/access/token/reset")
    def reset_access_token(request: Request) -> dict[str, str]:
        require_loopback(request)
        return {"token": tokens.reset()}

    @app.get("/api/v1/access/qrcode")
    def access_qrcode(
        request: Request, host: str = Query(min_length=1, max_length=255),
    ) -> Response:
        require_loopback(request)
        name = _host_name(host)
        if name is None or not host_allowed(name, allowed):
            raise HTTPException(status_code=422, detail="host_not_allowed")
        url_host = f"[{name}]" if ":" in name else name
        port = request.url.port or 8765
        url = f"http://{url_host}:{port}{ACCESS_PAGE}#token={quote(tokens.current())}"
        try:
            svg = _render_qr_svg(url)
        except LinkImportError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    app.add_middleware(AccessControlMiddleware, tokens=tokens, extra_hosts=allowed)
