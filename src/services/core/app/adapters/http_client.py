"""Shared thread-safe HTTPX client with Keep-Alive connection pooling."""

from __future__ import annotations

import atexit
from threading import Lock

import httpx

_CLIENT_LOCK = Lock()
_SHARED_CLIENT: httpx.Client | None = None

_DEFAULT_LIMITS = httpx.Limits(
    max_connections=64,
    max_keepalive_connections=20,
    keepalive_expiry=30.0,
)


def get_shared_http_client() -> httpx.Client:
    """Return the process-wide thread-safe Keep-Alive httpx.Client."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            try:
                _SHARED_CLIENT = httpx.Client(
                    limits=_DEFAULT_LIMITS,
                    trust_env=True,
                    follow_redirects=False,
                )
            except ImportError:
                # Local SOCKS proxy env vars require optional `socksio`; fall back
                # cleanly instead of failing client construction when absent.
                _SHARED_CLIENT = httpx.Client(
                    limits=_DEFAULT_LIMITS,
                    trust_env=False,
                    follow_redirects=False,
                )
        return _SHARED_CLIENT


def set_shared_http_client(client: httpx.Client | None) -> httpx.Client | None:
    """Replace the shared client (primarily for tests) and return the previous one."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        previous = _SHARED_CLIENT
        _SHARED_CLIENT = client
        return previous


def close_shared_http_client() -> None:
    """Close and clear the shared httpx.Client if open."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        client = _SHARED_CLIENT
        _SHARED_CLIENT = None
    if client is not None and not client.is_closed:
        client.close()


atexit.register(close_shared_http_client)
