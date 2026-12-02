from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app.adapters.sources import bilibili
from app.adapters.sources.link import LinkImportError
from app.adapters.sources.prepared import PreparedSource
from app.api import main as main_mod
from app.api.main import create_app
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform, Transcript, TranscriptSegment


def _configure_summary(store: SQLiteStore) -> None:
    store.set_setting("summary_provider", "openai")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_api_key", "test-key")
    store.set_setting("summary_model", "gpt-4o-mini")


def test_r11_import_states_exclude_deleted_and_failed_and_preserve_bvid_logic(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'r11_states.db').as_posix()}")

    # Active queued job -> processing
    c_active = store.create_content(
        kind=ContentKind.VIDEO,
        title="处理中视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1active001",
        content_hash="h_active",
    )
    _, j_active = store.create_analysis_run(c_active.id, AnalysisSettings("test-model"))
    store.save_job(j_active)

    # Failed job -> failed (selectable, NOT processing)
    c_failed = store.create_content(
        kind=ContentKind.VIDEO,
        title="失败视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1failed001",
        content_hash="h_failed",
    )
    _, j_failed = store.create_analysis_run(c_failed.id, AnalysisSettings("test-model"))
    j_failed.state = JobState.FAILED
    store.save_job(j_failed)

    # Soft-deleted content -> new (selectable, NOT processing)
    c_deleted = store.create_content(
        kind=ContentKind.VIDEO,
        title="回收站视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1deleted01",
        content_hash="h_deleted",
    )
    store.soft_delete_content(c_deleted.id)

    states = store.get_content_import_states_by_urls([
        "https://www.bilibili.com/video/BV1active001",
        "https://www.bilibili.com/video/BV1failed001",
        "https://www.bilibili.com/video/BV1deleted01",
        "https://www.bilibili.com/video/BV1new000001",
    ])
    assert states["https://www.bilibili.com/video/BV1active001"]["duplicate_status"] == "processing"
    assert states["https://www.bilibili.com/video/BV1failed001"]["duplicate_status"] == "failed"
    assert states["https://www.bilibili.com/video/BV1deleted01"]["duplicate_status"] == "new"
    assert states["https://www.bilibili.com/video/BV1new000001"]["duplicate_status"] == "new"


def test_r11_watchlater_scan_stops_when_no_new_videos_and_buvid_wraps_network_error(tmp_path: Path, monkeypatch) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r11_scan.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    client = TestClient(app)

    calls = 0

    def fake_watchlater(*, page: int, cookie: str | None = None):
        nonlocal calls
        calls += 1
        video = SimpleNamespace(
            bvid="BV1watch0001",
            title="稍后再看视频",
            url="https://www.bilibili.com/video/BV1watch0001",
            duration_seconds=60,
            published_at=None,
            thumbnail_url=None,
            page_count=1,
        )
        # Simulate Bilibili ignoring page parameter and reporting total=10
        return [video], 10

    monkeypatch.setattr(main_mod, "enumerate_watchlater_videos", fake_watchlater)
    monkeypatch.setattr(main_mod, "CREATOR_SCAN_PAGE_INTERVAL_SECONDS", 0.0)

    start = client.post(
        "/api/v1/imports/bilibili/watchlater-scans",
        json={"url": "https://www.bilibili.com/watchlater/#/list"},
    )
    assert start.status_code == 202
    scan_id = start.json()["scan_id"]

    # Wait briefly for background scan thread to finish
    import time
    for _ in range(50):
        resp = client.get(f"/api/v1/imports/bilibili/watchlater-scans/{scan_id}")
        if resp.json()["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.02)
    assert resp.json()["status"] == "completed"
    # Page 1 adds 1 video, page 2 has 0 new videos -> stops in 2 calls instead of infinite loop
    assert calls == 2

    # Disconnect bilibili invalidates scan caches
    del_resp = client.delete("/api/v1/platform-connections/bilibili")
    assert del_resp.status_code == 204
    assert client.get(f"/api/v1/imports/bilibili/watchlater-scans/{scan_id}").status_code == 404

    # _buvid_cookies wraps network exceptions as LinkImportError
    monkeypatch.setattr(bilibili, "_buvid_cookie_cache", None)
    monkeypatch.setattr(bilibili, "_http_json", lambda *a, **kw: (_ for _ in ()).throw(URLError("offline")))
    with pytest.raises(LinkImportError):
        bilibili._buvid_cookies()


def test_r21_rename_folder_wildcards_and_restore_soft_deleted_reuse(tmp_path: Path, monkeypatch) -> None:
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'r21.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *args, **kwargs: None)
    client = TestClient(app)
    store = app.state.store
    _configure_summary(store)

    f1 = store.create_favorite_folder("a_b")
    f2 = store.create_favorite_folder("c")
    renamed = store.rename_favorite_folder(f2.id, "axb")
    assert renamed.name == "axb"

    # Soft-deleted duplicate in import_links reuse path must be restored
    deleted = store.create_content(
        kind=ContentKind.VIDEO,
        title="回收站视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1restore001",
        content_hash="h_restore",
    )
    store.soft_delete_content(deleted.id)

    monkeypatch.setattr(main_mod, "_preflight_link_connection", lambda *a, **kw: None)
    monkeypatch.setattr(main_mod, "_bilibili_cookie", lambda *a, **kw: None)
    monkeypatch.setattr(main_mod, "_asr_is_configured", lambda *a, **kw: True)
    monkeypatch.setattr(
        main_mod,
        "_prepare_link_sources",
        lambda **kw: [
            PreparedSource(
                kind=ContentKind.VIDEO,
                title="回收站视频",
                transcript=Transcript("zh", "subtitle", "test", (TranscriptSegment(0, 1, "文本"),)),
                content_hash="h_restore",
                source_path=None,
                source_url="https://www.bilibili.com/video/BV1restore001",
                acquisition_method="subtitle",
                platform=SourcePlatform.BILIBILI,
            )
        ],
    )
    synced: list[str] = []
    client.get("/api/v1/ask/catalog")
    monkeypatch.setattr(app.state.ask_index, "sync_latest", lambda cid: synced.append(cid))

    batch_resp = client.post(
        "/api/v1/imports/links",
        json={
            "urls": ["https://www.bilibili.com/video/BV1restore001"],
            "duplicate_action": "reuse",
        },
    )
    assert batch_resp.status_code in {200, 201}, batch_resp.text
    assert store.get_content(deleted.id).deleted_at is None
    assert synced == [deleted.id]
