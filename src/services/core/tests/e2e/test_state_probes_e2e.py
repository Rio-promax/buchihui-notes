"""Deep stateful Playwright probes designed to uncover race conditions and recovery bugs."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect


pytestmark = pytest.mark.e2e


class _StrictRecorder:
    def __init__(self, page: Page) -> None:
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.server_errors: list[str] = []

        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)
        page.on("response", self._on_response)

    def _on_console(self, msg) -> None:
        if msg.type == "error":
            self.console_errors.append(msg.text)

    def _on_pageerror(self, err) -> None:
        self.page_errors.append(str(err))

    def _on_response(self, resp) -> None:
        if resp.status >= 500:
            self.server_errors.append(f"{resp.status} {resp.url}")

    def assert_clean(self) -> None:
        assert not self.page_errors, f"Uncaught page errors: {self.page_errors}"
        assert not self.console_errors, f"Console errors: {self.console_errors}"
        assert not self.server_errors, f"HTTP 5xx responses: {self.server_errors}"


def test_rapid_navigation_race_condition(page: Page, e2e_base_url: str) -> None:
    """Rapidly switch across all primary routes to catch async DOM race conditions."""

    recorder = _StrictRecorder(page)
    page.goto(e2e_base_url, wait_until="domcontentloaded")

    routes = ("intake", "tasks", "library", "ask", "settings")
    for _ in range(2):
        for route in routes:
            page.locator(f'nav.rail button.rail__item[data-route="{route}"]').click()

    page.locator('nav.rail button.rail__item[data-route="library"]').click()
    expect(page.locator('section.screen[data-screen="library"]')).to_be_visible()
    page.wait_for_timeout(400)
    recorder.assert_clean()


def test_ask_real_send_without_model_recovers_cleanly(page: Page, e2e_base_url: str) -> None:
    """Sending a real question without an LLM configured must fail gracefully without locking UI."""

    recorder = _StrictRecorder(page)
    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="ask"]').click()

    ask_input = page.locator("#ask-input")
    send_btn = page.locator('button[data-act="ask-send"]')
    stop_btn = page.locator('button[data-act="ask-stop"]')

    ask_input.fill("请总结当前知识库内容")
    send_btn.click()

    # Wait for request/stream attempt to settle and verify UI recovers cleanly
    expect(send_btn).to_be_enabled(timeout=10000)
    expect(stop_btn).to_be_hidden(timeout=10000)

    # User should still be able to edit and interact after failure
    ask_input.fill("恢复后的第二条输入")
    expect(ask_input).to_have_value("恢复后的第二条输入")

    recorder.assert_clean()


def test_library_group_create_and_filter_sync(page: Page, e2e_base_url: str) -> None:
    """Create a tag in management view, verify filter sync, and clean up."""

    recorder = _StrictRecorder(page)
    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="library"]').click()

    page.locator("#lib-more-btn").click()
    page.locator('button[data-act="lib-groups-open"]').click()
    expect(page.locator("#lib-groups-view")).to_be_visible()

    page.locator('button[data-act="lib-group-create"][data-kind="tag"]').click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.locator("#confirm-dialog-input").fill("E2E测试标签")
    page.locator("#confirm-dialog-submit").click()

    expect(page.locator("#lib-tag-list")).to_contain_text("E2E测试标签", timeout=5000)

    # Return to library browser and check the tag filter menu synced
    page.locator('button[data-act="lib-groups-back"]').click()
    expect(page.locator("#lib-browser-view")).to_be_visible()
    page.locator('button[data-act="lib-group-menu-toggle"][data-kind="tag"]').click()
    expect(page.locator("#lib-tag-filter-menu")).to_contain_text("E2E测试标签")

    # Clean up the created tag
    page.locator("#lib-more-btn").click()
    page.locator('button[data-act="lib-groups-open"]').click()
    tag_row = page.locator("#lib-tag-list .lib-group-row", has_text="E2E测试标签")
    tag_row.locator('button[data-act="lib-group-more"]').click()
    page.locator('#popmenu button[data-act="lib-group-delete"]').click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.locator("#confirm-dialog-submit").click()
    expect(tag_row).to_have_count(0)

    recorder.assert_clean()
