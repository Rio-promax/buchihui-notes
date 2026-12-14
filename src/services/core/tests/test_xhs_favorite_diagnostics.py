from datetime import UTC, datetime
import logging
import io
import json
from pathlib import Path
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import main as api_main
from app.api.main import create_app
from app.adapters.sources.prepared import PreparedSource
from app.domain.models import ContentKind, SourcePlatform
from app.workflows.diagnostic_bundle import build_diagnostic_bundle

CORE = Path(__file__).resolve().parents[1]


def _section(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_xhs_operation_id_crosses_the_shell_and_api_boundaries():
    ui = (CORE / "app/ui/app.js").read_text(encoding="utf-8")
    shell = (CORE.parent / "desktop-shell/Program.cs").read_text(encoding="utf-8")
    api = (CORE / "app/api/main.py").read_text(encoding="utf-8")
    assert 'action: "trace_favorites"' in ui
    assert 'X-Xhs-Operation-Id' in ui and 'X-Xhs-Operation-Id' in api
    assert 'xhs-import op=%s' in api
    assert 'xhs-scan op=' in shell and 'xhs-note op=' in shell


def test_backend_logs_rejected_note_without_content_or_query(tmp_path, caplog, monkeypatch):
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    monkeypatch.setattr(api_main.logger, "propagate", True)
    caplog.set_level(logging.WARNING, logger=api_main.logger.name)
    operation_id = "0123456789abcdef0123456789abcdef"
    response = client.post(
        "/api/v1/imports/local",
        headers={"X-Xhs-Operation-Id": operation_id},
        json={
            "text": "incompatible_local_source",
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/example123?xsec_token=private_token",
                "text": "private_body",
            },
            "duplicate_action": "reuse",
        },
    )
    assert response.status_code == 422
    assert f"xhs-import op={operation_id} note=example123 result=http_422 job=-" in caplog.text
    assert "private_token" not in caplog.text
    assert "private_body" not in caplog.text


def test_shell_read_failure_summary_is_request_scoped_and_allowlisted():
    shell = (CORE.parent / "desktop-shell/Program.cs").read_text(encoding="utf-8")
    link_dispatch = _section(shell, 'else if (action == "read_note_link")', 'else if (action == "read_note")')
    note_dispatch = _section(shell, 'else if (action == "read_note")', "else\n                    {")

    assert "xhsOperationId, requestId, noteUrl, currentPage, verifyRecovery" in link_dispatch
    assert "xhsOperationId, requestId, noteUrl, noteScope, noteAlbumId" in note_dispatch
    bridge_end = _section(
        shell,
        'if (action == "scan_favorites" || action == "read_note" || action == "read_note_link")',
        "SendProductMessage(requestId, result);",
    )
    assert 'action == "read_note_link"' in bridge_end and '"link-note"' in bridge_end

    summary = _section(shell, "public static void XhsReadFailureSummary(", "private static void Write(string message)")
    assert '"xhs-read-result' in summary
    for field in (
        "request_id=", "status=", "observation=", "elapsed_ms=", "title_present=",
        "body_present=", "images_present=", "video_present=", "http_status=",
    ):
        assert field in summary
    for private_value in (".Url", ".Title", ".Text", ".VideoUrl", "responseBody", "result.Message"):
        assert private_value not in summary


def test_online_bundle_preserves_redacted_xhs_read_summary(tmp_path):
    app = create_app("sqlite:///:memory:")
    log_dir = tmp_path / "logs"
    archive_root = tmp_path / "archive"
    log_dir.mkdir()
    archive_root.mkdir()
    summary = (
        "xhs-read-result op=0123456789abcdef0123456789abcdef request_id=read-1 "
        "status=FAILED observation=body_empty elapsed_ms=123 title_present=true "
        "body_present=false images_present=true video_present=false http_status=403"
    )
    (log_dir / "shell.log").write_text(
        f"{datetime.now(UTC).isoformat()} {summary}\n", encoding="utf-8"
    )

    payload = build_diagnostic_bundle(
        app.state.store,
        log_dir=log_dir,
        archive_root=archive_root,
        model_root=archive_root / "models",
        app_version="test-version",
    )
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        packed_log = bundle.read("logs/shell.log").decode("utf-8")
        manifest = json.loads(bundle.read("manifest.json"))

    assert summary in packed_log
    assert manifest["log_window_hours"] == 24.0
    assert "https://" not in packed_log
    assert "private-title" not in packed_log
    assert "private-body" not in packed_log


