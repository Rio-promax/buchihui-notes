from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from PIL import ImageDraw

from app.adapters.sources.prepared import PreparedSource
from app.adapters.vision import pack, sheet, tiers
from app.adapters.vision.cuts import CutPoint, VideoScanResult
from app.api.main import create_app
from app.db.store import SQLiteStore
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows import analyze


def test_frame_tier_policy_preserves_three_minimum_sizes() -> None:
    classify = getattr(tiers, "classify_frame_tier", None)
    assert callable(classify)
    assert classify(edge_density=0.02, key_page=False) == "small"
    assert classify(edge_density=0.02, key_page=True) == "medium"
    assert classify(edge_density=0.0583, key_page=True) == "full"
    assert classify(edge_density=0.0745, key_page=True) == "full"
    assert tiers.TIER_SIZES == {
        "small": (200, 115),
        "medium": (398, 224),
        "full": (798, 450),
    }


def test_stable_middle_candidates_land_between_known_cuts() -> None:
    select = getattr(pack, "candidates_from_scan", None)
    assert callable(select)
    scan = VideoScanResult(
        sample_fps=2.0,
        frame_scores=(),
        cut_points=(
            CutPoint(5.0, 90.0, 80.0),
            CutPoint(10.0, 85.0, 75.0),
        ),
        sample_points=(),
    )

    candidates = select(scan, duration_seconds=15.0)

    assert [frame.capture_seconds for frame in candidates] == [2.5, 7.5, 12.5]
    assert all(frame.is_key_page for frame in candidates)


def test_30min_ppt_budget_and_min_cell() -> None:
    candidate_type = getattr(pack, "FrameCandidate", None)
    pack_frames = getattr(pack, "pack_candidates", None)
    assert callable(candidate_type)
    assert callable(pack_frames)
    candidates = [
        candidate_type(
            start_seconds=float(index * 20),
            end_seconds=float(index * 20 + 10),
            capture_seconds=float(index * 20 + 5),
            layout_tier="small",
            priority=1.0,
        )
        for index in range(90)
    ]
    candidates.extend(
        [
            candidate_type(200, 235, 217, "medium", priority=5.0, is_key_page=True),
            candidate_type(650, 680, 665, "full", priority=10.0, is_key_page=True),
        ]
    )

    plans = pack_frames(candidates, duration_seconds=1800.0)

    assert len(plans) <= 8
    assert all(
        tiers.TIER_SIZES[plan.layout_tier][0] >= minimum_width
        and tiers.TIER_SIZES[plan.layout_tier][1] >= minimum_height
        for plan in plans
        for minimum_width, minimum_height in ((200, 115),)
    )
    assert any(plan.layout_tier == "medium" for plan in plans)
    assert any(plan.layout_tier == "full" for plan in plans)


def test_90s_pv_budget_and_no_missed_cuts() -> None:
    candidate_type = getattr(pack, "FrameCandidate", None)
    pack_frames = getattr(pack, "pack_candidates", None)
    assert callable(candidate_type)
    assert callable(pack_frames)
    candidates = [
        candidate_type(
            start_seconds=float(index * 3),
            end_seconds=float(index * 3 + 2),
            capture_seconds=float(index * 3 + 1),
            layout_tier="small",
            priority=1.0,
            is_cut=True,
        )
        for index in range(24)
    ]

    plans = pack_frames(candidates, duration_seconds=90.0, high_dynamic=True)

    assert len(plans) <= 3
    assert sorted(
        frame.capture_seconds for plan in plans for frame in plan.frames
    ) == [frame.capture_seconds for frame in candidates]


