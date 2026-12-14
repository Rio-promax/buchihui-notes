from datetime import UTC, datetime, timedelta
import io
import json
from pathlib import Path
import re
import zipfile

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.meta import API_CONTRACT_VERSION
from app.domain.jobs import JobErrorCode, JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows.diagnostic_bundle import MAX_LOG_BYTES, MAX_ZIP_BYTES, build_diagnostic_bundle
from app.logging_config import request_ref_context


def _bundle(app, log_dir: Path, archive_root: Path) -> bytes:
    return build_diagnostic_bundle(
        app.state.store,
        log_dir=log_dir,
        archive_root=archive_root,
        model_root=archive_root / "models",
        app_version="test-version",
    )


def test_bundle_allowlists_data_and_redacts_legacy_logs_and_error_details(tmp_path) -> None:
    app = create_app("sqlite:///:memory:")
    log_dir = tmp_path / "logs"
    archive_root = tmp_path / "archive"
    log_dir.mkdir()
    archive_root.mkdir()
    app.state.log_dir = log_dir

    content = app.state.store.create_content(
        kind=ContentKind.ARTICLE,
        title="Private Title",
        platform=SourcePlatform.LOCAL,
    )
    run, job = app.state.store.create_analysis_run(content.id, AnalysisSettings(model="test-model"))
    job.state = JobState.FAILED
    job.error_code = JobErrorCode.UNKNOWN
    job.error_message = (
        "api_key=sk-test-secret C:\\Users\\Jane Doe\\private.mp4 "
        "https://www.bilibili.com/video/BV123?token=raw-token"
    )
    job.metadata.update({
        "error_ref": "E-1125-A1B2C3D4",
        "error_type": "RuntimeError",
        "error_trace_tail": "RuntimeError: api_key=sk-test-secret C:\\Users\\Jane Doe\\private.mp4",
        "unlisted_payload": "PRIVATE PAYLOAD",
    })
    app.state.store.save_job(job)
    app.state.store.set_setting("summary_api_key", "sk-test-secret")
    app.state.store.set_setting("summary_prompt", "PRIVATE PROMPT")
    (log_dir / "backend.log").write_text(
        f"{datetime.now(UTC) - timedelta(seconds=1):%Y-%m-%d %H:%M:%S}+0000 Authorization: Bearer bearer-secret\n"
        "SESSDATA=cookie-secret z_c0=zhihu-secret web_session=xhs-secret\n"
        "query ?key=private-key&auth=private-auth\n"
        "title=Private Title\n"
        "C:\\Users\\Jane Doe\\AppData\\private.txt\n"
        "url=https://www.bilibili.com/video/BV123?token=raw-token\n"
        "sk-unlabeled-secret\n",
        encoding="utf-8",
    )

    payload = _bundle(app, log_dir, archive_root)
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        names = bundle.namelist()
        text = "\n".join(bundle.read(name).decode("utf-8") for name in names if name.endswith(".json") or name.startswith("logs/"))
        assert bundle.read("logs/backend.log")

    assert len(payload) <= MAX_ZIP_BYTES
    assert "manifest.json" in names
    assert "environment.json" in names
    assert "settings.json" in names
    assert "stats.json" in names
    assert "jobs.json" in names
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        report = json.loads(bundle.read("jobs.json"))
        assert report["items"][0]["error_ref"] == "E-1125-A1B2C3D4"
        assert report["items"][0]["error_type"] == "RuntimeError"
        assert report["items"][0]["job_id"] == job.id
    assert all(".." not in name for name in names)
    assert "PRIVATE PAYLOAD" not in text
    assert "PRIVATE PROMPT" not in text
    assert "Private Title" not in text
    assert "Jane Doe" not in text
    assert "bearer-secret" not in text
    assert "cookie-secret" not in text
    assert "zhihu-secret" not in text
    assert "xhs-secret" not in text
    assert "private-key" not in text
    assert "private-auth" not in text
    assert "raw-token" not in text
    assert "sk-test-secret" not in text
    assert "sk-unlabeled-secret" not in text
    assert "api_key_fingerprints" in text