def _configured_xhs_client(tmp_path, monkeypatch):
    monkeypatch.setattr(
        api_main,
        "summary_configuration_check",
        lambda *_args, **_kwargs: SimpleNamespace(blocking=False),
    )
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archives"))
    store = client.app.state.store
    store.set_setting("summary_provider", "deepseek")
    store.set_setting("summary_api_url", "https://api.example.com/v1/chat/completions")
    store.set_setting("summary_model", "deepseek-chat")
    store.set_secret_setting("summary_api_key", "sk-local-test", purpose="总结模型 API Key")
    return client


def test_pure_video_import_defers_signed_url_and_keeps_it_out_of_responses_and_diagnostics(tmp_path, monkeypatch):
    client = _configured_xhs_client(tmp_path, monkeypatch)
    client.app.state.job_queue.submit = lambda *_args, **_kwargs: None
    signed_url = "https://sns-video-bd.xhscdn.com/stream.mp4?token=private-video-token"

    response = client.post(
        "/api/v1/imports/local",
        json={
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12",
                "title": "",
                "text": "",
                "video_url": signed_url,
            },
        },
    )

    assert response.status_code == 201, response.text
    assert "private-video-token" not in response.text
    job_id = response.json()["job"]["id"]
    job = client.app.state.store.get_job(job_id)
    assert job.metadata["deferred_link"] is True
    assert job.metadata["xhs_video_url"] == signed_url
    assert job.metadata["source_url"] == "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12"

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    bundle = build_diagnostic_bundle(
        client.app.state.store,
        log_dir=log_dir,
        archive_root=tmp_path / "archives",
        model_root=tmp_path / "models",
        app_version="test-version",
    )
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        diagnostic_text = "".join(
            archive.read(name).decode("utf-8", errors="replace")
            for name in archive.namelist()
            if not name.endswith(".png")
        )
    assert "private-video-token" not in diagnostic_text
    client.close()


def test_pure_video_worker_consumes_signed_url_before_download_and_cleans_temp_video(tmp_path, monkeypatch):
    client = _configured_xhs_client(tmp_path, monkeypatch)
    captures = {}
    signed_url = "https://sns-video-bd.xhscdn.com/stream.mp4?token=one-time-secret"

    def fake_download(url):
        assert url == signed_url
        job = client.app.state.store.get_job(captures["job_id"])
        assert "xhs_video_url" not in job.metadata
        folder = tmp_path / "knowledge-xhs-video-captured"
        folder.mkdir()
        path = folder / "source.mp4"
        path.write_bytes(b"controlled video")
        captures["video_path"] = path
        return path

    def fake_import(path, *, title, language):
        assert path.is_file()
        return PreparedSource(
            kind=ContentKind.VIDEO,
            title=title,
            transcript=None,
            content_hash="media-hash",
            source_path=str(path),
            source_url=path.as_uri(),
            acquisition_method="local_media_extracted_audio",
            platform=SourcePlatform.LOCAL,
            duration_seconds=24.0,
        )

    def fake_run(job_id, transcript, *, acquire_source):
        captures["job_id"] = job_id
        captures["source"] = acquire_source(client.app.state.store.get_job(job_id))
        job = client.app.state.store.get_job(job_id)
        client.app.state.workflow._cleanup_vision_video(job)
        client.app.state.store.save_job(job)

    monkeypatch.setattr(api_main, "download_xhs_video", fake_download, raising=False)
    monkeypatch.setattr(api_main, "import_media_file", fake_import, raising=False)
    monkeypatch.setattr(api_main, "probe_media_duration", lambda _path: 24.0, raising=False)
    client.app.state.workflow.run = fake_run
    client.app.state.job_queue.submit = lambda job_id, transcript, handler: handler(job_id, transcript)

    response = client.post(
        "/api/v1/imports/local",
        json={
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd13",
                "title": "有声片段",
                "text": "",
                "video_url": signed_url,
            },
        },
    )

    assert response.status_code == 201, response.text
    source = captures["source"]
    assert source.source_path is None
    assert source.source_url == "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd13"
    assert source.platform is SourcePlatform.XIAOHONGSHU
    assert source.duration_seconds == 24.0
    assert not captures["video_path"].parent.exists()
    job = client.app.state.store.get_job(captures["job_id"])
    assert "xhs_video_url" not in job.metadata
    client.close()


