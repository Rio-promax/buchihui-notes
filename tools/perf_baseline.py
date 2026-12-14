from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import UTC, datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any


PRODUCT_DIR = Path(__file__).resolve().parents[1]
CORE_DIR = PRODUCT_DIR / "src" / "services" / "core"
DEFAULT_SIZES = (308, 1000, 3000)
SAMPLE_COUNT = 20
INTERACTIVE_ASSERTION_TIMEOUT_MS = 5000


def percentile(values: list[float], quantile: float) -> float:
    """Return a nearest-rank percentile (the S0 contract uses P95)."""
    if not values:
        raise ValueError("percentile requires at least one sample")
    if not 0 < quantile <= 1:
        raise ValueError("quantile must be in (0, 1]")
    ordered = sorted(float(value) for value in values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_ready(base_url: str, process: subprocess.Popen[Any], timeout_s: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"isolated API exited with code {process.returncode}")
        try:
            with urllib.request.urlopen(f"{base_url}/", timeout=2) as response:
                if response.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
        time.sleep(0.2)
    raise RuntimeError(f"isolated API startup timed out: {last_error}")


def _seed_database(database_url: str, data_dir: Path, size: int) -> dict[str, int]:
    sys.path.insert(0, str(CORE_DIR))
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from app.db.models import (
        AnalysisRunRow,
        ContentRow,
        ContentSummaryRow,
        JobRow,
        PlatformConnectionRow,
        RagSessionRow,
        SummaryVersionRow,
    )

    engine = create_engine(
        database_url,
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    now = datetime.now(UTC).replace(microsecond=0)
    archive_root = data_dir / "archives"
    archive_root.mkdir(parents=True, exist_ok=True)
    content_ids = [f"perf-content-{index:05d}" for index in range(size)]
    long_markdown = (
        "# 性能基线正文\n\n"
        + "## 主题与结论\n\n该段用于验证正文加载、目录生成和摘要版本归属。\n\n"
        + "### 关键关系\n\n内容之间的上下游关系、决策依据和可复用步骤。\n\n"
        + "## 执行步骤\n\n"
        + "\n\n".join(f"### 阶段 {index}\n\n这是第 {index} 个合成正文段落。" for index in range(1, 9))
    )
    content_rows = []
    run_rows = []
    job_rows = []
    summary_rows = []
    version_rows = []
    active_ids = set(content_ids[:20])
    collection_start = max(0, size - 100)
    collection_ids = set(content_ids[collection_start:collection_start + 8])

    for index, content_id in enumerate(content_ids):
        created = now - timedelta(minutes=size - index)
        title = f"性能基线内容 {index + 1:05d}"
        archive_path = archive_root / content_id
        archive_path.mkdir(parents=True, exist_ok=True)
        markdown = long_markdown if index in {30, 31} else (
            f"# {title}\n\n## 关键结论\n\n合成内容 {index + 1} 的摘要和复用方法。"
        )
        record = {
            "content_id": content_id,
            "title": title,
            "summary_markdown": markdown,
            "chapters": [
                {"title": f"阶段 {chapter}", "start_seconds": chapter * 30, "end_seconds": (chapter + 1) * 30}
                for chapter in range(1, 9)
            ] if index in {30, 31} else [],
            "source_contents": [],
        }
        (archive_path / "index.md").write_text(markdown, encoding="utf-8")
        (archive_path / "record.json").write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8"
        )
        content_rows.append(ContentRow(
            id=content_id,
            kind="video",
            title=title,
            platform="web",
            canonical_url=f"https://example.invalid/perf/{index + 1}",
            access_url=f"https://example.invalid/perf/{index + 1}",
            thumbnail_url=None,
            author="性能基准样本",
            language="zh",
            duration_seconds=480,
            content_hash=f"perf-hash-{index:05d}",
            published_at=created,
            acquired_at=created,
            acquisition_method="perf_baseline",
            category="未分类",
            favorite=False,
            introduction=f"用于测量知识库交互的合成简介 {index + 1}。",
            created_at=created,
            updated_at=created,
        ))
        run_id = f"perf-run-{index:05d}"
        job_id = f"perf-job-{index:05d}"
        run_rows.append(AnalysisRunRow(
            id=run_id,
            content_id=content_id,
            status="completed",
            settings_snapshot={"summary_style": "neutral", "strength": "standard"},
            prompt_version="perf-baseline-v1",
            created_at=created,
            updated_at=created,
        ))
        metadata: dict[str, Any] = {
            "archive_path": str(archive_path),
            "source_url": f"https://example.invalid/perf/{index + 1}",
            "summary_preview": markdown[:180],
        }
        if content_id in collection_ids:
            metadata.update({
                "season_id": "perf-collection-01",
                "collection_title": "性能基线合集",
                "collection_total": 8,
            })
        job_rows.append(JobRow(
            id=job_id,
            analysis_run_id=run_id,
            type="analyze",
            state="completed",
            attempt=1,
            progress=100,
            checkpoint="indexed",
            metadata_json=metadata,
            created_at=created,
            started_at=created,
            completed_at=created,
            updated_at=created,
        ))
        summary_rows.append(ContentSummaryRow(
            content_id=content_id,
            summary_text=markdown,
            transcript_text=None,
            source_note=None,
            updated_at=created,
        ))
        if index in {30, 31}:
            for version_number in range(1, 4):
                version_markdown = markdown.replace(
                    "# 性能基线正文", f"# 性能基线正文 v{version_number}"
                )
                version_rows.append(SummaryVersionRow(
                    id=f"perf-version-{index:05d}-{version_number}",
                    content_id=content_id,
                    version_number=version_number,
                    parent_version_id=(
                        f"perf-version-{index:05d}-{version_number - 1}"
                        if version_number > 1 else None
                    ),
                    origin="original" if version_number == 1 else "edited",
                    template="standard",
                    chapter_title=None,
                    source_start_seconds=None,
                    source_end_seconds=None,
                    markdown=version_markdown,
                    summary_strength="standard",
                    summary_style="neutral",
                    material_level="M1",
                    source_version="perf-baseline-v1",
                    source_scope={"kind": "full"},
                    processed_source_refs=[],
                    expected_source_refs=[],
                    provider="local-stub",
                    model="perf-baseline",
                    prompt_version="perf-baseline-v1",
                    created_at=created + timedelta(seconds=version_number),
                ))

    scope = {
        "kind": "all",
        "material_scope": "full",
        "content_ids": [],
        "tag_ids": [],
        "favorite_folder_ids": [],
        "untagged": False,
    }
    sessions = [RagSessionRow(
        id=f"perf-ask-{index:03d}",
        title=f"性能基线问答 {index + 1:02d}",
        scope=scope,
        created_at=now - timedelta(minutes=index + 1),
        updated_at=now - timedelta(minutes=index),
    ) for index in range(30)]

    with Session(engine) as session, session.begin():
        session.add(PlatformConnectionRow(
            platform="bilibili",
            status="CONNECTED",
            auth_type="cookie",
            account_label="isolated synthetic account",
            browser=None,
            browser_profile=None,
            login_url=None,
            last_checked_at=now,
            last_connected_at=now,
            message="synthetic state for mocked scan endpoints",
            updated_at=now,
        ))
        session.add_all(content_rows)
        session.flush()
        session.add_all(run_rows)
        session.flush()
        session.add_all(job_rows)
        session.add_all(summary_rows)
        session.add_all(version_rows)
        session.add_all(sessions)

        # Keep active rows leased to this synthetic worker so the local queue
        # runner cannot process them while the benchmark is reading the UI.
        for index, content_id in enumerate(content_ids[:20]):
            active_run_id = f"perf-active-run-{index:03d}"
            session.add(AnalysisRunRow(
                id=active_run_id,
                content_id=content_id,
                status="running",
                settings_snapshot={"summary_style": "neutral", "strength": "standard"},
                prompt_version="perf-baseline-v1",
                created_at=now + timedelta(seconds=index + 1),
                updated_at=now + timedelta(seconds=index + 1),
            ))
            session.add(JobRow(
                id=f"perf-active-job-{index:03d}",
                analysis_run_id=active_run_id,
                type="analyze",
                state="summarizing",
                attempt=1,
                progress=55,
                checkpoint="summarizing",
                worker_id="perf-baseline",
                lease_until=now + timedelta(days=1),
                metadata_json={"source_url": f"https://example.invalid/active/{index}"},
                created_at=now + timedelta(seconds=index + 1),
                started_at=now + timedelta(seconds=index + 1),
                updated_at=now + timedelta(seconds=index + 1),
            ))

        # Add the specified 200 historical task rows as older completed runs.
        for index in range(min(200, size)):
            content_id = content_ids[index]
            run_id = f"perf-history-run-{index:03d}"
            created = now - timedelta(days=2, seconds=index)
            session.add(AnalysisRunRow(
                id=run_id,
                content_id=content_id,
                status="completed",
                settings_snapshot={"summary_style": "neutral", "strength": "standard"},
                prompt_version="perf-baseline-v1",
                created_at=created,
                updated_at=created,
            ))
            session.add(JobRow(
                id=f"perf-history-job-{index:03d}",
                analysis_run_id=run_id,
                type="analyze",
                state="completed",
                attempt=1,
                progress=100,
                checkpoint="indexed",
                metadata_json={"summary_preview": "历史合成任务"},
                created_at=created,
                started_at=created,
                completed_at=created,
                updated_at=created,
            ))
    with Session(engine) as session:
        counts = {
            "content_items": int(session.scalar(select(func.count()).select_from(ContentRow)) or 0),
            "active_jobs": int(session.scalar(select(func.count()).select_from(JobRow).where(
                JobRow.worker_id == "perf-baseline"
            )) or 0),
            "historical_seed_jobs": int(session.scalar(select(func.count()).select_from(JobRow).where(
                JobRow.id.like("perf-history-job-%")
            )) or 0),
            "ask_sessions": int(session.scalar(select(func.count()).select_from(RagSessionRow)) or 0),
            "collection_members": len(collection_ids),
        }
    engine.dispose()
    if counts != {
        "content_items": size,
        "active_jobs": 20,
        "historical_seed_jobs": min(200, size),
        "ask_sessions": 30,
        "collection_members": 8,
    }:
        raise RuntimeError(f"synthetic dataset verification failed: {counts}")
    return counts


def _browser_init_script() -> str:
    return r"""
    (() => {
      const state = window.__perfBaseline = { fetches: [], longTasks: [], shifts: [] };
      const originalFetch = window.fetch.bind(window);
      window.fetch = async (...args) => {
        const item = { start: performance.now(), end: null, url: String(args[0] || "") };
        state.fetches.push(item);
        try {
          const response = await originalFetch(...args);
          item.status = response.status;
          item.ok = response.ok;
          return response;
        } catch (error) {
          item.error = String(error);
          throw error;
        }
        finally { item.end = performance.now(); }
      };
      try {
        new PerformanceObserver((list) => state.longTasks.push(...list.getEntries()))
          .observe({ type: "longtask", buffered: true });
      } catch (_) {}
      try {
        new PerformanceObserver((list) => state.shifts.push(...list.getEntries()))
          .observe({ type: "layout-shift", buffered: true });
      } catch (_) {}
      state.begin = () => {
        state.sample = {
          start: performance.now(),
          fetchIndex: state.fetches.length,
          longIndex: state.longTasks.length,
          shiftIndex: state.shifts.length,
          paint: null,
        };
      };
      state.markPaint = async () => {
        await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        state.sample.paint = performance.now();
      };
      state.finish = () => {
        const sample = state.sample;
        const end = performance.now();
        const apiMs = state.fetches.slice(sample.fetchIndex)
          .filter((item) => item.url.includes("/api/"))
          .reduce((sum, item) => sum + Math.max(0, Math.min(item.end || end, end) - Math.max(item.start, sample.start)), 0);
        return {
          click_to_paint_ms: sample.paint == null ? null : sample.paint - sample.start,
          click_to_interactive_ms: end - sample.start,
          api_ms: apiMs,
          render_ms: sample.paint == null ? null : Math.max(0, end - sample.paint),
          long_task_count: state.longTasks.slice(sample.longIndex)
            .filter((entry) => entry.duration > 50).length,
          cls_score: state.shifts.slice(sample.shiftIndex)
            .filter((entry) => !entry.hadRecentInput)
            .reduce((sum, entry) => sum + entry.value, 0),
        };
      };
    })();
    """


def _screen_ready(page: Any, route: str) -> None:
    page.locator(f'section.screen[data-screen="{route}"]').wait_for(state="visible", timeout=20000)
    page.locator(f'.rail__item[data-route="{route}"]').wait_for(state="visible", timeout=20000)


def _reset_page(page: Any, base_url: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
    page.locator("nav.rail").wait_for(state="visible", timeout=20000)
    _screen_ready(page, "intake")


def _measure(
    page: Any,
    action: Any,
    paint_condition: str,
    interactive_condition: str,
    after_paint: Any | None = None,
) -> dict[str, Any]:
    page.evaluate("window.__perfBaseline.begin()")
    action()
    page.wait_for_function(paint_condition, timeout=20000)
    page.evaluate("window.__perfBaseline.markPaint()")
    if after_paint is not None:
        after_paint()
    diagnostics = None
    try:
        page.wait_for_function(interactive_condition, timeout=INTERACTIVE_ASSERTION_TIMEOUT_MS)
    except Exception:
        diagnostics = page.evaluate("""() => ({
          url: location.href,
          route: document.querySelector('section.screen:not([hidden])')?.dataset.screen,
          jobs_total: document.querySelector('#jobs-total')?.textContent,
          jobs_rows: document.querySelector('#jobs-list')?.children.length,
          library_count: document.querySelector('#lib-count')?.textContent,
          library_tiles: document.querySelectorAll('#lib-grid .tile').length,
          collection_tiles: document.querySelectorAll('#lib-grid [data-collection-id]').length,
          outline_items: document.querySelectorAll('#doc-outline .outline-item').length,
          doc_title: document.querySelector('#doc-title')?.textContent,
          doc_version: document.querySelector('.version')?.innerText,
          doc_article_start: document.querySelector('#doc-article')?.innerText.slice(0, 160),
          doc_outline_first: document.querySelector('#doc-outline .outline-item')?.textContent,
          ask_sessions: document.querySelectorAll('#ask-sessions .session-row').length,
          triage_scope_rows: document.querySelectorAll('#ai-triage-scope-list > *').length,
          recent_api: (window.__perfBaseline.fetches || []).filter(item => item.url.includes('/api/')).slice(-8).map(item => ({url: item.url, status: item.status, error: item.error, duration_ms: item.end == null ? null : item.end - item.start})),
        })""")
    result = page.evaluate("window.__perfBaseline.finish()")
    result["interactive_assertion"] = diagnostics is None
    if diagnostics is not None:
        result["interactive_error"] = diagnostics
        result["interactive_timing_is_lower_bound"] = True
    return result


def _nav_click(page: Any, route: str) -> None:
    page.locator(f'.rail__item[data-route="{route}"]').click()


def _path_measurements(browser: Any, base_url: str, size: int, samples: int) -> list[dict[str, Any]]:
    measurements: list[dict[str, Any]] = []
    expected_tiles = size - 7
    content_a = "perf-content-00030"
    content_b = "perf-content-00031"

    def record(path: str, state: str, sample: int, values: dict[str, Any]) -> None:
        measurements.append({"path": path, "state": state, "sample": sample, **values})

    for sample in range(1, samples + 1):
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.add_init_script(_browser_init_script())
        page = context.new_page()
        page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
        page.locator("nav.rail").wait_for(state="visible", timeout=20000)
        record("P1", "cold", sample, _measure(
            page,
            lambda: _nav_click(page, "tasks"),
            'document.querySelector("section.screen[data-screen=tasks]")?.getClientRects().length && document.querySelector(".rail__item[data-route=tasks]")?.classList.contains("is-current")',
            'document.querySelector("#jobs-list")?.children.length > 0 && /共\\s*\\d+\\s*项/.test(document.querySelector("#jobs-total")?.textContent || "") && !!document.querySelector("#jobs-list button:not([disabled])")',
        ))
        _nav_click(page, "intake")
        record("P1", "hot", sample, _measure(
            page,
            lambda: _nav_click(page, "tasks"),
            'document.querySelector("section.screen[data-screen=tasks]")?.getClientRects().length && document.querySelector(".rail__item[data-route=tasks]")?.classList.contains("is-current")',
            'document.querySelector("#jobs-list")?.children.length > 0 && /共\\s*\\d+\\s*项/.test(document.querySelector("#jobs-total")?.textContent || "") && !!document.querySelector("#jobs-list button:not([disabled])")',
        ))

        _reset_page(page, base_url)
        record("P2", "cold", sample, _measure(
            page,
            lambda: _nav_click(page, "library"),
            'document.querySelector("section.screen[data-screen=library]")?.getClientRects().length && !!document.querySelector("#lib-grid")',
            f'document.querySelector("#lib-grid")?.querySelectorAll(".tile").length === {expected_tiles} && document.querySelector("#lib-count")?.textContent.includes("{size}")',
        ))
        _nav_click(page, "tasks")
        _screen_ready(page, "tasks")
        record("P2", "hot", sample, _measure(
            page,
            lambda: _nav_click(page, "library"),
            'document.querySelector("section.screen[data-screen=library]")?.getClientRects().length && !!document.querySelector("#lib-grid")',
            f'document.querySelector("#lib-grid")?.querySelectorAll(".tile").length === {expected_tiles} && document.querySelector("#lib-count")?.textContent.includes("{size}")',
        ))

        if page.locator("#lib-grid").evaluate("grid => grid.classList.contains('is-intro-view')"):
            page.locator("#lib-view-menu").click()
            page.locator('[data-act="lib-view-set"][data-arg="cover"]').click()
        page.locator("#lib-view-menu").click()
        record("P3_intro", "cold", sample, _measure(
            page,
            lambda: page.locator('[data-act="lib-view-set"][data-arg="intro"]').click(),
            'document.querySelector("#lib-grid")?.classList.contains("is-intro-view")',
            f'document.querySelector("#lib-grid")?.classList.contains("is-intro-view") && document.querySelectorAll("#lib-grid .tile").length === {expected_tiles}',
        ))
        page.locator("#lib-view-menu").click()
        record("P3_cover", "hot", sample, _measure(
            page,
            lambda: page.locator('[data-act="lib-view-set"][data-arg="cover"]').click(),
            '!document.querySelector("#lib-grid")?.classList.contains("is-intro-view")',
            f'!document.querySelector("#lib-grid")?.classList.contains("is-intro-view") && document.querySelectorAll("#lib-grid .tile").length === {expected_tiles}',
        ))

        _reset_page(page, base_url)
        _nav_click(page, "library")
        page.wait_for_function(f'document.querySelectorAll("#lib-grid [data-collection-id]").length === 1')
        record("P4_enter", "cold", sample, _measure(
            page,
            lambda: page.locator('#lib-grid [data-collection-id="season:perf-collection-01"]').click(),
            '!!document.querySelector("#lib-grid [data-act=lib-collection-back]")',
            'document.querySelectorAll("#lib-grid .tile[data-content-id]").length === 8',
        ))
        record("P4_return", "cold", sample, _measure(
            page,
            lambda: page.locator('#lib-grid [data-act="lib-collection-back"]').click(),
            '!document.querySelector("#lib-grid [data-act=lib-collection-back]")',
            f'document.querySelectorAll("#lib-grid .tile").length === {expected_tiles}',
        ))
        record("P4_enter", "hot", sample, _measure(
            page,
            lambda: page.locator('#lib-grid [data-collection-id="season:perf-collection-01"]').click(),
            '!!document.querySelector("#lib-grid [data-act=lib-collection-back]")',
            'document.querySelectorAll("#lib-grid .tile[data-content-id]").length === 8',
        ))
        record("P4_return", "hot", sample, _measure(
            page,
            lambda: page.locator('#lib-grid [data-act="lib-collection-back"]').click(),
            '!document.querySelector("#lib-grid [data-act=lib-collection-back]")',
            f'document.querySelectorAll("#lib-grid .tile").length === {expected_tiles}',
        ))

        _reset_page(page, base_url)
        _nav_click(page, "library")
        page.wait_for_function(f'document.querySelectorAll("#lib-grid .tile[data-content-id]").length >= {size - 8}')
        for content_id in (content_a, content_b):
            title = f"性能基线内容 {int(content_id[-5:]) + 1:05d}"
            record(f"P5_cold_{content_id[-2:]}", "cold", sample, _measure(
                page,
                lambda content_id=content_id: page.locator(
                    f'#lib-grid .tile[data-content-id="{content_id}"]'
                ).click(),
                '!!document.querySelector("section.screen[data-screen=content]")?.getClientRects().length',
                f'document.querySelector("#doc-title")?.textContent === {json.dumps(title, ensure_ascii=False)} && document.querySelector("#doc-article")?.innerText.trim().length > 0 && document.querySelectorAll("#doc-outline .outline-item").length >= 2 && /^v\\d+/.test(document.querySelector(".version")?.textContent || "")',
            ))
            page.locator("#doc-back-bottom").click()
            _screen_ready(page, "library")
        page.locator(f'#lib-grid .tile[data-content-id="{content_a}"]').click()
        page.wait_for_function('document.querySelector("#doc-article")?.innerText.trim().length > 0')
        page.locator("#doc-back-bottom").click()
        _screen_ready(page, "library")
        page.locator(f'#lib-grid .tile[data-content-id="{content_b}"]').click()
        page.wait_for_function('document.querySelector("#doc-article")?.innerText.trim().length > 0')
        page.locator("#doc-back-bottom").click()
        _screen_ready(page, "library")
        record("P5_hot_A", "hot", sample, _measure(
            page,
            lambda: page.locator(f'#lib-grid .tile[data-content-id="{content_a}"]').click(),
            '!!document.querySelector("section.screen[data-screen=content]")?.getClientRects().length',
            'document.querySelector("#doc-title")?.textContent === "性能基线内容 00031" && document.querySelector("#doc-article")?.innerText.includes("性能基线正文") && document.querySelectorAll("#doc-outline .outline-item").length >= 2 && /^v\\d+/.test(document.querySelector(".version")?.textContent || "")',
        ))
        page.locator("#doc-back-bottom").click()
        _screen_ready(page, "library")

        # Current main opens this panel expanded and renders its scope rows on
        # every render. Keep that observed state in the baseline; the frozen
        # S0 target of default-collapsed/on-demand rows is tracked separately.
        record("P6_expanded", "cold", sample, _measure(
            page,
            lambda: page.locator('[data-act="ai-triage-open"]').click(),
            'document.querySelector("#ai-triage-view")?.getClientRects().length',
            f'document.querySelectorAll("#ai-triage-scope-list input[type=checkbox]").length === {size} && !!document.querySelector("#ai-triage-scope-count")?.textContent && !document.querySelector("#ai-triage-suggest")?.disabled',
        ))
        collapsed = _measure(
            page,
            lambda: page.locator("#ai-triage-scope-toggle").click(),
            'document.querySelector("#ai-triage-scope-toggle")?.getAttribute("aria-expanded") === "false"',
            'document.querySelector("#ai-triage-scope-body")?.hidden === true && !document.querySelector("#ai-triage-suggest")?.disabled',
        )
        collapsed["scope_list_dom_nodes_when_collapsed"] = page.locator("#ai-triage-scope-list").evaluate(
            "element => element.children.length"
        )
        record("P6_collapsed", "hot", sample, collapsed)
        record("P6_expanded", "hot", sample, _measure(
            page,
            lambda: page.locator("#ai-triage-scope-toggle").click(),
            'document.querySelector("#ai-triage-scope-toggle")?.getAttribute("aria-expanded") === "true"',
            f'document.querySelectorAll("#ai-triage-scope-list input[type=checkbox]").length === {size} && !document.querySelector("#ai-triage-scope-list input[type=checkbox]")?.disabled',
        ))
        page.locator('[data-act="ai-triage-exit"]').first.click()
        _screen_ready(page, "library")

        _reset_page(page, base_url)
        record("P7", "cold", sample, _measure(
            page,
            lambda: _nav_click(page, "ask"),
            'document.querySelector("section.screen[data-screen=ask]")?.getClientRects().length && !!document.querySelector("#ask-sessions")',
            'document.querySelectorAll("#ask-sessions .session-row").length === 30 && !!document.querySelector("#ask-input") && document.querySelector("#ask-stream")?.children.length > 0',
        ))
        page.locator("#ask-input").focus()
        page.locator("#ask-input").fill("perf")
        page.locator("#ask-input").fill("")
        _nav_click(page, "tasks")
        _screen_ready(page, "tasks")
        record("P7", "hot", sample, _measure(
            page,
            lambda: _nav_click(page, "ask"),
            'document.querySelector("section.screen[data-screen=ask]")?.getClientRects().length && !!document.querySelector("#ask-sessions")',
            'document.querySelectorAll("#ask-sessions .session-row").length === 30 && !!document.querySelector("#ask-input") && document.querySelector("#ask-stream")?.children.length > 0',
        ))
        context.close()

    return measurements


def _candidate(index: int, duplicate_status: str = "new") -> dict[str, Any]:
    return {
        "candidate_id": f"perf-candidate-{index:04d}",
        "url": f"https://www.bilibili.com/video/BV1xx411c7mD?p={index + 1}",
        "title": f"合成收藏视频 {index + 1:04d}",
        "selectable": True,
        "duplicate_status": duplicate_status,
        "page_count": 1,
    }


def _mock_account_scan(page: Any) -> dict[str, Any]:
    scan_calls: dict[str, Any] = {"count": 0, "frames": [], "requests": [], "page_errors": []}
    total = 1000
    page.on("pageerror", lambda error: scan_calls["page_errors"].append(str(error)))

    def handle(route: Any) -> None:
        request = route.request
        url = request.url
        scan_calls["requests"].append({"method": request.method, "url": url})
        if url.endswith("/api/v1/platform-connections") and request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "connections": [{"platform": "bilibili", "status": "CONNECTED", "auth_type": "cookie", "account_label": "isolated benchmark"}],
            }))
        elif url.endswith("/api/v1/imports/bilibili/favorite-folders") and request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps([
                {"id": "perf-folder", "title": "性能基线收藏夹", "media_count": total},
            ], ensure_ascii=False))
        elif url.endswith("/api/v1/imports/bilibili/favorite-scans") and request.method == "POST":
            route.fulfill(status=202, content_type="application/json", body=json.dumps({
                "scan_id": "perf-scan-001", "status": "queued", "poll_after_ms": 40,
            }))
        elif "/api/v1/imports/bilibili/favorite-scans/perf-scan-001" in url and request.method == "GET":
            scan_calls["count"] += 1
            call = scan_calls["count"]
            if call == 1:
                candidates = [_candidate(index) for index in range(300)]
                payload = {"status": "running", "total": total, "fetched_count": 300, "poll_after_ms": 80, "candidates": candidates}
            elif call == 2:
                candidates = [_candidate(index, "summarized" if index == 0 else "new") for index in range(300)]
                payload = {"status": "running", "total": total, "fetched_count": 300, "poll_after_ms": 80, "candidates": candidates}
            elif call == 3:
                candidates = [_candidate(index, "summarized" if index == 0 else "new") for index in range(300)]
                payload = {"status": "running", "total": total, "fetched_count": 300, "poll_after_ms": 80, "candidates": candidates}
            elif call == 4:
                candidates = [_candidate(index, "summarized" if index == 0 else "new") for index in range(600)]
                payload = {"status": "running", "total": total, "fetched_count": 600, "poll_after_ms": 80, "candidates": candidates}
            else:
                candidates = [_candidate(index, "summarized" if index == 0 else "new") for index in range(total)]
                payload = {"status": "completed", "total": total, "fetched_count": total, "poll_after_ms": 80, "candidates": candidates}
            scan_calls["frames"].append({
                "call": call,
                "fetched_count": payload["fetched_count"],
                "candidate_zero_status": payload["candidates"][0]["duplicate_status"],
            })
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))
        elif url.endswith("/api/v1/imports/bilibili/scans/confirm") and request.method == "POST":
            body = request.post_data_json or {}
            candidate_ids = body.get("candidate_ids", [])
            accepted = [{"job": {
                "id": f"perf-confirmed-{index:04d}",
                "source_url": f"https://www.bilibili.com/video/BV1xx411c7mD?p={index + 1}",
            }} for index, _ in enumerate(candidate_ids)]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "accepted": accepted, "skipped": [], "failed": [],
            }))
        else:
            route.continue_()

    page.route("**/api/v1/**", handle)
    return scan_calls