def test_bundle_collects_legacy_shell_log_and_explains_missing_sources(tmp_path):
    app = create_app("sqlite:///:memory:")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "shell.log").write_text(
        f"{datetime.now(UTC) - timedelta(seconds=1):%Y-%m-%dT%H:%M:%S}+00:00 navigation-failed\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(io.BytesIO(_bundle(app, logs, tmp_path))) as bundle:
        assert b"navigation-failed" in bundle.read("logs/shell.log")
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["log_coverage"]["shell"]["status"] == "included"
        assert manifest["log_coverage"]["startup"]["reason"] == "files_missing"
        assert manifest["files"]["jobs.json"]["bytes"] > 0


def test_bundle_keeps_recent_task_events_and_creation_request_reference(tmp_path):
    app = create_app("sqlite:///:memory:")
    store = app.state.store
    content = store.create_content(kind=ContentKind.ARTICLE, title="Private", platform=SourcePlatform.LOCAL)
    token = request_ref_context.set("E-1129-AABBCCDD")
    try:
        _, job = store.create_analysis_run(content.id, AnalysisSettings(model="test"))
    finally:
        request_ref_context.reset(token)
    for index in range(205):
        store.record_job_event(job.id, "progress", message=f"step {index}")
    with zipfile.ZipFile(io.BytesIO(_bundle(app, tmp_path, tmp_path))) as bundle:
        report = json.loads(bundle.read("jobs.json"))["items"][0]
    assert report["request_ref"] == "E-1129-AABBCCDD"
    assert report["created_at"].endswith("+00:00")
    assert report["events_truncated"]
    assert len(report["events"]) == 200
    assert report["events"][-1]["message"] == "step 204"


def test_shell_environment_is_allowlisted_and_missing_is_explicit(tmp_path):
    app = create_app("sqlite:///:memory:")
    (tmp_path / "shell-environment.json").write_text(json.dumps({
        "webview2_version": "140.1", "build_id": "build-1", "dpi": 144,
        "cookie": "PRIVATE COOKIE", "profile_path": "PRIVATE PATH",
    }), encoding="utf-8")
    with zipfile.ZipFile(io.BytesIO(_bundle(app, tmp_path, tmp_path))) as bundle:
        report = json.loads(bundle.read("shell-environment.json"))
    assert report["webview2_version"] == "140.1"
    assert report["dpi"] == "144"
    assert "PRIVATE" not in json.dumps(report)


def test_bundle_collects_logs_between_two_and_twenty_four_hours(tmp_path) -> None:
    app = create_app("sqlite:///:memory:")
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    now = datetime.now(UTC) - timedelta(seconds=1)
    within_window = now - timedelta(hours=12)
    outside_window = now - timedelta(hours=25)

    (log_dir / "shell.log").write_text(
        f"{within_window.isoformat()} marker-between-2h-and-24h\n"
        f"{outside_window.isoformat()} marker-outside-24h\n",
        encoding="utf-8",
    )

    with zipfile.ZipFile(io.BytesIO(_bundle(app, log_dir, tmp_path))) as bundle:
        shell_log = bundle.read("logs/shell.log") if "logs/shell.log" in bundle.namelist() else b""
        manifest = json.loads(bundle.read("manifest.json"))

    assert b"marker-between-2h-and-24h" in shell_log
    assert b"marker-outside-24h" not in shell_log
    assert manifest["log_window_hours"] == 24.0
    coverage = manifest["log_coverage"]["shell"]
    assert coverage["status"] == "included"
    assert datetime.fromisoformat(coverage["first_at"]) == within_window
    assert datetime.fromisoformat(coverage["last_at"]) == within_window


def test_bundle_caps_log_bytes_and_keeps_startup_log_when_backend_is_large(tmp_path) -> None:
    app = create_app("sqlite:///:memory:")
    log_dir = tmp_path / "logs"
    archive_root = tmp_path / "archive"
    log_dir.mkdir()
    archive_root.mkdir()
    app.state.log_dir = log_dir
    now = datetime.now(UTC) - timedelta(seconds=1)
    recent = now - timedelta(minutes=90)
    old = now - timedelta(hours=25)
    def line(timestamp, message):
        return f"{timestamp.isoformat()} {message}\n"

    (log_dir / "backend.log").write_text(
        (line(now, "backend-data " + "a" * 120) * 5500), encoding="utf-8"
    )
    (log_dir / "startup.log").write_text(
        f"[{recent.astimezone():%Y/%m/%d %H:%M:%S}.01] startup-marker\n"
        "startup continuation\n"
        + line(old, "expired-marker"), encoding="utf-8"
    )
    (log_dir / "desktop-shell.log.1").write_text(
        line(recent, "stage=explore_navigation outcome=timeout"), encoding="utf-8"
    )
    (log_dir / "desktop-shell.log").write_text(
        line(now, "stage=explore_navigation outcome=ConnectionAborted"), encoding="utf-8"
    )

    payload = _bundle(app, log_dir, archive_root)
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        logs = [item for item in bundle.infolist() if item.filename.startswith("logs/")]
        names = {item.filename for item in bundle.infolist()}
        startup_log = bundle.read("logs/startup.log").decode("utf-8").replace("\r\n", "\n")
        coverage = json.loads(bundle.read("manifest.json"))["log_coverage"]
        assert b"outcome=timeout" in bundle.read("logs/desktop-shell.log.1")
        assert b"outcome=ConnectionAborted" in bundle.read("logs/desktop-shell.log")

    assert len(payload) <= MAX_ZIP_BYTES
    assert sum(item.file_size for item in logs) <= MAX_LOG_BYTES
    assert "logs/startup.log" in names
    assert "startup-marker\nstartup continuation" in startup_log
    assert "expired-marker" not in startup_log
    assert coverage["backend"]["truncated"]
    assert coverage["shell"]["status"] == "included"


def test_diagnostic_export_api_returns_zip_attachment(tmp_path) -> None:
    app = create_app("sqlite:///:memory:")
    app.state.log_dir = tmp_path / "logs"
    app.state.archive_root = tmp_path / "archive"
    app.state.asr_model_root = tmp_path / "models"
    app.state.log_dir.mkdir()
    app.state.archive_root.mkdir()
    client = TestClient(app)

    response = client.post("/api/v1/diagnostics/export")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith('attachment; filename="diagnostic-')
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        assert "manifest.json" in bundle.namelist()


def test_launcher_contract_version_matches_backend() -> None:
    product_root = Path(__file__).resolve().parents[4]
    launcher = (product_root / "start-product.cmd").read_text(encoding="utf-8")
    match = re.search(
        r'^\s*set\s+"EXPECTED_API_CONTRACT_VERSION=([^"]+)"\s*$',
        launcher,
        flags=re.MULTILINE | re.IGNORECASE,
    )

    assert match is not None
    assert match.group(1) == API_CONTRACT_VERSION
