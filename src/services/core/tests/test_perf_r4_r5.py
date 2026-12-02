from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.http_client import (
    close_shared_http_client,
    get_shared_http_client,
)
from app.adapters.sources import link
from app.adapters.summary.openai_compatible import (
    OpenAICompatibleSummarizer,
    SummaryProviderError,
    SummarySettings,
)


def test_r4_shared_http_client_singleton_and_close() -> None:
    close_shared_http_client()
    c1 = get_shared_http_client()
    c2 = get_shared_http_client()
    assert c1 is c2
    assert not c1.is_closed
    close_shared_http_client()
    assert c1.is_closed


def test_r4_link_redirect_ssrf_is_blocked(mock_http) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1/internal-secret"},
        )

    mock_http(handler)
    with pytest.raises(link.LinkImportError, match="不允许访问本地或内网地址"):
        link.fetch_public_page("https://example.test/public")


@pytest.mark.parametrize(
    ("api_mode", "api_url", "expected_key"),
    [
        ("chat_completions", "https://example.test/v1/chat/completions", "max_tokens"),
        ("responses", "https://example.test/v1/responses", "max_output_tokens"),
    ],
)
def test_r5_test_connection_limits_output_tokens(
    mock_http, api_mode: str, api_url: str, expected_key: str
) -> None:
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if api_mode == "responses":
            return httpx.Response(200, json={"output_text": "OK"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    mock_http(handler)
    summarizer = OpenAICompatibleSummarizer(
        SummarySettings(api_url=api_url, api_key="secret", model="m1", api_mode=api_mode)
    )
    summarizer.test_connection()

    assert len(seen_bodies) == 1
    assert seen_bodies[0][expected_key] == 16


def test_r5_test_connection_falls_back_on_unsupported_max_tokens(mock_http) -> None:
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if "max_tokens" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported parameter: max_tokens"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    mock_http(handler)
    summarizer = OpenAICompatibleSummarizer(
        SummarySettings(
            api_url="https://example.test/v1/chat/completions",
            api_key="secret",
            model="m1",
            api_mode="chat_completions",
        )
    )
    summarizer.test_connection()

    assert len(seen_bodies) == 2
    assert seen_bodies[0]["max_tokens"] == 16
    assert "max_tokens" not in seen_bodies[1]


def test_r5_test_connection_does_not_retry_on_401(mock_http) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json={"error": {"message": "Invalid API key"}})

    mock_http(handler)
    summarizer = OpenAICompatibleSummarizer(
        SummarySettings(
            api_url="https://example.test/v1/chat/completions",
            api_key="bad",
            model="m1",
        )
    )
    with pytest.raises(SummaryProviderError, match="HTTP 401"):
        summarizer.test_connection()
    assert calls == 1
