"""Browser regressions for the independent library cover and intro preferences."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import struct
import zlib

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _cover_png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))

    rows = (b"\0" + b"\x46\x86\x9f" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _seed_library(page: Page) -> None:
    now = datetime.now(timezone.utc)
    entries = []
    for index in range(40):
        content = {
            "id": f"fixture-{index}",
            "platform": "bilibili",
            "kind": "video",
            "title": f"样例 {index:02d} · 用于验证封面比例和中文标题换行的长标题",
            "introduction": f"隔离样例 {index:02d}",
            "created_at": (now - timedelta(hours=index)).isoformat(),
            "thumbnail_url": f"https://example.invalid/{index}.png",
            "duration_seconds": 312,
            "starred": index % 2 == 0,
            "tag_names": [f"完整分类用标签{number:02d}" for number in range(12)],
        }
        entry = {"content": content, "run": {}}
        if index in (38, 39):
            entry["job"] = {
                "collection_id": "fixture-collection",
                "collection_title": "隔离合集",
                "collection_total": 2,
            }
        entries.append(entry)
    page.route("**/api/v1/history?archived_only=true&**", lambda route: route.fulfill(json=entries))

    landscape, portrait = _cover_png(160, 90), _cover_png(90, 150)

    def thumbnail(route):
        index = int(route.request.url.split("/")[-2].removeprefix("fixture-"))
        if index == 2:
            route.fulfill(status=404)
            return
        route.fulfill(content_type="image/png", body=landscape if index % 2 == 0 else portrait)

    page.route("**/api/v1/contents/fixture-*/thumbnail", thumbnail)


def _go(page: Page, route: str) -> None:
    page.locator(f'nav.rail button[data-route="{route}"]').click()


def _choose_layout(page: Page, layout: str) -> None:
    _go(page, "settings")
    page.locator('.set-nav__item[data-section="appearance"]').click()
    button = page.locator(f'[data-act="lib-cover-layout-set"][data-layout="{layout}"]')
    button.press("Enter")
    expect(button).to_have_attribute("aria-pressed", "true")


def test_cover_preferences_search_zoom_and_collection(page: Page, e2e_base_url: str) -> None:
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1440, "height": 860})
    _seed_library(page)
    page.goto(e2e_base_url)
    _go(page, "library")
    grid = page.locator("#lib-grid")
    zoom = page.locator("#lib-cover-size")
    cover = page.locator('[data-act="lib-view-set"][data-arg="cover"]')
    intro = page.locator('[data-act="lib-view-set"][data-arg="intro"]')
    expect(grid.locator(".tile")).to_have_count(39)
    expect(grid).to_have_class(re.compile(r"\bis-adaptive-rows\b"))
    expect(zoom).to_be_hidden()
    intro.click()
    grid.evaluate("el => el.scrollTop = 500")
    _choose_layout(page, "masonry")
    assert page.evaluate("localStorage.getItem('kb.libCoverLayout')") == "masonry"
    assert page.evaluate("localStorage.getItem('kb.libView')") == "intro"
    _go(page, "library")
    expect(grid.locator(".intro-card")).to_have_count(39)
    expect(zoom).to_be_hidden()
    cover.click()
    expect(grid).to_have_class(re.compile(r"\bis-layout-masonry\b"))
    more = grid.locator(".library-cover-meta [data-act='lib-card-meta-more']").filter(visible=True).first
    expect(more).to_be_visible()
    more.click()
    expect(page.locator("#popmenu.is-card-meta")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#popmenu.is-card-meta")).to_be_hidden()
    assert grid.evaluate("el => el.scrollTop") == 0
    expect(zoom).to_be_visible()
    expect(zoom).to_have_value("254")
    first = grid.locator('[data-content-id="fixture-0"].tile')
    second = grid.locator('[data-content-id="fixture-1"].tile')
    expect(first.locator(".cover__img")).to_have_js_property("naturalWidth", 160)
    expect(second.locator(".cover__img")).to_have_js_property("naturalWidth", 90)
    first_image = first.locator(".cover")
    second_image = second.locator(".cover")
    page.wait_for_function("""() => {
        const height = (id) => document.querySelector(`#lib-grid .tile[data-content-id="${id}"] .cover`).getBoundingClientRect().height;
        return height("fixture-1") > height("fixture-0") * 1.8;
    }""")
    width_before_zoom = first_image.bounding_box()["width"]
    zoom.fill("326")
    expect(zoom).to_have_value("326")
    assert page.evaluate("localStorage.getItem('kb.libMasonryColWidth')") == "326"
    page.wait_for_function(
        """width => document.querySelector('#lib-grid .tile[data-content-id="fixture-0"] .cover').getBoundingClientRect().width > width""",
        arg=width_before_zoom,
    )
    assert second_image.bounding_box()["height"] > first_image.bounding_box()["height"]
    page.locator("#lib-edit-btn").click()
    expect(zoom).to_be_hidden()
    page.locator("#lib-edit-btn").click()
    expect(zoom).to_be_visible()
    search = page.locator("#lib-search")
    search.fill("样例 01")
    expect(grid.locator(".tile")).to_have_count(1)
    _choose_layout(page, "justified")
    _go(page, "library")
    expect(search).to_have_value("样例 01")
    expect(grid.locator(".tile")).to_have_count(1)
    expect(grid).to_have_class(re.compile(r"\bis-layout-justified\b"))
    expect(zoom).to_have_value("214")
    zoom.fill("170")
    search.clear()
    collection = grid.locator('[data-collection-id="fixture-collection"].tile')
    expect(collection).to_have_count(1)
    collection.click()
    expect(grid.locator(".tile")).to_have_count(2)
    expect(grid).to_have_class(re.compile(r"\bis-adaptive-rows\b"))
    expect(zoom).to_be_hidden()
    grid.locator('[data-act="lib-collection-back"]').click()
    expect(grid).to_have_class(re.compile(r"\bis-layout-justified\b"))
    page.reload()
    _go(page, "library")
    expect(zoom).to_have_value("170")
    _choose_layout(page, "masonry")
    _go(page, "library")
    expect(zoom).to_have_value("326")
    _choose_layout(page, "classic")
    _go(page, "library")
    expect(grid).to_have_class(re.compile(r"\bis-adaptive-rows\b"))
    expect(zoom).to_be_hidden()
    assert not errors