def _p8_measurements(page: Any, base_url: str, sample: int) -> list[dict[str, Any]]:
    scan_calls = _mock_account_scan(page)
    _reset_page(page, base_url)
    page.wait_for_function(
        "window.__perfBaseline.fetches.some(item => item.url.endsWith('/api/v1/platform-connections') && item.end !== null)",
        timeout=15000,
    )
    _nav_click(page, "settings")
    _screen_ready(page, "settings")
    connection_button = page.locator('[data-act="conn-toggle"][data-platform="bilibili"]')
    connection_button.wait_for(state="visible", timeout=10000)
    if connection_button.get_attribute("data-on") != "true":
        raise RuntimeError(
            "P8 isolated connection was not marked connected: "
            + json.dumps({"requests": scan_calls["requests"], "button": connection_button.get_attribute("outerHTML")}, ensure_ascii=False)
        )
    _nav_click(page, "intake")
    _screen_ready(page, "intake")
    page.locator('[data-act="account-import-start"][data-source="favorite"]').click()
    try:
        page.locator('[data-act="account-import-folder"][data-folder-id="perf-folder"]').wait_for(
            state="visible", timeout=15000
        )
    except Exception as error:
        state = page.evaluate("""() => ({
          url: location.href,
          modalHidden: document.querySelector('#account-import-modal')?.hidden,
          title: document.querySelector('#account-import-title')?.textContent,
          body: document.querySelector('#account-import-body')?.innerText,
          toast: document.querySelector('#toast')?.innerText,
        })""")
        raise RuntimeError(
            "P8 failed to load mocked favorite folders: "
            + json.dumps({"ui": state, "requests": scan_calls["requests"], "page_errors": scan_calls["page_errors"]}, ensure_ascii=False)
        ) from error
    # The S1 dialog has a 170 ms entrance animation; let it finish before
    # Playwright's actionability wait so P8 measures scan latency only.
    page.wait_for_timeout(200)
    scroll = {"before": 0}

    def preserve_scroll_position() -> None:
        body = page.locator("#account-import-body")
        body.evaluate("element => { element.scrollTop = 1200; }")
        scroll["before"] = body.evaluate("element => element.scrollTop")

    scan = _measure(
        page,
        lambda: page.locator('[data-act="account-import-folder"][data-folder-id="perf-folder"]').click(),
        'document.querySelectorAll("#account-import-body [data-candidate-id]").length >= 300',
        'document.querySelectorAll("#account-import-body [data-candidate-id]").length === 1000 && document.querySelector("#account-import-body [data-candidate-id=\\"perf-candidate-0000\\"] .account-import__meta")?.textContent.includes("已导入")',
        after_paint=preserve_scroll_position,
    )
    scroll_after_completion = page.locator("#account-import-body").evaluate("element => element.scrollTop")
    frames = scan_calls["frames"]
    same_count_status_change_observed = any(
        previous["fetched_count"] == current["fetched_count"]
        and previous["candidate_zero_status"] != current["candidate_zero_status"]
        for previous, current in zip(frames, frames[1:])
    )
    unchanged_frame_observed = any(
        previous["fetched_count"] == current["fetched_count"]
        and previous["candidate_zero_status"] == current["candidate_zero_status"]
        for previous, current in zip(frames, frames[1:])
    )
    scroll_preserved = abs(scroll_after_completion - scroll["before"]) <= 2
    page.locator('[data-act="account-import-select-visible"]').click()
    page.wait_for_function('document.querySelector("#account-import-submit")?.disabled === false')
    submit = page.locator("#account-import-submit")
    confirmation = _measure(
        page,
        lambda: submit.click(),
        'document.querySelector("#account-import-submit")?.disabled === true',
        'document.querySelector("#toast")?.hidden === false && document.querySelectorAll("#account-import-body [data-candidate-id] input:disabled").length === 1000',
    )
    common = {
        "poll_frame_count": scan_calls["count"],
        "same_count_status_change_observed": same_count_status_change_observed,
        "unchanged_frame_observed": unchanged_frame_observed,
        "scroll_top_before_completion": scroll["before"],
        "scroll_top_after_completion": scroll_after_completion,
        "scroll_position_preserved": scroll_preserved,
    }
    page.unroute("**/api/v1/**")
    return [
        {"path": "P8", "state": "cold", "sample": sample, **scan, **common},
        {"path": "P8", "state": "hot", "sample": sample, **confirmation, **common},
    ]


