from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from app.adapters.vision import download
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


@pytest.fixture
def http_video(monkeypatch):
    requests = []
    config = {"total": 100_000, "cut": 99_000, "drop_count": 1}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            range_header = self.headers.get("Range")
            start = int(range_header.removeprefix("bytes=").split("-")[0]) if range_header else 0
            requests.append(start)
            total = config["total"]
            self.send_response(206 if range_header else 200)
            if range_header:
                self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(total - start))
            self.send_header("Connection", "close")
            self.end_headers()
            end = max(config["cut"], start + 1) if len(requests) <= config["drop_count"] else total
            self.wfile.write(b"x" * max(0, end - start))
            self.close_connection = True

        def log_message(self, *args):
            pass

    class FixtureYoutubeDL(YoutubeDL):
        def extract_info(self, url, download=True, **kwargs):
            assert download is False
            return {
                "id": "local-fixture", "title": "local-fixture", "extractor": "fixture",
                "formats": [{
                    "format_id": "480", "url": url, "ext": "mp4", "protocol": "http",
                    "height": 480, "vcodec": "avc1", "acodec": "none",
                }],
            }

    monkeypatch.setattr(download, "YoutubeDL", FixtureYoutubeDL)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/video.mp4", config, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_resumes_after_99_percent_short_read(http_video, tmp_path):
    url, config, requests = http_video
    result = download.download_video(url, tmp_path)
    assert result.status == "downloaded"
    assert result.downloaded_bytes == config["total"]
    assert result.video_path.read_bytes() == b"x" * config["total"]
    assert requests[0] == 0
    assert len(requests) == 2
    assert 0 < requests[1] < config["total"]
    assert not list(tmp_path.glob("*.part"))


def test_persistent_short_read_stops_after_three_retries(http_video, tmp_path):
    url, config, requests = http_video
    config["drop_count"] = 10
    with pytest.raises(DownloadError):
        download.download_video(url, tmp_path)
    assert requests[0] == 0
    assert len(requests) == 4
    assert all(0 < start < config["total"] for start in requests[1:])
    assert requests[1:] == sorted(set(requests[1:]))


def test_cancel_interrupts_http_download_without_retry(http_video, tmp_path):
    url, _, requests = http_video
    with pytest.raises(DownloadError, match="cancelled"):
        download.download_video(url, tmp_path, should_cancel=lambda: bool(requests))
    assert requests == [0]


def test_resume_combines_existing_partial_with_received_bytes_for_real_limit(http_video, tmp_path):
    url, config, requests = http_video
    limit = download.MAX_VISION_DOWNLOAD_BYTES
    offset = limit - 1024
    config.update(total=limit + 2048, drop_count=0)
    part = tmp_path / "video.mp4.part"
    with part.open("wb") as stream:
        stream.truncate(offset)
    result = download.download_video(url, tmp_path)
    assert result.status == "skipped_oversize"
    assert requests == [offset]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("scenario", ("persistent", "oversize"))
def test_http_download_failure_cleans_workspace_and_keeps_text_summary(
    http_video, tmp_path, monkeypatch, scenario,
):
    from pathlib import Path

    from app.adapters.sources.prepared import PreparedSource
    from app.db.store import SQLiteStore
    from app.domain.jobs import JobState
    from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform, Transcript, TranscriptSegment
    from app.workflows import analyze

    url, config, requests = http_video
    workspace_paths = []

    def local_download(operation, args, workspace, *, should_cancel):
        assert operation == "download"
        workspace_paths.append(workspace)
        if scenario == "persistent":
            config["drop_count"] = 10
        else:
            limit = download.MAX_VISION_DOWNLOAD_BYTES
            config.update(total=limit + 2048, drop_count=0)
            destination = Path(args[1])
            destination.mkdir()
            with (destination / "video.mp4.part").open("wb") as stream:
                stream.truncate(limit - 1024)
        return download.download_video(*args, should_cancel=should_cancel)

    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    workflow = analyze.AnalysisWorkflow(store, tmp_path / "archive")
    monkeypatch.setattr(analyze, "run_vision_source_isolated", local_download)
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    monkeypatch.setattr(workflow, "_generate_introduction_with_ai", lambda *args: "简介")
    monkeypatch.setattr(
        workflow, "_summarize_with_ai",
        lambda *args, **kwargs: analyze.SummaryResult("完成", "完成", ()),
    )
    source = PreparedSource(
        kind=ContentKind.VIDEO, title="断流恢复测试", content_hash=f"vision-retry-{scenario}",
        source_path=None, source_url=url, acquisition_method="local_fixture", duration_seconds=20,
        platform=SourcePlatform.BILIBILI,
        transcript=Transcript("zh-CN", "asr", "cloud", (TranscriptSegment(0, 20, "已有转写。"),)),
    )
    _, _, job = workflow.submit(source, AnalysisSettings(model="test-model", vision_enabled=True))
    workflow.run(job.id, source.transcript)

    finished = store.get_job(job.id)
    assert finished.state is JobState.COMPLETED
    assert finished.metadata["vision"] == ("failed" if scenario == "persistent" else "skipped_oversize")
    assert len(requests) == (4 if scenario == "persistent" else 1)
    assert len(workspace_paths) == 1 and not workspace_paths[0].exists()
