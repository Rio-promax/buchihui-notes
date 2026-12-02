import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient
from sqlalchemy import event

from app.adapters.sources import bilibili
from app.api import main as api_main
from app.api.main import create_app
from app.domain.models import ContentKind, SourcePlatform


def _wait_for_scan(client: TestClient, path: str, scan_id: str) -> dict:
    for _ in range(100):
        payload = client.get(f"{path}/{scan_id}").json()
        if payload["status"] in {"completed", "failed", "cancelled"}:
            return payload
        time.sleep(0.01)
    raise AssertionError(f"scan did not finish: {scan_id}")


def _count_content_selects(store) -> tuple[list[str], object]:
    statements = []

    def before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and "FROM content_items" in statement:
            statements.append(statement)

    event.listen(store.engine, "before_cursor_execute", before_cursor_execute)
    return statements, before_cursor_execute


def test_creator_scan_checks_duplicate_states_once_per_page(tmp_path, monkeypatch):
    monkeypatch.setattr(api_main, "CREATOR_SCAN_PAGE_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(
        api_main,
        "fetch_up_card",
        lambda mid, cookie=None: bilibili.UpCard(mid=mid, name="测试 UP 主", archive_count=3),
    )
    videos = [
        bilibili.SpaceVideo(f"BV{index}", f"视频{index}", f"https://www.bilibili.com/video/BV{index}")
        for index in range(1, 4)
    ]
    monkeypatch.setattr(api_main, "enumerate_space_videos", lambda *args, **kwargs: (videos, 3))
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    store = client.app.state.store
    existing = store.create_content(
        kind=ContentKind.VIDEO,
        title="已导入视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url=videos[0].url,
    )
    store.upsert_summary(existing.id, "已完成")
    statements, listener = _count_content_selects(store)

    accepted = client.post(
        "/api/v1/imports/bilibili/creator-scans",
        json={"url": "https://space.bilibili.com/17849059"},
    )
    payload = _wait_for_scan(
        client, "/api/v1/imports/bilibili/creator-scans", accepted.json()["scan_id"]
    )
    event.remove(store.engine, "before_cursor_execute", listener)

    assert accepted.status_code == 202
    assert payload["status"] == "completed"
    assert [candidate["duplicate_status"] for candidate in payload["candidates"]] == [
        "summarized",
        "new",
        "new",
    ]
    assert len(statements) == 1


def test_favorite_scan_checks_bvid_states_once_per_page(tmp_path, monkeypatch):
    videos = [
        bilibili.SpaceVideo(
            f"BV{index}", f"收藏视频{index}", f"https://www.bilibili.com/video/BV{index}", page_count=2
        )
        for index in range(1, 4)
    ]
    monkeypatch.setattr(
        api_main,
        "enumerate_favorite_videos",
        lambda favorite_id, page=1, cookie=None: (videos, len(videos), "测试收藏夹"),
    )
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    store = client.app.state.store
    statements, listener = _count_content_selects(store)

    accepted = client.post(
        "/api/v1/imports/bilibili/favorite-scans",
        json={"url": "https://space.bilibili.com/17849059/favlist?fid=123"},
    )
    payload = _wait_for_scan(
        client, "/api/v1/imports/bilibili/favorite-scans", accepted.json()["scan_id"]
    )
    event.remove(store.engine, "before_cursor_execute", listener)

    assert accepted.status_code == 202
    assert payload["status"] == "completed"
    assert [candidate["duplicate_status"] for candidate in payload["candidates"]] == ["new"] * 3
    assert all(candidate["page_count"] == 2 for candidate in payload["candidates"])
    assert len(statements) == 1


def test_watchlater_scan_checks_duplicate_states_once_per_page(tmp_path, monkeypatch):
    videos = [
        bilibili.SpaceVideo(f"BV{index}", f"稍后看{index}", f"https://www.bilibili.com/video/BV{index}")
        for index in range(1, 4)
    ]
    monkeypatch.setattr(
        api_main,
        "enumerate_watchlater_videos",
        lambda page=1, cookie=None: (videos, len(videos)),
    )
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    store = client.app.state.store
    statements, listener = _count_content_selects(store)

    accepted = client.post(
        "/api/v1/imports/bilibili/watchlater-scans",
        json={"url": "https://www.bilibili.com/watchlater"},
    )
    payload = _wait_for_scan(
        client, "/api/v1/imports/bilibili/watchlater-scans", accepted.json()["scan_id"]
    )
    event.remove(store.engine, "before_cursor_execute", listener)

    assert accepted.status_code == 202
    assert payload["status"] == "completed"
    assert [candidate["duplicate_status"] for candidate in payload["candidates"]] == ["new"] * 3
    assert len(statements) == 1


def test_favorite_scan_can_cancel_while_page_states_are_loaded(tmp_path, monkeypatch):
    video = bilibili.SpaceVideo("BV1", "收藏视频", "https://www.bilibili.com/video/BV1", page_count=1)
    monkeypatch.setattr(
        api_main,
        "enumerate_favorite_videos",
        lambda favorite_id, page=1, cookie=None: ([video], 1, "测试收藏夹"),
    )
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    store = client.app.state.store
    lookup_started = Event()
    continue_lookup = Event()
    result = {
        "duplicate_status": "new",
        "existing_content_id": None,
        "page_count": 1,
        "imported_page_count": 0,
        "part_statuses": [],
    }

    def batch_lookup(videos):
        lookup_started.set()
        assert continue_lookup.wait(2)
        return {"BV1": result}

    def single_lookup(bvid, page_count):
        lookup_started.set()
        assert continue_lookup.wait(2)
        return result

    store.get_bilibili_video_import_states = batch_lookup
    store.get_bilibili_video_import_state = single_lookup

    accepted = client.post(
        "/api/v1/imports/bilibili/favorite-scans",
        json={"url": "https://space.bilibili.com/17849059/favlist?fid=123"},
    )
    scan_id = accepted.json()["scan_id"]
    assert lookup_started.wait(1)

    with ThreadPoolExecutor(max_workers=1) as executor:
        cancel_future = executor.submit(
            client.delete, f"/api/v1/imports/bilibili/favorite-scans/{scan_id}"
        )
        time.sleep(0.05)
        cancelled_before_lookup_finished = cancel_future.done()
        continue_lookup.set()
        cancellation = cancel_future.result(timeout=1)

    payload = _wait_for_scan(
        client, "/api/v1/imports/bilibili/favorite-scans", scan_id
    )

    assert cancellation.status_code == 200
    assert cancelled_before_lookup_finished is True
    assert payload["status"] == "cancelled"
    assert payload["candidates"] == []


def test_disconnecting_bilibili_clears_favorite_account_cache(tmp_path, monkeypatch):
    cleared = []
    monkeypatch.setattr(
        api_main,
        "clear_favorite_account_mid_cache",
        lambda: cleared.append(True),
        raising=False,
    )
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))

    response = client.delete("/api/v1/platform-connections/bilibili")

    assert response.status_code == 204
    assert cleared == [True]
