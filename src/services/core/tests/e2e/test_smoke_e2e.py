"""Browser smoke & state-machine tests covering primary product flows and invariants."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect


pytestmark = pytest.mark.e2e


class _ErrorRecorder:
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


def test_app_boots_and_navigates_all_primary_screens(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    expect(page.locator("nav.rail")).to_be_visible()

    for route in ("intake", "tasks", "library", "ask", "settings"):
        nav_btn = page.locator(f'nav.rail button.rail__item[data-route="{route}"]')
        expect(nav_btn).to_be_visible()
        nav_btn.click()
        screen = page.locator(f'section.screen[data-screen="{route}"]')
        expect(screen).to_be_visible()

    recorder.assert_clean()


def test_intake_tabs_invalid_url_and_clear_recovery(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="intake"]').click()

    # Switch between link and local tabs
    page.locator('button[data-intake-tab="local"]').click()
    expect(page.locator('[data-intake-panel="local"]')).to_be_visible()
    page.locator('button[data-intake-tab="link"]').click()
    expect(page.locator('[data-intake-panel="link"]')).to_be_visible()

    links_box = page.locator("#intake-links")
    links_box.fill("not-a-valid-url")
    page.locator('button[data-act="intake-query"]').click()
    expect(page.locator("#intake-count")).to_be_visible()
    expect(page.locator("#intake-preview")).to_be_visible()
    expect(page.locator("#intake-preview")).to_contain_text("请输入完整的 http 或 https 链接")

    page.locator('button[data-act="intake-clear"]').click()
    expect(links_box).to_have_value("")
    expect(page.locator("#intake-preview")).to_be_hidden()

    recorder.assert_clean()


def test_tasks_filters_and_edit_mode_recovery(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="tasks"]').click()
    expect(page.locator('section.screen[data-screen="tasks"]')).to_be_visible()

    for status in ("all", "running", "completed", "incomplete", "all"):
        tab = page.locator(f'button[data-job-filter="{status}"]')
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")

    page.locator("#jobs-refresh-btn").click()

    edit_btn = page.locator("#jobs-edit-btn")
    edit_btn.click()
    expect(edit_btn).to_have_text("退出编辑")
    expect(page.locator("#jobs-select-all")).to_be_visible()
    edit_btn.click()
    expect(edit_btn).to_have_text("编辑")
    expect(page.locator("#jobs-select-all")).to_be_hidden()

    recorder.assert_clean()


def test_library_subflows_groups_triage_and_trash(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="library"]').click()
    expect(page.locator("#lib-browser-view")).to_be_visible()

    # Filter panel toggle
    filter_btn = page.locator("#lib-filter-btn")
    filter_btn.click()
    expect(page.locator("#lib-filter-panel")).to_be_visible()
    filter_btn.click()
    expect(page.locator("#lib-filter-panel")).to_be_hidden()

    # Trash view -> back (opened from library more menu)
    page.locator("#lib-more-btn").click()
    page.locator('button[data-act="lib-trash"]').click()
    expect(page.locator('section.screen[data-screen="trash"]')).to_be_visible()
    page.locator('button[data-act="trash-back"]').click()
    expect(page.locator("#lib-browser-view")).to_be_visible()

    # Group management view -> back (opened from library more menu)
    page.locator("#lib-more-btn").click()
    page.locator('button[data-act="lib-groups-open"]').click()
    expect(page.locator("#lib-groups-view")).to_be_visible()
    page.locator('button[data-act="lib-groups-back"]').click()
    expect(page.locator("#lib-browser-view")).to_be_visible()

    # AI triage view -> switch modes -> exit back
    page.locator('button[data-act="ai-triage-open"]').click()
    expect(page.locator("#ai-triage-view")).to_be_visible()
    page.locator('button[data-ai-triage-mode="without-tag"]').click()
    page.locator('button[data-ai-triage-kind="domain"]').click()
    page.locator("#ai-triage-exit").click()
    expect(page.locator("#lib-browser-view")).to_be_visible()

    recorder.assert_clean()


def test_ask_scope_toggle_and_composer_guard(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="ask"]').click()
    expect(page.locator('section.screen[data-screen="ask"]')).to_be_visible()

    columns = page.locator("#ask-columns")
    page.locator('button[data-act="ask-collapse"]').click()
    expect(columns).to_have_attribute("data-ask-state", "collapsed")
    page.locator('button[data-act="ask-expand"]').click()
    expect(columns).to_have_attribute("data-ask-state", "expanded")

    for kind in ("domain", "tag", "purpose", "all"):
        page.locator(f'#ask-scope-kind button[data-scope-kind="{kind}"]').click()

    ask_input = page.locator("#ask-input")
    ask_input.fill("测试草稿")
    page.locator('button[data-act="ask-clear"]').click()
    expect(ask_input).to_have_value("")

    # Empty send should not crash or leave send button stuck disabled
    send_btn = page.locator('button[data-act="ask-send"]')
    send_btn.click()
    expect(send_btn).to_be_enabled()

    recorder.assert_clean()


def test_settings_sections_switch_cleanly(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    page.locator('nav.rail button.rail__item[data-route="settings"]').click()
    expect(page.locator('section.screen[data-screen="settings"]')).to_be_visible()

    for section in ("platform", "model", "storage", "appearance", "about"):
        btn = page.locator(f'.set-nav__item[data-section="{section}"]')
        expect(btn).to_be_visible()
        btn.click()
        expect(page.locator("#set-pane")).to_be_visible()

    recorder.assert_clean()


def test_setup_guide_routes_platform_speech_and_llm_accurately(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.goto(e2e_base_url, wait_until="domcontentloaded")
    expect(page.locator("#setup-guide")).to_be_visible()

    # Platform account -> settings platform section
    page.locator('#setup-guide button[data-act="setup-guide-go"][data-section="platform"]').click()
    expect(page.locator('section.screen[data-screen="settings"]')).to_be_visible()
    expect(page.locator('.set-nav__item[data-section="platform"]')).to_have_class(
        "set-nav__item is-current"
    )

    # Back to intake -> Speech model -> settings model/speech
    page.locator('nav.rail button.rail__item[data-route="intake"]').click()
    page.locator('#setup-guide button[data-act="setup-guide-go"][data-model-tab="speech"]').click()
    expect(page.locator('.set-nav__item[data-section="model"]')).to_have_class(
        "set-nav__item has-attention is-current"
    )
    expect(page.locator('#set-pane [role="tab"][data-model-tab="speech"]')).to_have_attribute(
        "aria-selected", "true"
    )

    recorder.assert_clean()


def test_mobile_viewport_has_no_horizontal_overflow(page: Page, e2e_base_url: str) -> None:
    recorder = _ErrorRecorder(page)

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(e2e_base_url, wait_until="domcontentloaded")

    for route in ("intake", "tasks", "library", "ask", "settings"):
        page.locator(f'nav.rail button.rail__item[data-route="{route}"]').click()
        expect(page.locator(f'section.screen[data-screen="{route}"]')).to_be_visible()
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - window.innerWidth"
        )
        assert overflow <= 2, f"Horizontal overflow {overflow}px detected on route={route}"

    recorder.assert_clean()
