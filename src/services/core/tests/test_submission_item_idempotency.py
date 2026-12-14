from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.api.main import create_app
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform


def _client(tmp_path: Path, monkeypatch) -> tuple[TestClient, object]:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'submission.db').as_posix()}",
        archive_root=tmp_path / "archive",
        skills_root=tmp_path / "skills",
    )
    app.state.store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    app.state.store.set_setting("summary_model", "gpt-4o-mini")
    app.state.store.set_setting("summary_api_key", "test-key")
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *_args, **_kwargs: None)
    return TestClient(app), app


def _scan(app, scan_id: str, *candidate_ids: str) -> None:
    app.state.favorite_scans[scan_id] = {
        "scan_id": scan_id,
        "status": "completed",
        "candidates": [
            {
                "candidate_id": candidate_id,
                "url": f"https://www.bilibili.com/video/{candidate_id.removeprefix('video:')}",
                "title": candidate_id,
                "selectable": True,
                "duplicate_status": "new",
            }
            for candidate_id in candidate_ids
        ],
    }


def _request(scan_id: str, candidate_id: str, submission_item_id: str) -> dict[str, object]:
    return {
        "scan_id": scan_id,
        "candidate_ids": [candidate_id],
        "submission_item_id": submission_item_id,
        "summary_style": "general",
        "strength": "standard",
        "duplicate_action": "reuse",
    }


def test_scan_confirmation_replay_precedes_unselectable_candidate_check(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-unselectable"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text
    original_job_id = first.json()["accepted"][0]["job"]["id"]
    assert app.state.favorite_scans[scan_id]["candidates"][0]["selectable"] is False

    replay = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)

    assert replay.status_code == 201, replay.text
    assert replay.json()["accepted"][0]["job"]["id"] == original_job_id
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_replay_survives_expired_scan(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-expired"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)

    first = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request(scan_id, candidate_id, submission_item_id),
    )
    assert first.status_code == 201, first.text
    original_job_id = first.json()["accepted"][0]["job"]["id"]
    del app.state.favorite_scans[scan_id]

    replay = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request(scan_id, candidate_id, submission_item_id),
    )

    assert replay.status_code == 201, replay.text
    assert replay.json()["accepted"][0]["job"]["id"] == original_job_id
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_replay_survives_app_restart(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-after-restart"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text
    original_job_id = first.json()["accepted"][0]["job"]["id"]

    restarted_client, restarted_app = _client(tmp_path, monkeypatch)
    replay = restarted_client.post(
        "/api/v1/imports/bilibili/scans/confirm", json=request
    )

    assert replay.status_code == 201, replay.text
    assert replay.json()["accepted"][0]["job"]["id"] == original_job_id
    assert len(restarted_app.state.store.list_jobs()) == 1


def test_scan_confirmation_rejects_reusing_key_for_another_candidate(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    submission_item_id = str(uuid4())
    _scan(app, "scan-first", "video:BVfirst")
    _scan(app, "scan-second", "video:BVsecond")

    first = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request("scan-first", "video:BVfirst", submission_item_id),
    )
    assert first.status_code == 201, first.text

    mismatch = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request("scan-second", "video:BVsecond", submission_item_id),
    )

    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "submission_item_conflict"
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_rejects_reusing_key_with_different_duplicate_action(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-duplicate-action"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text

    mismatch = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json={**request, "duplicate_action": "regenerate"},
    )

    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "submission_item_conflict"
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_rejects_reusing_key_with_different_tags(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-tags"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text

    mismatch = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json={**request, "tag_ids": ["changed-tag"]},
    )

    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "submission_item_conflict"
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_replays_when_tag_set_order_and_duplicates_change(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    first_tag = app.state.store.create_tag("First tag")
    second_tag = app.state.store.create_tag("Second tag")
    scan_id = "scan-replay-normalized-tags"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = {
        **_request(scan_id, candidate_id, submission_item_id),
        "tag_ids": [first_tag.id, second_tag.id],
    }

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text
    original_job_id = first.json()["accepted"][0]["job"]["id"]

    replay = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json={**request, "tag_ids": [second_tag.id, first_tag.id, first_tag.id]},
    )

    assert replay.status_code == 201, replay.text
    assert replay.json()["accepted"][0]["job"]["id"] == original_job_id
    assert len(app.state.store.list_jobs()) == 1


