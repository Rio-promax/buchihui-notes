from __future__ import annotations

import json
import logging
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.adapters.sources.prepared import PreparedSource
from app.adapters.sources import bilibili
from app.adapters.sources.xiaohongshu import XhsVideoDownloadError
from app.adapters.vision import bilibili_videoshot, download, frames, pack, sheet
from app.api import main as main_mod
from app.api.main import create_app
from app.api.schemas import (
    LinkImportRequest,
    LinkQueryConfirmRequest,
    LinkQueryRequest,
    LinksImportRequest,
    LocalImportRequest,
    MobileIntakeRequest,
    ResummarizeRequest,
    ScanImportRequest,
    XhsNoteSourceRequest,
)
from app.domain.models import ContentKind, SourcePlatform
from app.knowledge.transcript import transcript_from_text

UI_SOURCE = (Path(__file__).resolve().parents[1] / "app" / "ui" / "app.js").read_text(encoding="utf-8")


def test_vision_flag_is_limited_to_approved_outer_contracts() -> None:
    allowed = {
        LinkQueryConfirmRequest,
        LocalImportRequest,
        ResummarizeRequest,
        LinkImportRequest,
        LinksImportRequest,
        ScanImportRequest,
    }
    declared = {
        model
        for model in (
            LocalImportRequest,
            ResummarizeRequest,
            LinkImportRequest,
            LinksImportRequest,
            ScanImportRequest,
            MobileIntakeRequest,
            LinkQueryRequest,
            LinkQueryConfirmRequest,
            XhsNoteSourceRequest,
        )
        if "vision_enabled" in model.model_fields
    }
    assert declared == allowed


def test_intake_ui_freezes_vision_through_link_confirmation() -> None:
    intake_submit = UI_SOURCE.split("async function intakeSubmit()", 1)[1].split("async function ", 1)[0]
    submit_links = UI_SOURCE.split("async function submitIntakeLinks(urls, settings, xhsNotes)", 1)[1].split("async function ", 1)[0]

    assert 'requestImportSettings({ showVision: linksMayContainVideo(urls, xhsNotes) })' in intake_submit
    assert "return submitIntakeLinks(urls, settings, xhsNotes)" in intake_submit
    assert 'post("/imports/query/confirm"' in submit_links
    assert "...settings" in submit_links
    assert "startXhsLinkImport(xhsUrls, { settings, notes: xhsNotes })" in submit_links