def test_cancelling_queued_xhs_video_scrubs_url_and_temp_media(tmp_path, monkeypatch):
    client = _configured_xhs_client(tmp_path, monkeypatch)
    client.app.state.job_queue.submit = lambda *_args, **_kwargs: None
    signed_url = "https://sns-video-bd.xhscdn.com/stream.mp4?token=cancel-secret"
    response = client.post(
        "/api/v1/imports/local",
        json={
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd14",
                "title": "待取消视频",
                "text": "",
                "video_url": signed_url,
            },
        },
    )
    assert response.status_code == 201, response.text
    job = client.app.state.store.get_job(response.json()["job"]["id"])
    video_dir = tmp_path / "knowledge-xhs-video-cancel"
    video_dir.mkdir()
    video_path = video_dir / "source.mp4"
    video_path.write_bytes(b"fixture")
    image_path = tmp_path / "staged-cover.jpg"
    image_path.write_bytes(b"cover")
    job.metadata["vision_video_path"] = str(video_path)
    job.metadata["vision_video_is_temp"] = True
    job.metadata["summary_image_path"] = str(image_path)
    job.metadata["summary_image_is_temp"] = True
    client.app.state.store.save_job(job)

    cancelled = client.post(f"/api/v1/jobs/{job.id}/cancel")

    assert cancelled.status_code == 200, cancelled.text
    assert "cancel-secret" not in cancelled.text
    assert not video_dir.exists()
    assert not image_path.exists()
    stored = client.app.state.store.get_job(job.id)
    assert "xhs_video_url" not in stored.metadata
    assert "vision_video_path" not in stored.metadata
    assert "vision_video_is_temp" not in stored.metadata
    client.close()


def test_cancelling_active_xhs_video_defers_media_cleanup_until_worker_exit(tmp_path, monkeypatch):
    client = _configured_xhs_client(tmp_path, monkeypatch)
    client.app.state.job_queue.submit = lambda *_args, **_kwargs: None
    response = client.post(
        "/api/v1/imports/local",
        json={
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd15",
                "title": "正在取材的视频",
                "text": "",
                "video_url": "https://sns-video-bd.xhscdn.com/stream.mp4?token=active-secret",
            },
        },
    )
    assert response.status_code == 201, response.text
    job_id = response.json()["job"]["id"]
    job = client.app.state.store.get_job(job_id)
    video_dir = tmp_path / "knowledge-xhs-video-active"
    video_dir.mkdir()
    video_path = video_dir / "source.mp4"
    video_path.write_bytes(b"fixture")
    job.metadata["vision_video_path"] = str(video_path)
    job.metadata["vision_video_is_temp"] = True
    client.app.state.store.save_job(job)
    monkeypatch.setattr(client.app.state.job_queue, "active_job_id", lambda: job_id)

    cancelled = client.post(f"/api/v1/jobs/{job_id}/cancel")

    assert cancelled.status_code == 200, cancelled.text
    assert video_dir.exists()
    stored = client.app.state.store.get_job(job_id)
    assert stored.metadata["vision_video_path"] == str(video_path)
    assert stored.metadata["vision_video_is_temp"] is True

    assert client.app.state.workflow._cleanup_vision_video(stored) is True
    client.app.state.store.save_job(stored)
    assert not video_dir.exists()
    assert "vision_video_path" not in stored.metadata
    assert "vision_video_is_temp" not in stored.metadata
    client.close()