def test_scan_confirmation_replays_persisted_skip_after_candidate_and_scan_expire(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-skipped-duplicate"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    canonical_url = "https://www.bilibili.com/video/BVstable"
    app.state.store.create_content(
        kind=ContentKind.VIDEO,
        title="Existing video",
        platform=SourcePlatform.BILIBILI,
        canonical_url=canonical_url,
        content_hash=hashlib.sha256(canonical_url.encode("utf-8")).hexdigest(),
    )
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text
    assert first.json()["accepted"] == []
    assert first.json()["skipped"] == [canonical_url]
    assert app.state.favorite_scans[scan_id]["candidates"][0]["selectable"] is False

    replay = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    del app.state.favorite_scans[scan_id]
    restarted_client, restarted_app = _client(tmp_path, monkeypatch)
    expired_replay = restarted_client.post(
        "/api/v1/imports/bilibili/scans/confirm", json=request
    )
    assert expired_replay.status_code == 201, expired_replay.text
    assert expired_replay.json() == first.json()
    assert len(restarted_app.state.store.list_jobs()) == 0

    mismatch = restarted_client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json={**request, "duplicate_action": "regenerate"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "submission_item_conflict"


def test_scan_confirmation_rejects_reusing_key_for_another_scan_context(
    tmp_path: Path, monkeypatch
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    submission_item_id = str(uuid4())
    candidate_id = "video:BVstable"
    _scan(app, "scan-context-first", candidate_id)
    _scan(app, "scan-context-second", candidate_id)

    first = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request("scan-context-first", candidate_id, submission_item_id),
    )
    assert first.status_code == 201, first.text

    mismatch = client.post(
        "/api/v1/imports/bilibili/scans/confirm",
        json=_request("scan-context-second", candidate_id, submission_item_id),
    )

    assert mismatch.status_code == 409
    assert mismatch.json()["detail"] == "submission_item_conflict"
    assert len(app.state.store.list_jobs()) == 1


@pytest.mark.parametrize("legacy_shape", ["before_action_fields", "before_scan_id"])
def test_scan_confirmation_replays_legacy_binding_for_unchanged_default_request(
    tmp_path: Path, monkeypatch, legacy_shape: str
) -> None:
    client, app = _client(tmp_path, monkeypatch)
    scan_id = f"scan-legacy-{legacy_shape}"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)
    first = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert first.status_code == 201, first.text

    job = app.state.store.get_job(first.json()["accepted"][0]["job"]["id"])
    legacy_binding = {
        "platform": "bilibili",
        "canonical_identity": "https://www.bilibili.com/video/BVstable",
        "settings": {
            "summary_style": "general",
            "strength": "standard",
            "extra_instruction": None,
            "vision_enabled": False,
        },
    }
    if legacy_shape == "before_scan_id":
        legacy_binding = {
            **legacy_binding,
            "duplicate_action": "reuse",
            "tag_ids": [],
        }
    job.metadata["submission_binding"] = legacy_binding
    app.state.store.save_job(job)

    replay = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
    assert replay.status_code == 201, replay.text
    assert (
        replay.json()["accepted"][0]["job"]["id"]
        == first.json()["accepted"][0]["job"]["id"]
    )

    for changed_request in (
        {**request, "duplicate_action": "regenerate"},
        {**request, "tag_ids": ["changed-tag"]},
    ):
        mismatch = client.post(
            "/api/v1/imports/bilibili/scans/confirm", json=changed_request
        )
        assert mismatch.status_code == 409
        assert mismatch.json()["detail"] == "submission_item_conflict"


def test_concurrent_scan_confirmation_with_same_key_creates_one_job(
    tmp_path: Path, monkeypatch
) -> None:
    _, app = _client(tmp_path, monkeypatch)
    scan_id = "scan-replay-concurrent"
    candidate_id = "video:BVstable"
    submission_item_id = str(uuid4())
    _scan(app, scan_id, candidate_id)
    request = _request(scan_id, candidate_id, submission_item_id)

    def submit() -> tuple[int, dict[str, object]]:
        with TestClient(app) as client:
            response = client.post("/api/v1/imports/bilibili/scans/confirm", json=request)
            return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _index: submit(), range(2)))

    assert [status for status, _payload in responses] == [201, 201]
    job_ids = {payload["accepted"][0]["job"]["id"] for _status, payload in responses}
    assert len(job_ids) == 1
    assert len(app.state.store.list_jobs()) == 1


def test_submission_item_key_is_unique_across_store_instances(
    tmp_path: Path, monkeypatch
) -> None:
    _, first_app = _client(tmp_path, monkeypatch)
    _, second_app = _client(tmp_path, monkeypatch)
    submission_item_id = str(uuid4())
    binding = {
        "binding_version": 2,
        "scan_id": "scan-store-key",
        "platform": "bilibili",
        "canonical_identity": "https://www.bilibili.com/video/BVstable",
        "duplicate_action": "reuse",
        "tag_ids": [],
        "settings": {
            "summary_style": "general",
            "strength": "standard",
            "extra_instruction": None,
            "vision_enabled": False,
        },
    }
    source_url = "https://www.bilibili.com/video/BVstable"
    content_ids = [
        app.state.store.create_content(
            kind=ContentKind.VIDEO,
            title="Stable video",
            platform=SourcePlatform.BILIBILI,
            canonical_url=source_url,
            content_hash=hashlib.sha256(source_url.encode("utf-8")).hexdigest(),
        ).id
        for app in (first_app, second_app)
    ]
    first_metadata = {
        "submission_item_id": submission_item_id,
        "submission_binding": binding,
        "submission_receipt": {"duplicate": False, "duplicate_content_id": None},
    }
    _run, first_job = first_app.state.store.create_analysis_run(
        content_ids[0],
        AnalysisSettings(model="test-model"),
        job_metadata=first_metadata,
        submission_item_id=submission_item_id,
        submission_binding=binding,
    )

    with pytest.raises(IntegrityError):
        second_app.state.store.create_analysis_run(
            content_ids[1],
            AnalysisSettings(model="test-model"),
            job_metadata=first_metadata,
            submission_item_id=submission_item_id,
            submission_binding=binding,
        )

    receipt = second_app.state.store.find_submission_item_receipt(submission_item_id)
    assert receipt is not None
    assert receipt["job_id"] == first_job.id
    assert len(first_app.state.store.list_jobs()) == 1
