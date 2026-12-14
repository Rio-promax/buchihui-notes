"""Regression tests for optional visual recognition during content resummarize."""

from __future__ import annotations

import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.adapters.sources import xiaohongshu as xhs_mod
from app.adapters.vision.sheet import VISION_ALGO_VERSION, current_visual_config
from app.api import main as main_mod
from app.api.main import create_app
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.domain.jobs import JobState


def _make_png_bytes(width: int = 320, height: int = 240) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(120, 180, 140)).save(buf, format="PNG")
    return buf.getvalue()


def _configured_client(tmp_path: Path, monkeypatch, db_name: str = "resum.db") -> TestClient:
    monkeypatch.setenv("PRODUCT_DATA_DIR", str(tmp_path / "data"))
    app = create_app(
        database_url=f"sqlite:///{(tmp_path / db_name).as_posix()}",
        archive_root=tmp_path / "archives",
    )
    store = app.state.store
    store.set_setting("summary_provider", "openai")
    store.set_setting("summary_api_url", "https://api.example.test/v1/chat/completions")
    store.set_setting("summary_api_key", "fixture-key")
    store.set_setting("summary_model", "fixture-model")
    app.state.job_queue.submit = lambda *_args, **_kwargs: None
    return TestClient(app)


def _write_archive(
    archive: Path,
    *,
    with_storyboard: bool = False,
    with_summary_image: bool = False,
) -> None:
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "index.md").write_text("# 标题\n\n正文总结。", encoding="utf-8")
    (archive / "record.json").write_text(json.dumps({"title": "标题"}), encoding="utf-8")
    if with_summary_image:
        (archive / "summary_image.jpg").write_bytes(b"\xff\xd8\xff\xe0fixture-jpg")
    if with_storyboard:
        storyboard_dir = archive / "storyboard"
        storyboard_dir.mkdir(parents=True, exist_ok=True)
        (storyboard_dir / "sheet_01.jpg").write_bytes(b"storyboard-sheet")
        (archive / "storyboard.json").write_text(
            json.dumps(
                {
                    "algo_ver": VISION_ALGO_VERSION,
                    "visual_config": current_visual_config(),
                    "sheets": [
                        {
                            "sheet_no": 1,
                            "file": "storyboard/sheet_01.jpg",
                            "frames": [
                                {
                                    "sheet_no": 1,
                                    "cell_no": 1,
                                    "start_seconds": 0.0,
                                    "end_seconds": 2.0,
                                    "capture_seconds": 1.0,
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )


def test_result_endpoint_reports_archived_storyboard_and_summary_image_flags(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "result-flags.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="淡淡的幸福感文案2.0",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd21",
        content_hash="hash-1",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-1"
    _write_archive(archive, with_summary_image=True, with_storyboard=False)
    _run, job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    job.state = JobState.COMPLETED
    job.metadata["archive_path"] = str(archive)
    store.save_job(job)

    resp = client.get(f"/api/v1/contents/{content.id}/result")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["has_summary_image"] is True
    assert data["has_reusable_storyboard"] is False

    _write_archive(archive, with_summary_image=True, with_storyboard=True)
    resp2 = client.get(f"/api/v1/contents/{content.id}/result")
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["has_reusable_storyboard"] is True
    client.close()


def test_xhs_graphic_note_resummarize_respects_vision_toggle(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "graphic-toggle.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="图文笔记",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd22",
        content_hash="hash-2",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-2"
    _write_archive(archive, with_summary_image=True)
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    prev_job.state = JobState.COMPLETED
    prev_job.metadata["archive_path"] = str(archive)
    store.save_job(prev_job)
    store.upsert_summary(content.id, "旧总结", transcript_text="原始配文内容。")

    # Vision OFF: skips archived summary_image.jpg
    off_resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": False},
    )
    assert off_resp.status_code == 201, off_resp.text
    off_job = store.get_job(off_resp.json()["job"]["id"])
    assert off_job.metadata.get("summary_image_path") is None
    assert off_resp.json()["job"]["vision_status"] is None

    # Vision ON: reuses archived summary_image.jpg (even after a previous text-only job)
    off_job.metadata["archive_path"] = str(archive)
    store.save_job(off_job)
    on_resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": True},
    )
    assert on_resp.status_code == 201, on_resp.text
    on_job = store.get_job(on_resp.json()["job"]["id"])
    assert on_job.metadata.get("summary_image_path") == str(archive / "summary_image.jpg")
    assert on_resp.json()["job"]["vision_status"] is None
    client.close()


def test_xhs_graphic_note_resummarize_refetches_images_via_xiaohongshu_source(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "graphic-refetch.db")
    store = client.app.state.store
    sample_png = _make_png_bytes()
    monkeypatch.setattr(xhs_mod, "_fetch_xhs_image_bytes", lambda _url, _timeout: sample_png)

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="淡淡的幸福感文案2.0",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23",
        content_hash="hash-3",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-3"
    _write_archive(archive, with_summary_image=False)
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    prev_job.state = JobState.COMPLETED
    prev_job.metadata["archive_path"] = str(archive)
    store.save_job(prev_job)
    store.upsert_summary(content.id, "旧总结", transcript_text="#朋友圈文案 #幸福感 #fyp")

    resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={
            "reuse_content": True,
            "vision_enabled": True,
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd23?xsec_token=abc",
                "title": "抓取标题",
                "text": "#朋友圈文案 #幸福感 #fyp",
                "image_urls": ["https://sns-webpic-qc.xhscdn.com/pic1.jpg"],
                "media_type": "image",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["content"]["id"] == content.id
    assert body["content"]["title"] == "淡淡的幸福感文案2.0"
    assert body["job"]["vision_status"] is None
    job = store.get_job(body["job"]["id"])
    assert job.metadata.get("summary_image_path") is not None
    assert Path(job.metadata["summary_image_path"]).is_file()
    assert store.get_analysis_run(body["run"]["id"]).settings_snapshot["vision_enabled"] is False
    client.close()


def test_legacy_xhs_video_resummarize_refetches_video_via_xiaohongshu_source(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "legacy-video-refetch.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="旧版小红书视频",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd24",
        content_hash="hash-4",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-4"
    _write_archive(archive)
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    prev_job.state = JobState.COMPLETED
    prev_job.metadata["archive_path"] = str(archive)
    store.save_job(prev_job)
    store.upsert_summary(content.id, "旧总结", transcript_text="旧版只存了配文。")

    resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={
            "reuse_content": True,
            "vision_enabled": True,
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd24",
                "title": "旧版小红书视频",
                "text": "最新配文。",
                "video_url": "https://sns-video-bd.xhscdn.com/stream.mp4?sign=ok",
                "media_type": "video",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["job"]["xhs_video_note"] is True
    assert body["job"]["xhs_video_material"]["video_status"] == "pending"
    assert body["job"]["xhs_video_material"]["vision_status"] == "pending"
    assert store.get_analysis_run(body["run"]["id"]).settings_snapshot["vision_enabled"] is True
    job = store.get_job(body["job"]["id"])
    assert job.metadata.get("deferred_link") is True
    assert job.metadata.get("xhs_video_url") == "https://sns-video-bd.xhscdn.com/stream.mp4?sign=ok"
    client.close()


def test_xhs_resummarize_rejects_mismatched_source_url(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "mismatch.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="原笔记",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd25",
        content_hash="hash-5",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    store.save_job(prev_job)
    store.upsert_summary(content.id, "旧总结", transcript_text="原文")

    resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={
            "reuse_content": True,
            "vision_enabled": True,
            "xiaohongshu_source": {
                "url": "https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd99",
                "title": "另一篇笔记",
                "text": "其他内容",
                "image_urls": ["https://sns-webpic-qc.xhscdn.com/other.jpg"],
                "media_type": "image",
            },
        },
    )
    assert resp.status_code == 422
    assert "不一致" in resp.json()["detail"]
    client.close()


def test_xhs_graphic_note_without_archive_or_refetch_marks_vision_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "no-image.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="无归档图笔记",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd26",
        content_hash="hash-6",
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-6"
    _write_archive(archive, with_summary_image=False)
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    prev_job.metadata["archive_path"] = str(archive)
    store.save_job(prev_job)
    store.upsert_summary(content.id, "旧总结", transcript_text="仅存标签文本")

    resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": True},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["job"]["vision_status"] == "unavailable"
    client.close()


def test_xhs_pure_image_note_resummarize_reuses_archived_image_without_transcript(
    tmp_path: Path, monkeypatch
) -> None:
    client = _configured_client(tmp_path, monkeypatch, "pure-image-resum.db")
    store = client.app.state.store

    content = store.create_content(
        kind=ContentKind.IMAGE,
        title="纯图片笔记",
        platform=SourcePlatform.XIAOHONGSHU,
        canonical_url="https://www.xiaohongshu.com/explore/67f0abcd1234567890abcd27",
        content_hash=None,
        acquisition_method="xiaohongshu_embedded_browser",
    )
    archive = tmp_path / "archives" / "note-7"
    _write_archive(archive, with_summary_image=True)
    _run, prev_job = store.create_analysis_run(content.id, AnalysisSettings("fixture-model"))
    prev_job.metadata["archive_path"] = str(archive)
    store.save_job(prev_job)

    resp = client.post(
        f"/api/v1/contents/{content.id}/resummarize",
        json={"reuse_content": True, "vision_enabled": True},
    )
    assert resp.status_code == 201, resp.text
    job = store.get_job(resp.json()["job"]["id"])
    assert job.metadata.get("summary_image_path") == str(archive / "summary_image.jpg")
    client.close()