def _r13_timing(database_url: str, content_ids: list[str], samples: int) -> dict[str, Any]:
    sys.path.insert(0, str(CORE_DIR))
    from types import SimpleNamespace

    from app.adapters.summary.openai_compatible import SummarySettings
    from app.db.store import SQLiteStore
    from app.workflows import triage

    store = SQLiteStore(database_url)
    timings: list[dict[str, float]] = []
    database_ms = 0.0
    original_loader = triage._load_card_records

    class LocalStub:
        def __init__(self) -> None:
            self.settings = SummarySettings(timeout_seconds=20)
            self.json_object_mode = False
            self.disable_qwen_thinking = False
            self.elapsed_ms = 0.0

        def complete_json(self, _prompt: str, _schema: dict[str, Any], **_kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
            started = time.perf_counter()
            result = ({"groups": []}, {})
            self.elapsed_ms = (time.perf_counter() - started) * 1000
            return result

    current_stub: list[LocalStub] = []

    def factory() -> LocalStub:
        stub = LocalStub()
        current_stub[:] = [stub]
        return stub

    def measured_loader(*args: Any, **kwargs: Any) -> Any:
        nonlocal database_ms
        started = time.perf_counter()
        result = original_loader(*args, **kwargs)
        database_ms = (time.perf_counter() - started) * 1000
        return result

    triage._load_card_records = measured_loader
    try:
        for _ in range(samples):
            started = time.perf_counter()
            triage.suggest_groups(
                store,
                content_ids=content_ids,
                target_kind="tag",
                scope_label="全部内容",
                goal="按主题归纳合成知识条目",
                selected_groups=[],
                summarizer_factory=factory,
            )
            total_ms = (time.perf_counter() - started) * 1000
            stub_ms = current_stub[0].elapsed_ms if current_stub else 0.0
            timings.append({
                "total_ms": total_ms,
                "database_load_ms": database_ms,
                "local_stub_ms": stub_ms,
                "non_model_residual_ms": max(0.0, total_ms - database_ms - stub_ms),
            })
    finally:
        triage._load_card_records = original_loader
        store.engine.dispose()
    return {
        "sample_count": len(timings),
        "model_provider_call": "not measured; paid-model calls are outside this isolated baseline",
        "local_stub": "in-process fake returning an empty valid groups payload",
        "metrics": {
            name: {
                "median": statistics.median(item[name] for item in timings),
                "p95": percentile([item[name] for item in timings], 0.95),
                "samples": [item[name] for item in timings],
            }
            for name in ("total_ms", "database_load_ms", "local_stub_ms", "non_model_residual_ms")
        },
    }


def _port_conflicts() -> list[int]:
    conflicts = []
    for port in range(8765, 8776):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.1)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                conflicts.append(port)
    return conflicts


