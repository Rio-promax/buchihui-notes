"""Build a bounded, redacted support bundle from local operational data."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
import io
import json
import platform
import re
import shutil
from pathlib import Path
import zipfile

from app.adapters.summary.openai_compatible import api_key_fingerprint
from app.logging_config import redact_log_text
from app.meta import API_CONTRACT_VERSION
from app.paths import resolve_ffmpeg_binary
from app.workflows.preflight import environment_report
from app.workflows.diagnostics import build_diagnostic_report
from app.workflows.usage_telemetry import build_usage_report, format_usage_overview_text


LOG_WINDOW = timedelta(hours=2)
MAX_LOG_BYTES = 1024 * 1024
MAX_SOURCE_SCAN_BYTES = 8 * 1024 * 1024
MAX_SHELL_LOG_BYTES = 128 * 1024
MAX_ZIP_BYTES = 10 * 1024 * 1024
MAX_STARTUP_LOG_BYTES = 256 * 1024
MAX_JOB_REPORT_BYTES = 2 * 1024 * 1024


def _jobs_report(store, jobs, app_version):
    candidates = sorted(jobs, key=lambda job: (job.state.value == "failed", job.created_at), reverse=True)
    items = []
    size = 0
    for job in candidates[:100]:
        run = store.get_analysis_run(job.analysis_run_id)
        events = store.list_job_events(job.id, limit=201, latest=True)
        report = build_diagnostic_report(job, run, app_version, events=events[-200:], include_error_detail=True)
        report.update({
            "created_at": job.created_at,
            "started_at": job.started_at,
            "completed_at": job.completed_at,
            "platform": store.get_content(run.content_id).source.platform.value,
            "request_ref": job.metadata.get("request_ref") if re.fullmatch(r"E-\d{4}-[A-F0-9]{8}", str(job.metadata.get("request_ref", ""))) else None,
            "events_truncated": len(events) > 200,
        })
        size += len(_json_bytes(report))
        if size > MAX_JOB_REPORT_BYTES:
            break
        items.append(report)
    return {"items": items, "total": len(jobs), "included": len(items), "truncated": len(items) < len(jobs)}


def _shell_environment(log_dir):
    path = log_dir / "shell-environment.json"
    if path.is_symlink() or log_dir.is_symlink() or getattr(log_dir, "is_junction", lambda: False)():
        return {"status": "missing", "reason": "unsafe_path"}
    try:
        with path.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            return {"status": "missing", "reason": "size_limit"}
        source = json.loads(raw)
        if not isinstance(source, dict):
            return {"status": "missing", "reason": "invalid_format"}
        fields = ("recorded_at", "shell_version", "build_id", "webview2_version", "dotnet_version", "os_architecture", "process_architecture", "os_version", "dpi", "screen_width", "screen_height", "packaged", "proxy_configured", "gpu_disabled")
        return {"status": "included", **{key: redact_log_text(str(source[key]))[:200] for key in fields if key in source}}
    except FileNotFoundError:
        return {"status": "missing", "reason": "files_missing"}
    except (OSError, ValueError, TypeError):
        return {"status": "missing", "reason": "unreadable_or_invalid"}


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, default=_json_default).encode("utf-8")


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
    return str(value)


def _safe_setting(store, key: str) -> str | None:
    value = store.get_setting(key)
    if not isinstance(value, str) or not value.strip():
        return None
    if value.startswith(("dpapi:", "fernet:")):
        return None
    return redact_log_text(value.strip())[:200]


def _settings_report(store) -> dict[str, object]:
    fields = (
        "asr_engine",
        "asr_provider",
        "asr_model",
        "asr_local_model",
        "summary_provider",
        "summary_model",
        "summary_template",
        "summary_style",
    )
    settings = {
        key: value
        for key in fields
        if (value := _safe_setting(store, key)) is not None
    }
    fingerprints: dict[str, str] = {}
    for key in ("summary_api_key", "asr_cloud_api_key", "asr_api_key"):
        raw = store._get_setting_raw(key)
        if raw and not raw.startswith(("dpapi:", "fernet:")):
            fingerprint = api_key_fingerprint(raw)
            if fingerprint:
                fingerprints[key] = fingerprint
    settings["api_key_fingerprints"] = fingerprints
    return settings


def _environment_report(store, archive_root: Path, model_root: Path) -> dict[str, object]:
    report = environment_report(store, archive_root, model_root, check_network=False)
    checks = report.get("checks", [])
    safe_checks = []
    for check in checks if isinstance(checks, list) else []:
        if not isinstance(check, dict):
            continue
        safe_checks.append({
            "code": redact_log_text(check.get("code", ""))[:80],
            "label": redact_log_text(check.get("label", ""))[:100],
            "status": redact_log_text(check.get("status", ""))[:32],
            "blocking": bool(check.get("blocking", False)),
            "message": redact_log_text(check.get("message", ""))[:300],
            "action": redact_log_text(check.get("action", ""))[:200] if check.get("action") else None,
        })
    return {
        "status": report.get("status"),
        "checked_at": report.get("checked_at"),
        "platform": report.get("platform"),
        "python_version": report.get("python_version"),
        "checks": safe_checks,
        "disk_free_bytes": int(report.get("disk_free_bytes") or 0),
    }


def _database_size_bytes(store) -> int | None:
    database = store.engine.url.database
    if not database or database in {":memory:", "/:memory:"}:
        return None
    try:
        return Path(database).stat().st_size
    except OSError:
        return None


def _stats_report(store, jobs: list) -> dict[str, object]:
    states = Counter(job.state.value for job in jobs)
    return {
        "archived_content_count": int(store.count_archived_contents()),
        "job_state_counts": dict(sorted(states.items())),
        "database_size_bytes": _database_size_bytes(store),
    }


def _manifest(app_version: str) -> dict[str, object]:
    try:
        ytdlp_version = version("yt-dlp")
    except PackageNotFoundError:
        ytdlp_version = None
    return {
        "app_version": app_version,
        "api_contract_version": API_CONTRACT_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "yt_dlp_version": ytdlp_version,
        "ffmpeg_available": resolve_ffmpeg_binary("ffmpeg") is not None,
    }


_LOG_TIMESTAMP = re.compile(
    rb"^\[?(\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]+\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
_TEST_REQUEST = re.compile(rb"https?://testserver(?:[/: ]|$)", re.I)


def _log_timestamp(line: bytes) -> datetime | None:
    match = _LOG_TIMESTAMP.match(line)
    if not match:
        return None
    value = match[1].decode("ascii").replace("/", "-").replace(",", ".")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f").astimezone(UTC)
        except ValueError:
            return None


def _collect_log_entries(log_dir: Path, now: datetime) -> tuple[dict[str, bytes], dict]:
    files = {}
    coverage = {}
    cutoff = now - LOG_WINDOW
    if log_dir.is_symlink() or getattr(log_dir, "is_junction", lambda: False)():
        log_dir = None
    sources = {
        "startup": ([f"startup.log{suffix}" for suffix in ("", ".1")], MAX_STARTUP_LOG_BYTES),
        "shell": (["desktop-shell.log", "desktop-shell.log.1", "shell.log", "shell.log.1"], MAX_SHELL_LOG_BYTES),
        "startup_output": (["startup-output.log", "startup-output.log.1"], 128 * 1024),
        "backend": (
            ["backend.log", *(f"backend.log.{index}" for index in range(1, 6))],
            MAX_LOG_BYTES - MAX_STARTUP_LOG_BYTES - MAX_SHELL_LOG_BYTES - 128 * 1024,
        ),
    }
    for source, (names, budget) in sources.items():
        records = []
        available = False
        truncated = False
        read_errors = []
        for name in names if log_dir is not None else ():
            path = log_dir / name
            try:
                if not path.is_file() or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                with path.open("rb") as stream:
                    start = max(0, stream.seek(0, io.SEEK_END) - MAX_SOURCE_SCAN_BYTES)
                    stream.seek(start)
                    if start:
                        truncated = True
                        stream.readline()
                    raw = stream.read(MAX_SOURCE_SCAN_BYTES)
            except OSError as error:
                read_errors.append({"file": name, "error_type": type(error).__name__})
                continue
            available = True
            timestamp = None
            for line in raw.splitlines(keepends=True):
                parsed = _log_timestamp(line)
                if parsed is not None:
                    timestamp = None if _TEST_REQUEST.search(line) else parsed
                if timestamp is not None and cutoff <= timestamp <= now:
                    records.append((timestamp, name, line))

        included = []
        per_file = {}
        for timestamp, name, line in sorted(reversed(records), key=lambda record: record[0], reverse=True):
            safe = redact_log_text(line.decode("utf-8", errors="replace")).encode("utf-8")
            if len(safe) > budget:
                truncated = True
                break
            budget -= len(safe)
            per_file.setdefault(name, []).append(safe)
            included.append(timestamp)
        for name, lines in per_file.items():
            files[f"logs/{name}"] = b"".join(reversed(lines))
        coverage[source] = {
            "status": "included" if included else ("empty" if available else "missing"),
            "truncated": truncated,
            "first_at": min(included).isoformat() if included else None,
            "last_at": max(included).isoformat() if included else None,
            "reason": None if included else ("no_records_in_window" if available else ("read_failed" if read_errors else "files_missing")),
            "read_errors": read_errors,
            "expected_files": names,
        }
    return files, coverage


def build_diagnostic_bundle(
    store,
    *,
    log_dir: str | Path,
    archive_root: str | Path,
    model_root: str | Path,
    app_version: str,
) -> bytes:
    """Return a ZIP with allowlisted metadata and recent redacted logs."""

    logs, coverage = _collect_log_entries(Path(log_dir), datetime.now(UTC))
    usage_report = build_usage_report(store, app_version=app_version)
    usage_overview_text = format_usage_overview_text(usage_report)
    jobs = store.list_jobs()
    files = {
        "manifest.json": _json_bytes({
            **_manifest(app_version),
            "log_window_hours": LOG_WINDOW.total_seconds() / 3600,
            "log_coverage": coverage,
        }),
        "environment.json": _json_bytes(
            _environment_report(store, Path(archive_root), Path(model_root))
        ),
        "settings.json": _json_bytes(_settings_report(store)),
        "stats.json": _json_bytes(_stats_report(store, jobs)),
        "jobs.json": _json_bytes(_jobs_report(store, jobs, app_version)),
        "shell-environment.json": _json_bytes(_shell_environment(Path(log_dir))),
        "问题反馈.txt": "问题发生时间（含时区）：\n操作步骤：\n预期结果：\n实际结果：\n错误编号／任务编号：\n截图可另外附带；请勿填写密钥或 Cookie。\n".encode("utf-8"),
        "usage_report.json": _json_bytes(usage_report),
        "产品使用概览.txt": usage_overview_text.encode("utf-8"),
        **logs,
    }
    manifest = json.loads(files["manifest.json"])
    manifest["bundle_schema_version"] = 2
    manifest["files"] = {name: {"bytes": len(content)} for name, content in files.items() if name != "manifest.json"}
    files["manifest.json"] = _json_bytes(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    payload = output.getvalue()
    if len(payload) > MAX_ZIP_BYTES:
        raise ValueError("diagnostic_bundle_too_large")
    return payload
