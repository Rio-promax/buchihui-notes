from fastapi.testclient import TestClient

from app.api import main as api_main
from app.api.main import create_app


def test_settings_model_and_connection_probes_use_separate_short_timeouts(tmp_path, monkeypatch):
    summary_timeouts = []
    asr_timeouts = []

    class FakeSummary:
        def __init__(self, settings):
            summary_timeouts.append(settings.timeout_seconds)

        def list_models(self):
            return ["test-summary-model"]

        def test_connection(self):
            return None

    class FakeAsr:
        def __init__(self, settings):
            asr_timeouts.append(settings.timeout_seconds)

        def list_models(self):
            return ["test-asr-model"]

        def test_connection(self):
            return None

    monkeypatch.setattr(api_main, "OpenAICompatibleSummarizer", FakeSummary)
    monkeypatch.setattr(api_main, "OpenAICompatibleTranscriber", FakeAsr)
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))

    summary_models = client.post(
        "/api/v1/settings/summary/models",
        json={"summary_api_url": "https://summary.example.test/v1", "summary_api_key": "key"},
    )
    summary_test = client.post(
        "/api/v1/settings/summary/test",
        json={
            "summary_api_url": "https://summary.example.test/v1",
            "summary_api_key": "key",
            "summary_model": "test-summary-model",
        },
    )
    asr_models = client.post(
        "/api/v1/settings/asr/models",
        json={"asr_api_url": "https://asr.example.test/v1", "asr_api_key": "key"},
    )
    asr_test = client.post(
        "/api/v1/settings/asr/test",
        json={
            "asr_api_url": "https://asr.example.test/v1",
            "asr_api_key": "key",
            "asr_model": "test-asr-model",
        },
    )

    assert [summary_models.status_code, summary_test.status_code] == [200, 200]
    assert [asr_models.status_code, asr_test.status_code] == [200, 200]
    assert summary_timeouts == [15, 30]
    assert asr_timeouts == [15, 30]