def _stop_process_tree(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=10,
    )
    process.wait(timeout=10)


def _shell_readiness_status(log_dir: Path) -> dict[str, str | None]:
    startup_path = log_dir / "startup.log"
    shell_path = log_dir / "desktop-shell.log"
    startup_log = startup_path.read_text(encoding="utf-8", errors="replace") if startup_path.exists() else ""
    shell_log = shell_path.read_text(encoding="utf-8", errors="replace") if shell_path.exists() else ""
    events: dict[str, str | None] = {
        "backend_ready_at": None,
        "navigation_completed_at": None,
        "webview_init_failed_at": None,
    }
    failed_webview_line = next(
        (line for line in shell_log.splitlines() if "stage=webview_init outcome=failed" in line),
        None,
    )
    if failed_webview_line is not None:
        events["webview_init_failed_at"] = failed_webview_line.split(" ", 1)[0]
        return {"status": "webview_init_failed", **events}

    backend_ready_at = None
    for line in startup_log.splitlines():
        if "stage=backend_ready outcome=ok" in line:
            timestamp = line.split(" ", 1)[0]
            backend_ready_at = datetime.fromisoformat(timestamp)
            events["backend_ready_at"] = timestamp
    if backend_ready_at is None:
        return {"status": "waiting", **events}

    for line in shell_log.splitlines():
        if "stage=navigation_complete" in line and "success=True" in line:
            timestamp = line.split(" ", 1)[0]
            navigation_completed_at = datetime.fromisoformat(timestamp)
            if navigation_completed_at > backend_ready_at:
                events["navigation_completed_at"] = timestamp
                return {"status": "ready", **events}
    return {"status": "waiting", **events}


