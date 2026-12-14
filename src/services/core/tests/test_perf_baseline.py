from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest


PRODUCT_DIR = Path(__file__).resolve().parents[4]
SCRIPT = PRODUCT_DIR / "tools" / "perf_baseline.py"


def load_baseline_module():
    assert SCRIPT.is_file(), f"missing baseline tool: {SCRIPT}"
    spec = importlib.util.spec_from_file_location("perf_baseline", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_perf_baseline_uses_nearest_rank_p95() -> None:
    baseline = load_baseline_module()

    assert baseline.percentile([float(value) for value in range(1, 21)], 0.5) == 10.0
    assert baseline.percentile([float(value) for value in range(1, 21)], 0.95) == 19.0


def test_perf_baseline_has_a_helpful_command_entry() -> None:
    assert SCRIPT.is_file(), f"missing baseline tool: {SCRIPT}"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        cwd=PRODUCT_DIR,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--label" in result.stdout
    assert "--p8-only" in result.stdout


def test_p8_aggregate_keeps_dataset_and_cold_hot_states_separate() -> None:
    baseline = load_baseline_module()
    measurements = [
        {"path": "P8", "state": "cold", "sample": 1, "dataset_size": 308, "click_to_interactive_ms": 12.0},
        {"path": "P8", "state": "hot", "sample": 1, "dataset_size": 308, "click_to_interactive_ms": 5.0},
        {"path": "P8", "state": "cold", "sample": 1, "dataset_size": 1000, "click_to_interactive_ms": 15.0},
    ]

    aggregates = baseline._aggregate(measurements)

    assert [
        (item["dataset_size"], item["state"], item["sample_count"])
        for item in aggregates
    ] == [(308, "cold", 1), (1000, "cold", 1), (308, "hot", 1)]


def test_interactive_assertion_failure_is_recorded_without_aborting() -> None:
    baseline = load_baseline_module()

    class Page:
        waits = 0

        def evaluate(self, expression):
            if expression == "window.__perfBaseline.finish()":
                return {"click_to_paint_ms": 1.0, "click_to_interactive_ms": 5000.0}
            if "doc_article_start" in expression:
                return {"doc_article_start": "内容读取失败"}
            return None

        def wait_for_function(self, condition, timeout):
            self.waits += 1
            if self.waits == 2:
                raise TimeoutError("interactive assertion timed out")

    measured = baseline._measure(Page(), lambda: None, "paint", "interactive")

    assert measured["interactive_assertion"] is False
    assert measured["interactive_error"]["doc_article_start"] == "内容读取失败"
    assert measured["click_to_interactive_ms"] == 5000.0


def test_r15_shell_readiness_requires_navigation_after_backend_ready(tmp_path: Path) -> None:
    baseline = load_baseline_module()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "startup.log").write_text(
        "2026-12-11T16:09:30.4933357+00:00 stage=backend_ready outcome=ok elapsed_ms=7231\n",
        encoding="utf-8",
    )
    desktop_log = log_dir / "desktop-shell.log"
    desktop_log.write_text(
        "2026-12-11T16:09:23.5950787+00:00 stage=navigation_complete navigation_id=2 success=True status=Unknown\n",
        encoding="utf-8",
    )

    readiness = baseline._shell_readiness_status(log_dir)
    assert readiness["status"] == "waiting"
    assert readiness["backend_ready_at"] == "2026-12-11T16:09:30.4933357+00:00"

    with desktop_log.open("a", encoding="utf-8") as stream:
        stream.write(
            "2026-12-11T16:09:30.6627135+00:00 stage=navigation_complete navigation_id=3 success=True status=Unknown\n"
        )
    readiness = baseline._shell_readiness_status(log_dir)
    assert readiness["status"] == "ready"
    assert readiness["backend_ready_at"] == "2026-12-11T16:09:30.4933357+00:00"
    assert readiness["navigation_completed_at"] == "2026-12-11T16:09:30.6627135+00:00"


def test_r15_shell_readiness_rejects_webview_initialization_failure(tmp_path: Path) -> None:
    baseline = load_baseline_module()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "desktop-shell.log").write_text(
        "2026-12-11T15:58:35.1039655+00:00 stage=webview_init outcome=failed error_type=COMException\n",
        encoding="utf-8",
    )

    readiness = baseline._shell_readiness_status(log_dir)
    assert readiness["status"] == "webview_init_failed"
    assert readiness["webview_init_failed_at"] == "2026-12-11T15:58:35.1039655+00:00"


def test_r15_wm_close_post_failure_is_not_a_measurement() -> None:
    baseline = load_baseline_module()

    class User32:
        @staticmethod
        def PostMessageW(_hwnd: int, _message: int, _wparam: int, _lparam: int) -> int:
            return 0

    result = baseline._request_shell_close(User32(), 123)

    assert result == {
        "status": "failed",
        "wm_close_posted": False,
        "reason": "WM_CLOSE could not be posted",
    }
    assert "wm_close_to_process_exit_ms" not in result


def test_r15_temp_cleanup_does_not_claim_removed_if_root_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = load_baseline_module()
    root = tmp_path / "shell-root"
    root.mkdir()
    monkeypatch.setattr(baseline.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(baseline.shutil, "rmtree", lambda *_args, **_kwargs: None)

    error = baseline._remove_temporary_directory(root)

    assert isinstance(error, OSError)
    assert root.is_dir()


def test_r15_temp_cleanup_reports_removed_only_after_root_is_absent(tmp_path: Path) -> None:
    baseline = load_baseline_module()
    root = tmp_path / "shell-root"
    root.mkdir()
    (root / "data.txt").write_text("isolated", encoding="utf-8")

    assert baseline._remove_temporary_directory(root) is None
    assert not root.exists()
