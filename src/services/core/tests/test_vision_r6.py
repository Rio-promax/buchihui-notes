from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import pytest

from app.adapters.sources.prepared import PreparedSource
from app.adapters.vision import sheet
from app.api.main import _load_reusable_storyboard
from app.archive.schema import build_record
from app.archive.writer import ArchiveBundle, write_archive
from app.db.store import SQLiteStore
from app.domain.models import (
    AnalysisSettings,
    ContentKind,
    SourcePlatform,
    Transcript,
    TranscriptSegment,
)
from app.workflows import analyze
from app.workflows.analyze import AnalysisWorkflow, SummaryResult


def _manifest() -> dict[str, object]:
    return {
        "algo_ver": sheet.VISION_ALGO_VERSION,
        "visual_config": sheet.current_visual_config(),
        "render": {"jpeg_quality": 85, "base64_total_bytes": 4},
        "sheets": [
            {
                "sheet_no": 1,
                "file": "storyboard/sheet_01.jpg",
                "start_seconds": 0.0,
                "end_seconds": 2.0,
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
        "screen_text": [],
    }


def _write_source_archive(root: Path, title: str = "代码演示"):
    from app.domain.models import ContentItem, SourceRecord

    content = ContentItem.create(
        kind=ContentKind.VIDEO,
        title=title,
        source=SourceRecord(
            SourcePlatform.BILIBILI,
            canonical_url="https://www.bilibili.com/video/BVtest",
        ),
        content_hash="r6-source-hash",
    )
    image = root / "incoming-sheet.jpg"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"jpeg-sheet")
    return write_archive(
        root / "source",
        ArchiveBundle(
            record=build_record(
                content,
                model="test-model",
                prompt_version="summary-v1",
                transcript_source="asr",
                analyzed_at=datetime.now(UTC),
            ),
            summary_markdown="# Summary",
            transcript={"segments": []},
            storyboard_manifest=_manifest(),
            storyboard_files={"sheet_01.jpg": image},
        ),
    )


def _run_with_reused_storyboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    reuse_content: bool,
):
    from app.domain.models import SourceRecord

    original = _write_source_archive(tmp_path)
    reuse = _load_reusable_storyboard(str(original.directory), vision_enabled=True)
    assert reuse is not None
    store = SQLiteStore("sqlite:///:memory:")
    store.set_setting("summary_api_url", "https://summary.example.test/v1/chat/completions")
    store.set_setting("summary_model", "test-model")
    store.set_setting("summary_api_key", "test-key")
    content = store.create_content(
        kind=ContentKind.VIDEO,
        title="代码演示",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BVtest",
        content_hash="r6-workflow-hash",
        duration_seconds=2.0,
    )
    workflow = AnalysisWorkflow(store, tmp_path / "new-archives")
    source = PreparedSource(
        kind=ContentKind.VIDEO,
        title=content.title,
        transcript=Transcript(
            "zh-CN",
            "asr",
            "cloud",
            (TranscriptSegment(0.0, 2.0, "代码演示字幕"),),
        ),
        content_hash="r6-workflow-hash",
        source_path=None,
        source_url=content.source.canonical_url,
        acquisition_method="test",
        platform=SourcePlatform.BILIBILI,
        duration_seconds=2.0,
    )
    monkeypatch.setattr(analyze, "resolve_ffmpeg_binary", lambda name: name)
    monkeypatch.setattr(
        analyze,
        "run_vision_source_isolated",
        lambda *_args, **_kwargs: pytest.fail("有效归档复用不得下载视频"),
    )
    monkeypatch.setattr(
        analyze,
        "run_storyboard_isolated",
        lambda *_args, **_kwargs: pytest.fail("有效归档复用不得启动抽帧解码"),
    )
    workflow._summarize_with_ai = lambda *_args, **_kwargs: SummaryResult(
        "# Summary\n\n视觉与字幕总结", "视觉与字幕总结", ()
    )
    workflow._generate_introduction_with_ai = lambda *_args, **_kwargs: "代码演示简介"
    _, _, job = workflow.submit(
        source,
        AnalysisSettings(model="test-model", vision_enabled=True),
        content_id=content.id if reuse_content else None,
        storyboard_reuse=reuse,
    )
    started = monotonic()
    workflow.run(job.id, source.transcript)
    elapsed = monotonic() - started
    finished = store.get_job(job.id)
    return original, finished, elapsed


