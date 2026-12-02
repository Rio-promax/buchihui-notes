from __future__ import annotations

import httpx
import pytest

from app.adapters.http_client import close_shared_http_client, set_shared_http_client


@pytest.fixture(autouse=True)
def _reset_shared_http_client():
    yield
    close_shared_http_client()


@pytest.fixture
def mock_http():
    """Install an httpx.MockTransport on the shared HTTP client for one test."""

    def _install(handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        set_shared_http_client(client)
        return client

    return _install