def test_2h_video_hard_cap_and_payload(tmp_path: Path) -> None:
    candidate_type = getattr(pack, "FrameCandidate", None)
    pack_frames = getattr(pack, "pack_candidates", None)
    render = getattr(sheet, "render_storyboard", None)
    assert callable(candidate_type)
    assert callable(pack_frames)
    assert callable(render)
    noisy = Image.effect_noise((798, 450), 90).convert("RGB")
    candidates = [
        candidate_type(
            start_seconds=float(index * 600),
            end_seconds=float(index * 600 + 590),
            capture_seconds=float(index * 600 + 295),
            layout_tier="full",
            priority=1.0,
            image=noisy.copy(),
        )
        for index in range(30)
    ]

    plans = pack_frames(candidates, duration_seconds=7200.0)
    output = render(plans, tmp_path / "storyboard")

    assert len(output.image_paths) <= 12
    assert output.base64_total_bytes <= 4_000_000
    assert output.manifest["screen_text"] == []
    assert output.manifest["algo_ver"]
    assert output.manifest["visual_config"]
    assert all(Image.open(path).size == (798, 450) for path in output.image_paths)


def test_frame_seek_places_input_seek_before_video_input(monkeypatch: pytest.MonkeyPatch) -> None:
    extract = getattr(sheet, "extract_frame", None)
    assert callable(extract)
    captured: list[list[str]] = []
    image_bytes = __import__("io").BytesIO()
    Image.new("RGB", (32, 18), "white").save(image_bytes, format="PNG")

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **_kwargs):
            captured.append(command)

        def communicate(self, **_kwargs):
            return image_bytes.getvalue(), b""

        def poll(self):
            return self.returncode

    def fake_popen(command, **kwargs):
        return FakeProcess(command, **kwargs)

    monkeypatch.setattr(sheet.subprocess, "Popen", fake_popen)

    frame = extract("clip.mp4", 12.5, ffmpeg_path="ffmpeg.exe")

    assert frame.size == (32, 18)
    assert captured[0].index("-ss") < captured[0].index("-i")
    assert "-an" in captured[0]


def test_keyframe_negative_sign_two_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = getattr(sheet, "build_storyboard", None)
    assert callable(build)
    download_calls = 0

    def fail_download(*_args, **_kwargs):
        nonlocal download_calls
        download_calls += 1
        pytest.fail("R4 精取不得触发第二次视频下载")

    from app.adapters.vision import download

    monkeypatch.setattr(download, "download_video", fail_download)
    source_frames: dict[float, Image.Image] = {}

    def make_page(capture_seconds: float) -> Image.Image:
        image = Image.new("RGB", (798, 450), "white")
        drawing = ImageDraw.Draw(image)
        for y in range(20, 430, 24):
            drawing.line((30, y, 760, y), fill="#444444", width=1)
        value = "+0.8" if capture_seconds < 10 else "-0.8"
        drawing.text((100, 190), value, fill="black")
        if value.startswith("-"):
            drawing.rectangle((100, 190, 108, 193), fill="black")
        source_frames[capture_seconds] = image
        return image

    monkeypatch.setattr(sheet, "extract_frame", lambda _path, time, **_kw: make_page(time))
    scan = VideoScanResult(
        sample_fps=2.0,
        frame_scores=(),
        cut_points=(CutPoint(5.0, 90.0, 80.0), CutPoint(10.0, 90.0, 80.0)),
        sample_points=(),
    )

    output = build("already-downloaded.mp4", scan, 15.0, tmp_path / "storyboard")

    frames = [frame for item in output.manifest["sheets"] for frame in item["frames"]]
    assert {7.5, 12.5}.issubset({frame["capture_seconds"] for frame in frames})
    assert min(
        source_frames[12.5]
        .convert("L")
        .crop((100, 190, 110, 195))
        .get_flattened_data()
    ) < 128
    new_frame = next(frame for frame in frames if frame["capture_seconds"] == 12.5)
    sheet_image = Image.open(output.image_paths[new_frame["sheet_no"] - 1]).convert("L")
    assert min(sheet_image.crop((100, 190, 110, 195)).get_flattened_data()) < 128
    assert download_calls == 0


def test_vision_disabled_submit_does_not_probe_ffmpeg_or_write_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SQLiteStore("sqlite:///:memory:")
    workflow = analyze.AnalysisWorkflow(store, tmp_path / "archive")
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title="默认关闭视觉",
        transcript=None,
        content_hash="video-hash",
        source_path="clip.mp4",
        source_url=None,
        acquisition_method="local_video",
    )

    def fail_probe(_name: str) -> str:
        pytest.fail("关闭视觉时不应解析 FFmpeg 或 ffprobe")

    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", fail_probe)

    _content, _run, job = workflow.submit(source, AnalysisSettings(model="test-model"))

    assert "vision" not in job.metadata