def test_long_title_storyboard_atomic_write_under_259(tmp_path: Path) -> None:
    from app.domain.models import ContentItem, SourceRecord

    content = ContentItem.create(
        kind=ContentKind.VIDEO,
        title="密集代码标题" * 100,
        source=SourceRecord(SourcePlatform.BILIBILI, canonical_url="https://example.test/long"),
        content_hash="r6-long-title",
    )
    image = tmp_path / "sheet.jpg"
    image.write_bytes(b"jpeg-sheet")
    paths = write_archive(
        tmp_path / "archives",
        ArchiveBundle(
            record=build_record(
                content,
                model="test-model",
                prompt_version="summary-v1",
                transcript_source="vision_only",
                analyzed_at=datetime.now(UTC),
            ),
            summary_markdown="# Summary",
            storyboard_manifest=_manifest(),
            storyboard_files={"sheet_01.jpg": image},
        ),
        batch_name="批次名称" * 80,
        item_number=1,
    )

    longest_temporary_path = paths.directory / "storyboard" / ".sheet_01.webp.12345678.tmp"
    assert len(str(longest_temporary_path)) <= 259
    assert (paths.directory / "storyboard" / "sheet_01.jpg").read_bytes() == b"jpeg-sheet"
    assert json.loads((paths.directory / "storyboard.json").read_text(encoding="utf-8"))["algo_ver"]


def test_resummarize_reuses_archive_within_2s_no_download_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _original, finished, elapsed = _run_with_reused_storyboard(
        tmp_path, monkeypatch, reuse_content=True
    )

    assert elapsed <= 2.0
    assert finished.state.value == "completed"
    assert finished.metadata["vision"] == "reused"
    assert "storyboard_reuse" not in finished.metadata
    assert Path(finished.metadata["storyboard_paths"][0]).is_file()
    assert Path(finished.metadata["archive_path"]) != _original.directory


def test_resummarize_invalidates_on_algo_ver_or_config_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = _write_source_archive(tmp_path)
    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=True) is not None

    original_algo = sheet.VISION_ALGO_VERSION
    monkeypatch.setattr(sheet, "VISION_ALGO_VERSION", f"{original_algo}-changed")
    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=True) is None
    monkeypatch.setattr(sheet, "VISION_ALGO_VERSION", original_algo)

    original_config = sheet.current_visual_config
    monkeypatch.setattr(
        sheet,
        "current_visual_config",
        lambda: {**original_config(), "canvas": [799, 450]},
    )
    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=True) is None


def test_resummarize_vision_off_skips_old_storyboard(tmp_path: Path) -> None:
    archive = _write_source_archive(tmp_path)

    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=False) is None


def test_resummarize_copy_duplicates_storyboard_and_missing_file_recomputes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, finished, _elapsed = _run_with_reused_storyboard(
        tmp_path, monkeypatch, reuse_content=False
    )
    copied_sheet = Path(finished.metadata["storyboard_paths"][0])

    assert finished.state.value == "completed"
    assert copied_sheet.is_file()
    assert copied_sheet.parent != original.directory / "storyboard"
    assert (Path(finished.metadata["archive_path"]) / "storyboard.json").is_file()
    (original.directory / "storyboard" / "sheet_01.jpg").unlink()
    assert _load_reusable_storyboard(str(original.directory), vision_enabled=True) is None

def test_resummarize_rejects_archive_from_previous_packing_algorithm(tmp_path):
    archive = _write_source_archive(tmp_path)
    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=True) is not None
    manifest_path = archive.directory / "storyboard.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["algo_ver"] = "vision-r4-2"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert _load_reusable_storyboard(str(archive.directory), vision_enabled=True) is None