def test_download_video_uses_bilibili_cookie_playlist_off_and_full_format_ladder(
    tmp_path: Path, monkeypatch
) -> None:
    captured: dict[str, object] = {}
    output = tmp_path / "video.mp4"

    class FakeYoutubeDL:
        def __init__(self, options):
            captured["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def build_format_selector(selector):
            captured["selector"] = selector
            return lambda context: context["formats"]

        @staticmethod
        def extract_info(_url, *, download):
            assert download is False
            return {"formats": [{"format_id": "single", "height": 360, "filesize": 12}]}

        @staticmethod
        def process_ie_result(_info, *, download):
            assert download is True
            output.write_bytes(b"video")
            return {"filepath": str(output)}

    monkeypatch.setattr(download, "YoutubeDL", FakeYoutubeDL)
    result = download.download_video(
        "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
        tmp_path,
        cookie="SESSDATA=fixture-cookie",
    )

    expected_selector = (
        "bestvideo[height<=480][vcodec!^=av01][vcodec!^=av1]/"
        "bestvideo[height<=480]/"
        "worstvideo[height>=360][vcodec!^=av01][vcodec!^=av1]/"
        "worstvideo[height>=360]/worstvideo/worst"
    )
    options = captured["options"]
    assert download.MAX_VISION_DOWNLOAD_BYTES == 262_144_000
    assert captured["selector"] == expected_selector
    assert options["format"] == expected_selector
    assert options["noplaylist"] is True
    assert options["http_headers"]["Cookie"] == "SESSDATA=fixture-cookie"
    assert result.video_path == output


def test_bilibili_videoshot_requests_reuse_authenticated_session_headers(monkeypatch) -> None:
    from types import SimpleNamespace

    captured: list[dict[str, object]] = []
    image = BytesIO()
    Image.new("RGB", (4, 2), "#24364a").save(image, format="PNG")
    image_bytes = image.getvalue()
    payload = {
        "code": 0,
        "data": {
            "index": [0, 5],
            "image": ["https://i0.hdslb.com/sheet.jpg"],
            "img_x_len": 2,
            "img_y_len": 1,
            "img_x_size": 2,
            "img_y_size": 2,
        },
    }

    class FakeResponse:
        content = image_bytes

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return payload

    class FakeClient:
        @staticmethod
        def get(url, **kwargs):
            captured.append({"url": url, **kwargs})
            return FakeResponse()

    class FakeScorer:
        def __init__(self, **_kwargs):
            pass

        @staticmethod
        def score(*_args, **_kwargs):
            return SimpleNamespace(score=0)

    cookie = "SESSDATA=fixture-cookie"
    monkeypatch.setattr(bilibili_videoshot, "FrameScorer", FakeScorer)
    monkeypatch.setattr(bilibili_videoshot, "get_shared_http_client", lambda: FakeClient())
    probe = bilibili_videoshot.inspect_videoshot("BVfixture", 42, cookie=cookie, client=FakeClient())
    assert probe.trusted is True
    assert bilibili_videoshot.sample_videoshot(probe, cookie=cookie, should_cancel=lambda: False) == 1.0

    assert len(captured) == 2
    for request in captured:
        headers = request["headers"]
        assert headers["Cookie"] == cookie
        assert headers["Referer"] == "https://www.bilibili.com/"
        assert headers["Accept-Encoding"] == "gzip, deflate"
        assert headers["User-Agent"] == bilibili.USER_AGENT


def test_bilibili_video_download_handoff_passes_session_cookie(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from threading import Event

    from app.workflows import analyze
    from app.workflows.analyze import AnalysisWorkflow

    workflow = object.__new__(AnalysisWorkflow)
    workflow.store = SimpleNamespace(get_bilibili_session_cookie=lambda: "SESSDATA=fixture-cookie")
    job = SimpleNamespace(metadata={"source_platform": SourcePlatform.BILIBILI.value})
    captured: list[tuple[object, ...]] = []
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda _name: "ffmpeg.exe")
    monkeypatch.setattr(
        analyze,
        "run_vision_source_isolated",
        lambda operation, args, *_rest, **_kwargs: captured.append((operation, *args))
        or SimpleNamespace(status="skipped_oversize", video_path=None),
    )

    result = workflow._prepare_vision_input(
        job, None, "https://www.bilibili.com/video/BVfixture", tmp_path, Event()
    )

    assert result.status == "skipped_oversize"
    assert captured == [(
        "download",
        "https://www.bilibili.com/video/BVfixture",
        tmp_path / "download",
        "SESSDATA=fixture-cookie",
    )]


def test_portrait_frame_extraction_uses_36_by_64(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeProcess:
        def __init__(self):
            self.stdout = BytesIO(bytes(36 * 64 * 3))
            self.stderr = BytesIO()

        def wait(self):
            return 0

        def poll(self):
            return 0

    def fake_popen(command, **_kwargs):
        captured["command"] = command
        return FakeProcess()

    monkeypatch.setattr(frames, "resolve_ffmpeg_binary", lambda _name: "ffmpeg.exe")
    monkeypatch.setattr(frames.subprocess, "Popen", fake_popen)

    extracted = list(frames.iter_rgb_frames("portrait.mp4", width=36, height=64))

    assert len(extracted) == 1
    assert len(extracted[0]) == 36 * 64 * 3
    command = captured["command"]
    assert "scale=36:64:flags=fast_bilinear" in " ".join(command)


def test_portrait_storyboard_fills_vertical_canvas_without_letterboxing(tmp_path: Path) -> None:
    candidate = pack.FrameCandidate(
        0,
        10,
        5,
        "medium",
        image=Image.new("RGB", (720, 1280), "#172638"),
        portrait=True,
    )

    plans = pack.pack_candidates([candidate], duration_seconds=10)
    output = sheet.render_storyboard(plans, tmp_path)

    with Image.open(output.image_paths[0]) as rendered:
        assert rendered.size == (450, 798)
    frame = output.manifest["sheets"][0]["frames"][0]
    assert frame["frame_size"] == [224, 398]
    assert output.manifest["visual_config"]["canvas_by_orientation"]["portrait"] == [450, 798]
    assert sheet.VISION_ALGO_VERSION != "vision-r4-3"


def test_local_video_upload_hands_off_temp_path_without_exposing_it(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'local-upload.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    app.state.store.set_setting("summary_provider", "openai")
    app.state.store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "fixture-key")
    app.state.store.set_setting("summary_model", "fixture-model")
    monkeypatch.setattr(app.state.job_queue, "submit", lambda *_args, **_kwargs: None)
    transcript = transcript_from_text("离线视频正文证据", language="zh")
    monkeypatch.setattr(
        main_mod,
        "prepare_local_import",
        lambda **kwargs: PreparedSource(
            kind=ContentKind.VIDEO,
            title="受控视频",
            transcript=transcript,
            content_hash="fixture-video-hash",
            source_path=kwargs["source_path"],
            source_url=None,
            acquisition_method="local_file",
            platform=SourcePlatform.LOCAL,
        ),
    )

    client = TestClient(app)
    response = client.post(
        "/api/v1/imports/local-file?vision_enabled=true",
        headers={"X-File-Name": "controlled.mp4"},
        content=b"offline-video-fixture",
    )

    assert response.status_code == 201, response.text
    job = app.state.store.get_job(response.json()["job"]["id"])
    video_path = Path(job.metadata["vision_video_path"])
    assert video_path.is_file()
    assert video_path.read_bytes() == b"offline-video-fixture"
    assert job.metadata["vision_video_is_temp"] is True
    assert job.metadata["source_path"] is None
    assert "vision_video_path" not in response.text
    assert str(video_path) not in response.text
    diagnostics = client.get(f"/api/v1/jobs/{job.id}/diagnostics")
    assert diagnostics.status_code == 200
    assert "vision_video_path" not in diagnostics.text
    assert str(video_path) not in diagnostics.text
    bundle = client.post("/api/v1/diagnostics/export")
    assert bundle.status_code == 200
    with ZipFile(BytesIO(bundle.content)) as archive:
        bundle_text = b"\n".join(archive.read(name) for name in archive.namelist())
    assert b"vision_video_path" not in bundle_text
    assert str(video_path).encode("utf-8") not in bundle_text
    client.close()


def test_temporary_handoff_never_deletes_local_import_source(tmp_path: Path) -> None:
    from app.workflows.analyze import AnalysisWorkflow

    original = tmp_path / "user-original.mp4"
    original.write_bytes(b"user-owned-source")
    job = SimpleNamespace(metadata={
        "source_path": str(original),
        "vision_video_path": str(original),
        "vision_video_is_temp": True,
    })

    changed = AnalysisWorkflow._cleanup_vision_video(object.__new__(AnalysisWorkflow), job)

    assert changed is True
    assert original.read_bytes() == b"user-owned-source"
    assert "vision_video_path" not in job.metadata
    assert "vision_video_is_temp" not in job.metadata


def test_failed_temporary_video_cleanup_keeps_retry_path(tmp_path: Path, monkeypatch) -> None:
    from app.workflows import analyze
    from app.workflows.analyze import AnalysisWorkflow

    video_dir = tmp_path / "knowledge-xhs-video-locked"
    video_dir.mkdir()
    video_path = video_dir / "source.mp4"
    video_path.write_bytes(b"fixture")
    job = SimpleNamespace(metadata={
        "vision_video_path": str(video_path),
        "vision_video_is_temp": True,
    })
    monkeypatch.setattr(analyze, "cleanup_xhs_video", lambda _path: None)

    changed = AnalysisWorkflow._cleanup_vision_video(object.__new__(AnalysisWorkflow), job)

    assert changed is False
    assert video_path.is_file()
    assert job.metadata["vision_video_path"] == str(video_path)
    assert job.metadata["vision_video_is_temp"] is True


def test_download_cleanup_warning_does_not_log_video_path(tmp_path: Path, monkeypatch, caplog) -> None:
    from threading import Event, Lock

    from app.workflows import analyze
    from app.workflows.analyze import AnalysisWorkflow
    monkeypatch.setattr(analyze.logger, "disabled", False)

    workflow = object.__new__(AnalysisWorkflow)
    workflow.vision_operation_lock = Lock()
    workflow._assert_current_attempt = lambda _job: None
    workspace = tmp_path
    download_dir = workspace / "download"
    download_dir.mkdir()
    video_path = download_dir / "private-video-path.mp4"
    video_path.write_bytes(b"fixture")
    probe = SimpleNamespace(
        duration_seconds=10.0, rough_cut_count=1, width=720, height=1280,
    )

    def render_failure(*_args, **_kwargs):
        raise RuntimeError("render failed")

    monkeypatch.setattr(analyze, "run_storyboard_isolated", render_failure)
    original_unlink = Path.unlink

    def denied_unlink(path, *args, **kwargs):
        if path == video_path:
            raise PermissionError(f"denied {path}")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", denied_unlink)
    with caplog.at_level(logging.WARNING, logger=analyze.__name__):
        with pytest.raises(RuntimeError, match="render failed"):
            workflow._render_vision_storyboard(
                SimpleNamespace(), video_path, probe, workspace, Event(),
            )

    assert "Could not remove temporary vision video" in caplog.text
    assert str(video_path) not in caplog.text
    assert video_path.name not in caplog.text


def test_legacy_xhs_article_reimported_as_video_preserves_body_and_consumes_signed_url(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-video.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    app.state.store.set_setting("summary_provider", "openai")
    app.state.store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "fixture-key")
    app.state.store.set_setting("summary_model", "fixture-model")
    queued: dict[str, object] = {}
    monkeypatch.setattr(
        app.state.job_queue,
        "submit",
        lambda job_id, transcript, runner: queued.update(
            job_id=job_id, transcript=transcript, runner=runner
        ),
    )
    downloaded = tmp_path / "knowledge-xhs-video-fixture" / "source.mp4"
    downloaded.parent.mkdir()
    downloaded.write_bytes(b"offline-xhs-video")
    canonical_url = "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12"
    legacy_content = app.state.store.create_content(
        kind=ContentKind.ARTICLE,
        title="旧版正文视频笔记",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url=canonical_url,
        content_hash="legacy-xhs-body-hash",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    monkeypatch.setattr(main_mod, "download_xhs_video", lambda _url: downloaded)
    monkeypatch.setattr(main_mod, "probe_media_duration", lambda _path: 12.0)
    audio_path = tmp_path / "knowledge-asr-audio" / "source.wav"
    audio_path.parent.mkdir()
    audio_path.write_bytes(b"offline-audio")
    monkeypatch.setattr(
        main_mod,
        "import_media_file",
        lambda *_args, **_kwargs: PreparedSource(
            kind=ContentKind.VIDEO,
            title="正文视频笔记",
            transcript=None,
            content_hash="video-hash",
            source_path=str(downloaded),
            source_url=downloaded.as_uri(),
            acquisition_method="local_media_extracted_audio",
            duration_seconds=12.0,
            audio_path=str(audio_path),
            audio_is_temp=True,
        ),
    )
    captured: dict[str, object] = {}

    def capture_acquisition(job_id, transcript, *, acquire_source):
        acquired = acquire_source(app.state.store.get_job(job_id), transcript)
        captured["source"] = acquired
        captured["job"] = app.state.store.get_job(job_id)

    monkeypatch.setattr(app.state.workflow, "run", capture_acquisition)
    signed_url = "https://sns-video-bd.xhscdn.com/path/clip.mp4?signature=offline-secret"
    response = TestClient(app).post(
        "/api/v1/imports/local",
        json={
            "vision_enabled": True,
            "duplicate_action": "reuse",
            "xiaohongshu_source": {
                "url": canonical_url + "?xsec_token=page-secret",
                "title": "正文视频笔记",
                "text": "保留这段小红书正文材料。",
                "video_url": signed_url,
            },
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["content"]["id"] != legacy_content.id
    assert app.state.store.get_content(legacy_content.id).kind is ContentKind.ARTICLE
    assert app.state.store.get_content(response.json()["content"]["id"]).kind is ContentKind.VIDEO
    assert signed_url not in response.text
    assert response.json()["content"]["canonical_url"] == (
        "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12"
    )
    assert "vision_video_path" not in response.text
    assert app.state.store.get_analysis_run(response.json()["run"]["id"]).settings_snapshot["vision_enabled"] is True
    queued["runner"](queued["job_id"], queued["transcript"])
    acquired = captured["source"]
    assert acquired.kind is ContentKind.VIDEO
    assert acquired.audio_path == str(audio_path)
    assert acquired.audio_is_temp is True
    caption = captured["job"].metadata["xhs_caption_transcript"]
    assert "保留这段小红书正文材料。" in " ".join(
        segment["text"] for segment in caption["segments"]
    )
    stored_job = captured["job"]
    assert stored_job.metadata["xhs_video_note"] is True
    assert stored_job.metadata["vision_video_path"] == str(downloaded)
    assert stored_job.metadata["vision_video_is_temp"] is True
    assert "xhs_video_url" not in stored_job.metadata


@pytest.mark.parametrize("transcript", ["原始笔记正文保留。", None])
def test_xhs_video_resummarize_reports_missing_storyboard_when_requested(
    tmp_path: Path, monkeypatch, transcript
) -> None:
    from app.domain.models import AnalysisSettings

    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-resummarize.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    store = app.state.store
    store.set_setting("summary_provider", "openai")
    store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    store.set_setting("summary_api_key", "fixture-key")
    store.set_setting("summary_model", "fixture-model")
    app.state.job_queue.submit = lambda *_args, **_kwargs: None
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="小红书正文视频",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd12",
        content_hash="xhs-body-hash",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    _run, previous_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    previous_job.metadata["archive_path"] = str(tmp_path / "invalid-or-missing-archive")
    previous_job.metadata["xhs_video_note"] = True
    previous_job.metadata["xhs_voiceover_available"] = False
    store.save_job(previous_job)
    store.upsert_summary(content.id, "旧总结", transcript_text=transcript)
    monkeypatch.setattr(
        main_mod,
        "download_xhs_video",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("resummarize must not redownload")),
    )

    response = TestClient(app).post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": True},
    )

    if transcript is None:
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "resummarize_source_unavailable"
    else:
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["content"]["id"] == content.id
        assert result["job"]["xhs_video_material"]["vision_status"] == "unavailable"
        assert result["job"]["xhs_video_material"]["video_status"] == "unavailable"
        assert store.get_analysis_run(result["run"]["id"]).settings_snapshot["vision_enabled"] is False
        assert store.get_transcript_text(content.id) == transcript


def test_pure_xhs_video_resummarize_reuses_archived_storyboard_and_keeps_video_flags(
    tmp_path: Path, monkeypatch,
) -> None:
    from app.adapters.vision.sheet import VISION_ALGO_VERSION, current_visual_config
    from app.domain.models import AnalysisSettings

    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-resummarize-visual.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    store = app.state.store
    store.set_setting("summary_provider", "openai")
    store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    store.set_setting("summary_api_key", "fixture-key")
    store.set_setting("summary_model", "fixture-model")
    app.state.job_queue.submit = lambda *_args, **_kwargs: None
    content = store.create_content(
        kind=ContentKind.VIDEO,
        title="纯画面小红书视频",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd13",
        content_hash=None,
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "valid-archive"
    storyboard_dir = archive / "storyboard"
    storyboard_dir.mkdir(parents=True)
    (storyboard_dir / "sheet_01.jpg").write_bytes(b"storyboard-sheet")
    (archive / "storyboard.json").write_text(json.dumps({
        "algo_ver": VISION_ALGO_VERSION,
        "visual_config": current_visual_config(),
        "sheets": [{
            "sheet_no": 1,
            "file": "storyboard/sheet_01.jpg",
            "frames": [{
                "sheet_no": 1, "cell_no": 1, "start_seconds": 0.0,
                "end_seconds": 2.0, "capture_seconds": 1.0,
            }],
        }],
    }), encoding="utf-8")
    _run, previous_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    previous_job.metadata.update({
        "archive_path": str(archive),
        "xhs_video_note": True,
        "xhs_voiceover_available": False,
    })
    store.save_job(previous_job)

    response = TestClient(app).post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": True},
    )

    assert response.status_code == 201, response.text
    assert response.json()["run"]["settings_snapshot"]["vision_enabled"] is True
    assert response.json()["job"]["xhs_video_note"] is True
    assert response.json()["job"]["xhs_voiceover_available"] is False
    assert store.get_transcript_text(content.id) is None


def test_xhs_captioned_video_extracts_audio_when_vision_is_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-video-audio-only.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    app.state.store.set_setting("summary_provider", "openai")
    app.state.store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "fixture-key")
    app.state.store.set_setting("summary_model", "fixture-model")
    queued: dict[str, object] = {}
    monkeypatch.setattr(
        app.state.job_queue,
        "submit",
        lambda job_id, transcript, runner: queued.update(
            job_id=job_id, transcript=transcript, runner=runner
        ),
    )
    downloaded = tmp_path / "knowledge-xhs-video-audio" / "source.mp4"
    downloaded.parent.mkdir()
    downloaded.write_bytes(b"offline-xhs-video")
    audio_path = tmp_path / "knowledge-asr-audio" / "source.wav"
    audio_path.parent.mkdir()
    audio_path.write_bytes(b"offline-audio")
    monkeypatch.setattr(main_mod, "download_xhs_video", lambda _url: downloaded)
    monkeypatch.setattr(main_mod, "probe_media_duration", lambda _path: 12.0)
    monkeypatch.setattr(
        main_mod,
        "import_media_file",
        lambda *_args, **_kwargs: PreparedSource(
            kind=ContentKind.VIDEO,
            title="配文视频",
            transcript=None,
            content_hash="video-hash",
            source_path=str(downloaded),
            source_url=downloaded.as_uri(),
            acquisition_method="local_media_extracted_audio",
            audio_path=str(audio_path),
            audio_is_temp=True,
        ),
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        app.state.workflow,
        "run",
        lambda job_id, transcript, *, acquire_source: captured.update(
            source=acquire_source(app.state.store.get_job(job_id), transcript),
            job=app.state.store.get_job(job_id),
        ),
    )

    response = TestClient(app).post(
        "/api/v1/imports/local",
        json={
            "vision_enabled": False,
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd18",
                "title": "配文视频",
                "text": "保留配文事实。",
                "video_url": "https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
            },
        },
    )

    assert response.status_code == 201, response.text
    queued["runner"](queued["job_id"], queued["transcript"])
    source = captured["source"]
    assert source.kind is ContentKind.VIDEO
    assert source.audio_path == str(audio_path)
    assert source.audio_is_temp is True
    assert captured["job"].metadata["xhs_video_material"] == {
        "video_status": "acquired",
        "asr_status": "pending",
        "vision_status": "off",
        "caption_available": True,
    }
    caption = captured["job"].metadata["xhs_caption_transcript"]
    assert "保留配文事实。" in " ".join(
        segment["text"] for segment in caption["segments"]
    )
    assert "xhs_video_url" not in captured["job"].metadata


def test_xhs_captioned_video_download_failure_requires_reimport(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-video-download-failure.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    app.state.store.set_setting("summary_provider", "openai")
    app.state.store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    app.state.store.set_setting("summary_api_key", "fixture-key")
    app.state.store.set_setting("summary_model", "fixture-model")
    monkeypatch.setattr(
        main_mod,
        "download_xhs_video",
        lambda _url: (_ for _ in ()).throw(XhsVideoDownloadError("network unavailable")),
    )
    monkeypatch.setattr(
        app.state.job_queue,
        "submit",
        lambda job_id, transcript, runner: runner(job_id, transcript),
    )

    client = TestClient(app)
    payload = {
        "submission_item_id": "35b640ef-9fe5-4321-b5c6-72042f803aaa",
        "duplicate_action": "reuse",
        "vision_enabled": False,
        "xiaohongshu_source": {
            "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abce12",
            "title": "配文视频",
            "text": "这段配文不应单独生成总结。",
            "video_url": "https://sns-video-bd.xhscdn.com/stream.mp4?token=fixture",
        },
    }
    response = client.post("/api/v1/imports/local", json=payload)

    assert response.status_code == 201, response.text
    created = response.json()
    job_id = created["job"]["id"]
    content_id = created["content"]["id"]
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["state"] == "failed"
    assert job["failure_type"] == "xhs_video_download_failed"
    assert "重新导入原笔记" in job["failure_suggestion"]
    assert job["xhs_video_material"] == {
        "video_status": "failed",
        "asr_status": "unavailable",
        "vision_status": "off",
        "caption_available": True,
    }
    assert "xhs_video_url" not in app.state.store.get_job(job_id).metadata
    assert app.state.store.list_summary_versions(content_id) == []
    assert client.get(f"/api/v1/contents/{content_id}/result").status_code == 409
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 409

    replay_app = create_app(
        database_url=f"sqlite:///{(tmp_path / 'xhs-video-download-failure.db').as_posix()}",
        archive_root=tmp_path / "archives",
    )
    replay_client = TestClient(replay_app)
    replay = replay_client.post("/api/v1/imports/local", json=payload)
    assert replay.status_code == 201, replay.text
    assert replay.json()["job"]["id"] == job_id
    assert replay.json()["job"]["state"] == "failed"
    assert replay_client.post("/api/v1/imports/local", json={
        **payload, "vision_enabled": True,
    }).status_code == 409

    new_attempt = client.post("/api/v1/imports/local", json={
        **payload, "submission_item_id": "35b640ef-9fe5-4321-b5c6-72042f803aab",
    })
    assert new_attempt.status_code == 201, new_attempt.text
    assert new_attempt.json()["job"]["id"] != job_id
    assert new_attempt.json()["content"]["id"] == content_id
