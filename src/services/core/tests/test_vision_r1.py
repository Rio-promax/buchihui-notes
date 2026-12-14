from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app.adapters.sources import bilibili, link
from app.adapters.sources.prepared import PreparedSource
from app.adapters.vision import (
    bilibili_videoshot,
    download as vision_download,
    fingerprint,
    frames,
    probe,
    score,
)
from app.api.main import create_app
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows.analyze import AnalysisWorkflow
from app.adapters.vision import worker as vision_worker


def _frame(color: tuple[int, int, int]) -> bytes:
    return Image.new("RGB", (64, 36), color).tobytes()


def test_probe_media_reads_video_and_audio_metadata(monkeypatch) -> None:
    payload = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 640,
                "height": 360,
                "avg_frame_rate": "30000/1001",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"duration": "12.5"},
    }
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    monkeypatch.setattr(probe, "resolve_ffmpeg_binary", lambda name: f"{name}.exe")

    result = probe.probe_media("clip.mp4")

    assert result.duration_seconds == 12.5
    assert (result.width, result.height, result.video_codec) == (640, 360, "h264")
    assert result.frame_rate == 30000 / 1001
    assert result.has_audio is True
    assert calls[0][0] == "ffprobe.exe"
    assert "-show_streams" in calls[0] and "-show_format" in calls[0]


def test_raw_frame_reader_uses_ffmpeg_rgb64_by36_pipe(monkeypatch) -> None:
    frame = _frame((20, 30, 40))
    calls = []

    class FakeProcess:
        def __init__(self, command, **kwargs):
            calls.append(command)
            self.stdout = io.BytesIO(frame + frame)
            self.stderr = io.BytesIO()

        def poll(self):
            return 0 if self.stdout.tell() == len(frame) * 2 else None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(frames.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(frames, "resolve_ffmpeg_binary", lambda _name: "ffmpeg.exe")

    assert list(frames.iter_rgb_frames("clip.mp4", fps=1)) == [frame, frame]
    command = calls[0]
    assert command[0] == "ffmpeg.exe"
    assert "fps=1" in command[command.index("-vf") + 1]
    assert "scale=64:36" in command[command.index("-vf") + 1]
    assert command[command.index("-pix_fmt") + 1] == "rgb24"
    assert "pipe:1" in command


def test_hsv_score_compensates_small_frame_translation() -> None:
    before = Image.new("RGB", (64, 36), "black")
    before.paste("white", (20, 10, 36, 26))
    after = Image.new("RGB", (64, 36), "black")
    after.paste("white", (24, 10, 40, 26))

    result = score.score_frame_pair(before.tobytes(), after.tobytes())

    assert result.raw_score > 0
    assert result.motion_compensated_score < result.raw_score
    assert score.is_black_frame(_frame((0, 0, 0))) is True
    assert score.is_black_frame(_frame((80, 80, 80))) is False


def test_frame_fingerprint_is_stable_and_distinguishes_content() -> None:
    first = Image.new("RGB", (64, 36), "black")
    second = first.copy()
    second.paste("white", (0, 0, 32, 36))

    first_hash = fingerprint.image_difference_hash(first)

    assert fingerprint.image_difference_hash(first.copy()) == first_hash
    assert fingerprint.hamming_distance(first_hash, fingerprint.image_difference_hash(second)) > 0


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_bilibili_videoshot_uses_requested_cid_and_accepts_five_second_gap() -> None:
    calls = []

    class FakeClient:
        def get(self, url, *, params, headers, timeout):
            calls.append((url, params, timeout))
            return _Response({"code": 0, "data": {"index": [0, 0, 5, 10], "image": ["sheet.jpg"]}})

    result = bilibili_videoshot.inspect_videoshot("BVtest", 222, client=FakeClient())

    assert result.trusted is True
    assert result.average_interval_seconds == 5
    assert result.frame_count == 3
    assert result.timestamps == (0.0, 5.0, 10.0)
    assert calls[0][1] == {"bvid": "BVtest", "cid": 222, "index": 1}


def test_bilibili_videoshot_rejects_sparse_or_failed_responses() -> None:
    class SparseClient:
        def get(self, *_args, **_kwargs):
            return _Response({"code": 0, "data": {"index": [0, 5.01, 10.02], "image": ["a", "b"]}})

    class FailedClient:
        def get(self, *_args, **_kwargs):
            raise RuntimeError("HTTP 429")

    assert not bilibili_videoshot.inspect_videoshot("BVtest", 1, client=SparseClient()).trusted
    failed = bilibili_videoshot.inspect_videoshot("BVtest", 1, client=FailedClient())
    assert failed.trusted is False
    assert failed.image_urls == ()


def test_selector_prefers_h264_under_480_before_higher_or_av1() -> None:
    from yt_dlp import YoutubeDL

    formats = [
        {"format_id": "144", "url": "u", "vcodec": "h264", "acodec": "none", "height": 144},
        {"format_id": "360-h264", "url": "u", "vcodec": "avc1", "acodec": "none", "height": 360},
        {"format_id": "480-av1", "url": "u", "vcodec": "av01.0.08M.08", "acodec": "none", "height": 480},
        {"format_id": "480-h264", "url": "u", "vcodec": "avc1", "acodec": "none", "height": 480},
        {"format_id": "720-h264", "url": "u", "vcodec": "avc1", "acodec": "none", "height": 720},
    ]
    with YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        selected = vision_download.select_video_format(ydl, {"formats": formats})

    assert selected["format_id"] == "480-h264"


def test_download_progress_hook_cuts_off_over_limit_and_removes_partial(tmp_path, monkeypatch) -> None:
    partial_dir = tmp_path / "knowledge-vision-download"
    partial_dir.mkdir()
    partial = partial_dir / "video.mp4.part"
    unrelated = partial_dir / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")

    class FakeYDL:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, *, download):
            assert download is False
            return {"id": "clip", "formats": [{"format_id": "360", "filesize": None}]}

        def build_format_selector(self, _selector):
            return lambda _ctx: [{"format_id": "360", "filesize": None}]

        def process_ie_result(self, info, *, download):
            assert download is True
            partial.write_bytes(b"partial")
            self.options["progress_hooks"][0](
                {"status": "downloading", "downloaded_bytes": vision_download.MAX_VISION_DOWNLOAD_BYTES + 1,
                 "filename": str(partial)}
            )
            raise AssertionError("the size hook should stop this download")

    monkeypatch.setattr(vision_download, "YoutubeDL", FakeYDL)

    result = vision_download.download_video("https://example.test/video", partial_dir)

    assert result.status == "skipped_oversize"
    assert partial_dir.exists()
    assert not partial.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_download_preflights_known_oversize_in_same_session(tmp_path, monkeypatch) -> None:
    partial_dir = tmp_path / "knowledge-vision-preflight"
    partial_dir.mkdir()
    partial = partial_dir / "video.mp4.part"
    partial.write_bytes(b"old partial")
    unrelated = partial_dir / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")

    class FakeYDL:
        def __init__(self, options):
            self.options = options
            self.download_started = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, _url, *, download):
            assert download is False
            return {
                "id": "clip",
                "formats": [{"format_id": "360", "filesize": vision_download.MAX_VISION_DOWNLOAD_BYTES + 1}],
            }

        def build_format_selector(self, _selector):
            return lambda _ctx: [
                {"format_id": "360", "filesize": vision_download.MAX_VISION_DOWNLOAD_BYTES + 1}
            ]

        def process_ie_result(self, _info, *, download):
            self.download_started = download
            raise AssertionError("known oversize must not start a download")

    fake_ydl = FakeYDL({})
    monkeypatch.setattr(vision_download, "YoutubeDL", lambda _options: fake_ydl)

    result = vision_download.download_video("https://example.test/video", partial_dir)

    assert result.status == "skipped_oversize"
    assert fake_ydl.download_started is False
    assert not partial.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def _video_html(*, bvid: str, cid: int, pages: str = "") -> str:
    return f'''<script>window.__INITIAL_STATE__={{"bvid":"{bvid}","videoData":{{"title":"教程","bvid":"{bvid}","cid":{cid},"duration":10,"desc":"足够长的公开视频介绍，包含当前视频的上下文和学习目标。"{pages}}}}};</script>'''


