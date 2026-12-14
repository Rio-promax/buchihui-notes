"""Playwright E2E visual invariants for dark mode (data-theme="night") and light mode coexistence."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


_WHITE_LEAK_JS = """() => {
  const leaks = [];
  const nodes = document.querySelectorAll(
    'body *:not(img):not(svg):not(path):not(circle):not(rect):not(polygon):not(use):not(.cover):not(.cover *)'
  );
  for (const el of nodes) {
    const r = el.getBoundingClientRect();
    if (r.width < 12 || r.height < 12) continue;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) continue;
    const m = /^rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/.exec(s.backgroundColor);
    if (!m) continue;
    const alpha = m[4] === undefined ? 1 : Number(m[4]);
    if (alpha < 0.4) continue;
    const avg = (Number(m[1]) + Number(m[2]) + Number(m[3])) / 3;
    if (avg > 215) {
      leaks.push({ tag: el.tagName, cls: String(el.className || ''), bg: s.backgroundColor });
    }
  }
  return leaks.slice(0, 10);
}"""


def _rgb_avg(rgb_str: str) -> float:
    nums = [int(x) for x in rgb_str.replace("rgba(", "").replace("rgb(", "").replace(")", "").split(",")[:3]]
    return sum(nums) / 3.0


def test_dark_mode_surfaces_zero_white_leaks_and_light_recovery(page: Page, e2e_base_url: str) -> None:
    page_errors: list[str] = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_init_script("localStorage.setItem('kb.theme', 'night'); localStorage.setItem('kb.uiSkin', 'default');")
    page.goto(e2e_base_url, wait_until="domcontentloaded")
    expect(page.locator("nav.rail")).to_be_visible()

    assert page.evaluate("() => document.documentElement.dataset.theme") == "night"
    assert page.evaluate("() => getComputedStyle(document.documentElement).colorScheme") == "dark"

    # Surface hierarchy: rail darker than body/stage
    rail_bg = page.evaluate("() => getComputedStyle(document.querySelector('.rail')).backgroundColor")
    body_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    assert _rgb_avg(rail_bg) < _rgb_avg(body_bg) < 40, f"Unexpected dark surface hierarchy: rail={rail_bg}, body={body_bg}"

    # Library cover + dropdown + intro + AI triage
    page.locator('nav.rail button.rail__item[data-route="library"]').click()
    expect(page.locator("#lib-browser-view")).to_be_visible()
    assert page.evaluate(_WHITE_LEAK_JS) == [], "White leak on library cover view"

    page.locator('[data-act="lib-group-menu-toggle"][data-kind="domain"]').click()
    expect(page.locator("#lib-domain-filter-menu")).to_be_visible()
    assert page.evaluate(_WHITE_LEAK_JS) == [], "White leak when domain filter dropdown is open"
    page.locator('[data-act="lib-group-menu-toggle"][data-kind="domain"]').click()

    page.locator('[data-act="lib-view-set"][data-arg="intro"]').click()
    assert page.evaluate(_WHITE_LEAK_JS) == [], "White leak on library intro view"
    page.locator('[data-act="lib-view-set"][data-arg="cover"]').click()

    page.locator('button[data-act="ai-triage-open"]').click()
    expect(page.locator("#ai-triage-view")).to_be_visible()
    assert page.evaluate(_WHITE_LEAK_JS) == [], "White leak on AI triage view"
    page.locator("#ai-triage-exit").click()

    # Intake, Tasks, Ask, Settings -> Appearance
    for route in ("intake", "tasks", "ask", "settings"):
        page.locator(f'nav.rail button.rail__item[data-route="{route}"]').click()
        expect(page.locator(f'section.screen[data-screen="{route}"]')).to_be_visible()
        assert page.evaluate(_WHITE_LEAK_JS) == [], f"White leak on screen={route}"

    page.locator('.set-nav__item[data-section="appearance"]').click()
    night_btn = page.locator('#set-pane button[data-act="ui-theme-set"][data-theme="night"]')
    light_btn = page.locator('#set-pane button[data-act="ui-theme-set"][data-theme="light"]')
    expect(night_btn).to_have_attribute("aria-pressed", "true")
    night_style = night_btn.evaluate("el => ({ bg: getComputedStyle(el).backgroundColor, color: getComputedStyle(el).color })")
    light_style = light_btn.evaluate("el => ({ bg: getComputedStyle(el).backgroundColor, color: getComputedStyle(el).color })")
    assert night_style != light_style, "Active dark mode button must be visually distinct from inactive light mode button"

    # Switch back to light mode cleanly
    light_btn.click()
    assert page.evaluate("() => document.documentElement.dataset.theme") == "light"
    light_body_bg = page.evaluate("() => getComputedStyle(document.body).backgroundColor")
    assert _rgb_avg(light_body_bg) > 220, f"Light mode background did not restore: {light_body_bg}"

    # Switch back to night and check mobile overflow
    night_btn.click()
    page.set_viewport_size({"width": 390, "height": 844})
    for route in ("intake", "tasks", "library", "ask", "settings"):
        page.locator(f'nav.rail button.rail__item[data-route="{route}"]').click()
        expect(page.locator(f'section.screen[data-screen="{route}"]')).to_be_visible()
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 2, f"Dark mode mobile overflow {overflow}px on route={route}"

    assert not page_errors, f"Uncaught page errors: {page_errors}"