def _runner_script_sha256() -> str:
    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


def _remove_temporary_directory(root: Path) -> OSError | None:
    cleanup_error: OSError | None = None
    for attempt in range(5):
        try:
            shutil.rmtree(root)
        except FileNotFoundError:
            return None
        except OSError as error:
            cleanup_error = error
        else:
            if not root.exists():
                time.sleep(0.2)
                if not root.exists():
                    return None
            cleanup_error = OSError(f"temporary directory still exists after cleanup: {root}")
        if attempt < 4:
            time.sleep(0.25 * (attempt + 1))
    return cleanup_error


def _request_shell_close(user32: Any, hwnd: int) -> dict[str, Any]:
    if user32.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
        return {"wm_close_posted": True}
    return {
        "status": "failed",
        "wm_close_posted": False,
        "reason": "WM_CLOSE could not be posted",
    }


def _shell_close_timing(output_dir: Path) -> dict[str, Any]:
    executable = PRODUCT_DIR / "local" / "dist" / "MultisourceKB-win-x64" / "MultisourceKB.exe"
    result: dict[str, Any] = {
        "method": "external WM_CLOSE to child process exit; no C# sources modified",
        "status": "skipped",
        "executable": str(executable),
    }
    if sys.platform != "win32":
        result["reason"] = f"R15 requires Windows; current platform is {sys.platform}"
        return result
    if not executable.is_file():
        result["reason"] = "packaged desktop shell executable is not present"
        return result
    conflicts = _port_conflicts()
    if conflicts:
        result["reason"] = "local shell backend port range has listeners; isolated shell launch skipped"
        result["conflicting_ports"] = conflicts
        return result

    stat = executable.stat()
    result["executable_size_bytes"] = stat.st_size
    result["executable_mtime"] = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat()
    root = Path(tempfile.mkdtemp(prefix="perf-baseline-shell-"))
    result["temporary_directory"] = str(root)
    process: subprocess.Popen[Any] | None = None
    launch_log = None
    try:
        data_dir = root / "data"
        log_dir = root / "logs"
        profile_dir = root / "profile"
        local_app_data = profile_dir / "local"
        roaming_app_data = profile_dir / "roaming"
        temp_dir = root / "temp"
        for directory in (data_dir, log_dir, local_app_data, roaming_app_data, temp_dir):
            directory.mkdir(parents=True, exist_ok=True)
        env = {
            name: os.environ[name]
            for name in ("PATH", "SYSTEMROOT", "WINDIR")
            if name in os.environ
        }
        env.update({
            "TEMP": str(temp_dir),
            "TMP": str(temp_dir),
            "USERPROFILE": str(profile_dir),
            "LOCALAPPDATA": str(local_app_data),
            "APPDATA": str(roaming_app_data),
            "PRODUCT_PACKAGED": "1",
            "PRODUCT_DATA_DIR": str(data_dir),
            "PRODUCT_LOG_DIR": str(log_dir),
            "DATABASE_URL": f"sqlite:///{(data_dir / 'perf_shell.db').as_posix()}",
        })
        result["isolation"] = {
            "product_data_dir": str(data_dir),
            "webview_profile_dir": str(data_dir / "webview2-profile"),
            "log_dir": str(log_dir),
            "database_path": str(data_dir / "perf_shell.db"),
            "child_environment": "allowlisted; API keys, proxies, and Sentry DSNs are not inherited",
        }
        launch_log = (root / "shell.log").open("w", encoding="utf-8")
        process = subprocess.Popen(
            [str(executable)], cwd=str(root), env=env, stdout=launch_log, stderr=subprocess.STDOUT
        )
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            hwnd_result = {"hwnd": 0}

            @enum_proc
            def find_window(hwnd: int, _lparam: int) -> bool:
                process_id = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
                if process_id.value == process.pid and user32.IsWindowVisible(hwnd):
                    hwnd_result["hwnd"] = hwnd
                    return False
                return True

            deadline = time.monotonic() + 35
            while time.monotonic() < deadline and process.poll() is None and not hwnd_result["hwnd"]:
                user32.EnumWindows(find_window, 0)
                if not hwnd_result["hwnd"]:
                    time.sleep(0.2)
            if not hwnd_result["hwnd"]:
                result["status"] = "failed"
                result["reason"] = "no visible top-level shell window appeared within 35 seconds"
                result["process_return_code"] = process.poll()
                launch_log.flush()
                result["launch_log_tail"] = (root / "shell.log").read_text(
                    encoding="utf-8", errors="replace"
                )[-2000:]
                return result

            readiness_deadline = time.monotonic() + 60
            readiness_status = "waiting"
            readiness_events: dict[str, str | None] = {}
            while time.monotonic() < readiness_deadline and process.poll() is None:
                readiness = _shell_readiness_status(log_dir)
                readiness_status = readiness["status"] or "waiting"
                readiness_events = {
                    name: timestamp
                    for name, timestamp in readiness.items()
                    if name != "status" and timestamp is not None
                }
                if readiness_status != "waiting":
                    break
                time.sleep(0.2)
            result["shell_readiness"] = readiness_status
            if readiness_events:
                result["readiness_events"] = readiness_events
            if readiness_status != "ready":
                result["status"] = "failed"
                result["reason"] = (
                    "WebView2 initialization failed before measurement"
                    if readiness_status == "webview_init_failed"
                    else "product shell did not finish backend startup and navigation within 60 seconds"
                )
                for name, path in (("startup_log_tail", log_dir / "startup.log"),
                                   ("desktop_shell_log_tail", log_dir / "desktop-shell.log")):
                    if path.is_file():
                        result[name] = path.read_text(encoding="utf-8", errors="replace")[-2000:]
                return result

            close_requested_at = datetime.now(UTC)
            started = time.perf_counter()
            close_delivery = _request_shell_close(user32, hwnd_result["hwnd"])
            result.update(close_delivery)
            if not close_delivery["wm_close_posted"]:
                result["close_request_attempted_at"] = close_requested_at.isoformat()
                return result
            try:
                process.wait(timeout=30)
                result.update({
                    "status": "measured",
                    "wm_close_posted": True,
                    "close_requested_at": close_requested_at.isoformat(),
                    "process_exited_at": datetime.now(UTC).isoformat(),
                    "wm_close_to_process_exit_ms": (time.perf_counter() - started) * 1000,
                    "process_return_code": process.returncode,
                })
            except subprocess.TimeoutExpired:
                result["reason"] = "isolated shell did not exit within 30 seconds after WM_CLOSE"
        except Exception as error:
            result["reason"] = f"isolated shell timing failed: {type(error).__name__}: {error}"
    except Exception as error:
        result["reason"] = f"isolated shell launch failed: {type(error).__name__}: {error}"
    finally:
        if process is not None and process.poll() is None:
            try:
                _stop_process_tree(process)
            except Exception as error:
                result["process_cleanup_error"] = f"{type(error).__name__}: {error}"
        if process is not None:
            result["process_return_code"] = process.poll()
        if launch_log is not None:
            launch_log.close()
        if process is not None and process.poll() is None:
            result["temporary_directory_cleanup_status"] = "retained_process_running"
        else:
            cleanup_error = _remove_temporary_directory(root)
            if cleanup_error is None:
                result["temporary_directory_cleanup_status"] = "removed"
            else:
                result["temporary_directory_cleanup_status"] = "failed"
                result["temporary_directory_cleanup_error"] = (
                    f"{type(cleanup_error).__name__}: {cleanup_error}"
                )
    return result