def test_single_and_multi_page_sources_keep_current_bvid_and_cid(monkeypatch) -> None:
    monkeypatch.setattr(
        link,
        "fetch_public_page",
        lambda url: link.PublicPage(url, _video_html(bvid="BVsingle123", cid=111)),
    )
    monkeypatch.setattr(
        "app.adapters.sources.bilibili.fetch_video_subtitle",
        lambda bvid, cid, cookie=None: (
            "zh-CN",
            [bilibili.SubtitleCue(0, 10, f"{bvid} {cid} 的字幕内容")],
        ),
    )
    single = link.prepare_link_import(
        url="https://www.bilibili.com/video/BVsingle123", title=None, language="zh-CN"
    )
    assert (single.source_bvid, single.source_cid) == ("BVsingle123", 111)

    multi_html = _video_html(
        bvid="BVmulti123",
        cid=111,
        pages=',"pages":[{"cid":111,"page":1,"part":"第一集","duration":10},{"cid":222,"page":2,"part":"第二集","duration":10}]',
    )
    monkeypatch.setattr(link, "fetch_public_page", lambda url: link.PublicPage(url, multi_html))
    sources = link.prepare_link_imports(
        url="https://www.bilibili.com/video/BVmulti123", title=None, language="zh-CN"
    )

    assert [(item.source_bvid, item.source_cid) for item in sources] == [
        ("BVmulti123", 111),
        ("BVmulti123", 222),
    ]


def test_analysis_job_persists_bilibili_identifiers_and_vision_availability(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(vision_worker.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    workflow: AnalysisWorkflow = app.state.workflow
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title="B站分集",
        transcript=None,
        content_hash="bvid-cid-test",
        source_path=None,
        source_url="https://www.bilibili.com/video/BVtest?p=2",
        acquisition_method="public_page",
        platform=SourcePlatform.BILIBILI,
        source_bvid="BVtest",
        source_cid=222,
    )
    monkeypatch.setattr("app.workflows.analyze.resolve_ffmpeg_binary", lambda _name: "found.exe")

    _content, _run, job = workflow.submit(source, AnalysisSettings(model="test-model", vision_enabled=True))

    assert job.metadata["source_bvid"] == "BVtest"
    assert job.metadata["source_cid"] == 222
    assert job.metadata["vision"] == "queued"


def test_workflow_startup_removes_stale_vision_temp_directories(tmp_path, monkeypatch) -> None:
    temp_root = tmp_path / "temp"
    stale = temp_root / "knowledge-vision-stale"
    stale.mkdir(parents=True)
    (stale / "partial.mp4").write_bytes(b"partial")
    monkeypatch.setattr(vision_worker.tempfile, "gettempdir", lambda: str(temp_root))

    AnalysisWorkflow(store=None, archive_root=tmp_path / "archive")

    assert not stale.exists()


def test_vision_operation_lock_is_shared_across_workflows(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(vision_worker.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    first = AnalysisWorkflow(store=None, archive_root=tmp_path / "first")
    second = AnalysisWorkflow(store=None, archive_root=tmp_path / "second")

    assert first.vision_operation_lock is second.vision_operation_lock