def test_resume_checkpoint_preserves_bilibili_episode_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(
        create_app(
            f"sqlite:///{(tmp_path / 'knowledge.db').as_posix()}",
            tmp_path / "knowledge-root",
        )
    )
    store = client.app.state.store
    store.set_setting("summary_api_url", "https://summary.example.test/v1")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    client.app.state.job_queue.submit = lambda *_args, **_kwargs: None

    content = store.create_content(
        kind=ContentKind.VIDEO,
        title="多 P 视频",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BVtest?p=2",
        content_hash="episode-two",
        duration_seconds=600,
    )
    _run, job = store.create_analysis_run(
        content.id, AnalysisSettings(model="test-model")
    )
    checkpoint_dir = tmp_path / "checkpoint"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "transcript.json").write_text("{}", encoding="utf-8")
    job.state = analyze.JobState.FAILED
    job.metadata.update(
        {
            "source_bvid": "BVtest",
            "source_cid": 222,
            "resume_checkpoint": "transcript_ready",
            "checkpoint_saved_at": datetime.now(UTC).isoformat(),
            "checkpoint_dir": str(checkpoint_dir),
        }
    )
    store.save_job(job)

    response = client.post(f"/api/v1/jobs/{job.id}/retry")

    assert response.status_code == 200, response.text
    retried = store.get_job(response.json()["job"]["id"])
    assert retried.metadata["source_bvid"] == "BVtest"
    assert retried.metadata["source_cid"] == 222


def test_storyboard_thins_before_precise_seek_and_preserves_time_endpoints(tmp_path, monkeypatch):
    candidates = [pack.FrameCandidate(i, i + 1, i + 0.5, "full", is_key_page=True) for i in range(80)]
    monkeypatch.setattr(sheet, "candidates_from_scan", lambda *args, **kwargs: candidates)
    monkeypatch.setattr(sheet, "measure_edge_density", lambda image: 1.0)
    captured = []
    monkeypatch.setattr(
        sheet, "extract_frame",
        lambda path, seconds, **kwargs: captured.append(seconds) or Image.new("RGB", (8, 8)),
    )
    output = sheet.build_storyboard("video", None, 7200, tmp_path)
    assert 2 <= len(captured) <= 48
    assert (captured[0], captured[-1]) == (0.5, 79.5)
    assert len(output.image_paths) <= 12
    frames = [frame for entry in output.manifest["sheets"] for frame in entry["frames"]]
    assert (frames[0]["capture_seconds"], frames[-1]["capture_seconds"]) == (0.5, 79.5)


def test_render_quality_floor_then_time_thinning(tmp_path, monkeypatch):
    candidates = [pack.FrameCandidate(i, i + 1, i + 0.5, "full") for i in range(14)]
    plans = [pack.SheetPlan("full", (frame,), frame.start_seconds, frame.end_seconds, 1) for frame in candidates]
    qualities = set()
    monkeypatch.setattr(sheet, "_encode_sheet", lambda plan, quality: qualities.add(quality) or b"123")
    monkeypatch.setattr(sheet, "MAX_BASE64_BYTES", 8)
    output = sheet.render_storyboard(plans, tmp_path)
    assert qualities == {85, 75, 65}
    assert output.jpeg_quality == 65
    assert [entry["start_seconds"] for entry in output.manifest["sheets"]] == [0, 13]

def test_short_video_budget_retains_low_density_first_and_last_pages():
    candidates = [
        pack.FrameCandidate(index, index + 1, index + 0.5, tier)
        for index, tier in enumerate(("small", "full", "full", "full", "small"))
    ]
    plans = pack.pack_candidates(candidates, duration_seconds=20)
    assert len(plans) == 3
    assert [plan.layout_tier for plan in plans] == ["small", "full", "small"]
    assert plans[0].frames[0] == candidates[0]
    assert plans[-1].frames[-1] == candidates[-1]