def _aggregate(measurements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, int | None], list[dict[str, Any]]] = defaultdict(list)
    for item in measurements:
        groups[(item["path"], item["state"], item.get("dataset_size"))].append(item)
    rows = []
    metric_names = (
        "click_to_paint_ms",
        "click_to_interactive_ms",
        "api_ms",
        "render_ms",
        "long_task_count",
        "cls_score",
    )
    for (path, state, size), items in sorted(groups.items()):
        metrics = {}
        for name in metric_names:
            values = [float(item[name]) for item in items if item.get(name) is not None]
            if values:
                metrics[name] = {
                    "median": statistics.median(values),
                    "p95": percentile(values, 0.95),
                    "samples": len(values),
                }
        rows.append({
            "path": path,
            "state": state,
            "dataset_size": size,
            "sample_count": len(items),
            "interactive_assertion_failures": sum(not item.get("interactive_assertion", True) for item in items),
            "metrics": metrics,
        })
    return rows


def _write_summary(path: Path, baseline: dict[str, Any]) -> None:
    lines = [
        "# Isolated UI performance baseline",
        "",
        f"Run: `{baseline['run_id']}`",
        f"Samples per path and state: {baseline['sample_count']} (nearest-rank P95)",
        f"Run scope: `{baseline['run_scope']}`",
        "",
        "All datasets and mocked account scan data were isolated. No user database, real account, or paid model was used.",
        "",
        "## UI measurements",
        "",
        "| Dataset | Path | State | Paint median / P95 (ms) | Interactive median / P95 (ms) | API median / P95 (ms) | Render median / P95 (ms) | Long tasks median / P95 | CLS median / P95 |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in baseline["aggregates"]:
        metrics = row["metrics"]

        def pair(name: str) -> str:
            metric = metrics.get(name)
            return "—" if not metric else f"{metric['median']:.2f} / {metric['p95']:.2f}"

        lines.append(
            f"| {row['dataset_size'] or '—'} | {row['path']} | {row['state']} | {pair('click_to_paint_ms')} | "
            f"{pair('click_to_interactive_ms')} | {pair('api_ms')} | {pair('render_ms')} | "
            f"{pair('long_task_count')} | {pair('cls_score')} |"
        )
    lines.extend([
        "",
        "Interactive assertion timeouts are recorded as failed samples; their interactive duration is a lower bound at the 5 s assertion limit. They are not counted as successful interactions.",
        "",
        "## Interactive assertion failures",
        "",
    ])
    failures = [item for item in baseline["measurements"] if not item.get("interactive_assertion", True)]
    if failures:
        for item in failures:
            lines.append(
                f"- {item['dataset_size']} rows · {item['path']} · sample {item['sample']}: "
                + json.dumps(item.get("interactive_error", {}), ensure_ascii=False)
            )
    else:
        lines.append("None.")
    lines.extend(["", "## R13 and R15", ""])
    if baseline["run_scope"] == "p8_supplement":
        lines.append("This supplemental run covers P8 only; R13/R15 values are in the paired full-run baseline artifacts.")
    else:
        lines.extend([
            "R13 uses an in-process fake summarizer. Its stub latency does not represent an external provider call.",
            "R15 is measured by sending WM_CLOSE to the isolated packaged shell and timing its process exit. It does not edit C# code.",
            "P6 observed deviation: current main opens the AI triage scope expanded and keeps its rows mounted while collapsed; the frozen target expects default-collapsed, on-demand rows.",
        ])
    lines.extend(["", "## P8 checks", ""])
    for item in baseline["measurements"]:
        if item["path"] == "P8":
            lines.append(
                f"- Dataset {item['dataset_size']} · {item['state']} · sample {item['sample']}: "
                f"{item['poll_frame_count']} poll frames; same-count status change "
                f"{item['same_count_status_change_observed']}; unchanged frame {item['unchanged_frame_observed']}; "
                f"scroll preserved {item['scroll_position_preserved']}; interactive "
                f"{item['click_to_interactive_ms']:.2f} ms."
            )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _parse_sizes(value: str) -> tuple[int, ...]:
    try:
        sizes = tuple(int(part.strip()) for part in value.split(",") if part.strip())
    except ValueError as error:
        raise argparse.ArgumentTypeError("sizes must be comma-separated integers") from error
    if not sizes or any(size not in DEFAULT_SIZES for size in sizes):
        raise argparse.ArgumentTypeError("supported sizes are 308, 1000, and 3000")
    return sizes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated S0 performance baselines for the local UI.")
    parser.add_argument("--label", default="baseline", help="short output folder label")
    parser.add_argument("--sizes", type=_parse_sizes, default=DEFAULT_SIZES, help="comma-separated dataset sizes (default: 308,1000,3000)")
    parser.add_argument("--samples", type=int, default=SAMPLE_COUNT, help="samples per path and state (default: 20)")
    parser.add_argument("--p8-only", action="store_true", help="run only P8 cold-scan and hot-confirmation measurements")
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error("--samples must be at least 1")
    label = re.sub(r"[^A-Za-z0-9_-]+", "_", args.label.strip()).strip("_") or "baseline"
    run_id = f"{datetime.now().astimezone():%Y%m%d_%H%M%S}_{label}"
    output_dir = PRODUCT_DIR / "local" / "perf-baseline" / run_id
    output_dir.mkdir(parents=True, exist_ok=False)

    sys.path.insert(0, str(CORE_DIR))
    from playwright.sync_api import sync_playwright

    all_measurements: list[dict[str, Any]] = []
    r13_by_size: dict[str, Any] = {}
    datasets: dict[str, Any] = {}
    for size in args.sizes:
        print(f"DATASET_START: {size}", flush=True)
        with tempfile.TemporaryDirectory(prefix=f"perf-baseline-{size}-") as temp:
            runtime_dir = Path(temp)
            data_dir = runtime_dir / "data"
            log_dir = runtime_dir / "logs"
            data_dir.mkdir()
            log_dir.mkdir()
            # create_app derives its SQLite path from PRODUCT_DATA_DIR; its
            # optional DATABASE_URL environment variable is intentionally not
            # used by the local factory.
            database_path = data_dir / "knowledge.db"
            database_url = f"sqlite:///{database_path.as_posix()}"
            port = _pick_free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = os.environ.copy()
            env["PRODUCT_DATA_DIR"] = str(data_dir)
            env["PRODUCT_LOG_DIR"] = str(log_dir)
            env["DATABASE_URL"] = database_url
            env.pop("PRODUCT_SENTRY_DSN", None)
            env.pop("SENTRY_DSN", None)
            server_log = (runtime_dir / "uvicorn.log").open("w", encoding="utf-8")
            process = subprocess.Popen([
                sys.executable,
                "-m", "uvicorn",
                "--factory", "app.api.main:create_local_app",
                "--app-dir", str(CORE_DIR),
                "--host", "127.0.0.1",
                "--port", str(port),
            ], cwd=str(PRODUCT_DIR), env=env, stdout=server_log, stderr=subprocess.STDOUT, text=True)
            try:
                _wait_until_ready(base_url, process)
                counts = _seed_database(database_url, data_dir, size)
                dataset_ids = [f"perf-content-{index:05d}" for index in range(size)]
                if not args.p8_only:
                    r13_by_size[str(size)] = _r13_timing(database_url, dataset_ids, args.samples)
                datasets[str(size)] = {"seed": counts, "database_isolated": True}
                with sync_playwright() as playwright:
                    browser = None
                    last_error: Exception | None = None
                    for launch_options in (
                        {"headless": True},
                        {"headless": True, "channel": "msedge"},
                        {"headless": True, "channel": "chrome"},
                    ):
                        try:
                            browser = playwright.chromium.launch(**launch_options)
                            break
                        except Exception as error:
                            last_error = error
                    if browser is None:
                        raise RuntimeError(f"Chromium/Edge/Chrome launch failed: {last_error}")
                    if not args.p8_only:
                        all_measurements.extend(
                            {**item, "dataset_size": size}
                            for item in _path_measurements(browser, base_url, size, args.samples)
                        )
                    for sample in range(1, args.samples + 1):
                        p8_context = browser.new_context(viewport={"width": 1440, "height": 900})
                        p8_context.add_init_script(_browser_init_script())
                        p8_page = p8_context.new_page()
                        all_measurements.extend(
                            {**item, "dataset_size": size}
                            for item in _p8_measurements(p8_page, base_url, sample)
                        )
                        p8_context.close()
                    browser.close()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                server_log.close()

    shell_timing = (
        {"status": "not_measured", "reason": "P8 supplemental run; see the full baseline run for R15."}
        if args.p8_only else _shell_close_timing(output_dir)
    )
    baseline = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "run_scope": "p8_supplement" if args.p8_only else "full",
        "sample_count": args.samples,
        "percentile_method": "nearest-rank",
        "datasets": datasets,
        "measurements": all_measurements,
        "aggregates": _aggregate(all_measurements),
        "r13": r13_by_size,
        "r15": shell_timing,
        "contract_deviations": [{
            "path": "P6",
            "observed": "AI triage opens with the scope expanded; collapsing hides the body but leaves row DOM mounted.",
            "frozen_target": "AI triage opens collapsed with no scope row DOM until expanded.",
            "source": "current app UI behavior at baseline commit",
        }],
        "metric_contract": {
            "click_to_paint_ms": "route or view target visible, followed by two requestAnimationFrame callbacks",
            "click_to_interactive_ms": "duration until path-specific interactive DOM assertions pass; timed-out assertions are recorded as failed lower bounds",
            "api_ms": "sum of overlapping fetch durations for /api/ requests during the measured interval",
            "render_ms": "interactive completion minus paint capture time",
            "long_task_count": "PerformanceObserver long tasks longer than 50 ms during the measured interval",
            "cls_score": "layout-shift entries without recent user input during the measured interval",
        },
    }
    (output_dir / "baseline.json").write_text(
        json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "backend_shell_timing.json").write_text(
        json.dumps({
            "runner": {"script_sha256": _runner_script_sha256()},
            "r13": r13_by_size,
            "r15": shell_timing,
        }, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _write_summary(output_dir / "summary.md", baseline)
    print(f"BASELINE_DIR: {output_dir}")
    print(f"BASELINE_JSON: {output_dir / 'baseline.json'}")
    print(f"SAMPLE_COUNT: {args.samples}")
    print(f"DATASET_SIZES: {','.join(map(str, args.sizes))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
