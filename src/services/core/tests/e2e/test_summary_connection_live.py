"""Opt-in probe of the running product's saved summary model."""

import os

import httpx
import pytest


@pytest.mark.e2e
@pytest.mark.skipif(
    os.getenv("PRODUCT_E2E_LIVE_SUMMARY") != "1",
    reason="Set PRODUCT_E2E_LIVE_SUMMARY=1 to make a real summary model request",
)
def test_product_saved_summary_model_connection() -> None:
    base_url = os.getenv("PRODUCT_E2E_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        pytest.fail("Set PRODUCT_E2E_BASE_URL to a running product with a saved summary model.")

    response = httpx.post(
        f"{base_url}/api/v1/settings/summary/test",
        json={},
        timeout=75.0,
        trust_env=False,
    )
    assert response.status_code == 200, (
        f"Summary model connection returned HTTP {response.status_code}. "
        "Check the running product's saved summary model and its Test Connection result."
    )
    assert response.json().get("ok") is True
