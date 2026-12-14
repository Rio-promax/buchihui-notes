"""Generate isolated synthetic knowledge libraries (0 / 100 / 1000 / 5000 items) for E2E and perf testing."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
from uuid import uuid4

CORE_DIR = Path(__file__).resolve().parents[1] / "src" / "services" / "core"
if str(CORE_DIR) not in sys.path:
    sys.path.insert(0, str(CORE_DIR))

from app.archive.schema import build_record
from app.archive.writer import ArchiveBundle, write_archive
from app.db.models import AnalysisRunRow, ContentRow, ContentSummaryRow, JobRow, SummaryVersionRow
from app.db.store import SQLiteStore, _get_or_create_tag
from app.domain.jobs import JobState
from app.domain.models import ContentKind, SourcePlatform

PLATFORMS = (
    SourcePlatform.BILIBILI,
    SourcePlatform.XIAOHONGSHU,
    SourcePlatform.ZHIHU,
    SourcePlatform.LOCAL,
)
KINDS = (ContentKind.VIDEO, ContentKind.ARTICLE, ContentKind.AUDIO)
TAG_NAMES = ("AI工程", "产品设计", "效率工具", "系统架构", "阅读笔记", "前端性能", "检索评测", "待复盘")


def generate_synthetic_library(output_dir: Path, count: int, *, write_files: bool = True) -> dict[str, int | str]:
    output_dir = output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "knowledge.db"
    archive_root = output_dir / "archives"
    archive_root.mkdir(parents=True, exist_ok=True)

    store = SQLiteStore(f"sqlite:///{db_path.as_posix()}")
    if count <= 0:
        return {"count": 0, "db_path": str(db_path), "archive_root": str(archive_root)}

    base_time = datetime.now(UTC) - timedelta(days=30)
    with store.session_factory.begin() as session:
        tag_ids = [_get_or_create_tag(session, name).id for name in TAG_NAMES]
    created_deleted = 0
    created_ai_authored = 0
    created_multi_version = 0

    for idx in range(count):
        platform = PLATFORMS[idx % len(PLATFORMS)]
        kind = KINDS[idx % len(KINDS)]
        is_ai_article = idx % 17 == 0
        is_soft_deleted = idx % 23 == 0
        is_multi_version = idx % 13 == 0
        is_long_title = idx % 11 == 0
        in_collection = idx % 10 in (1, 2, 3)

        title = (
            f"[合成样本#{idx:05d}] 超长标题边界测试：多源知识库在大规模检索、并发索引与版本切换下的稳定性验证（含特殊字符 <>&\"'）"
            if is_long_title
            else f"合成资料 #{idx:05d} · {platform.value}"
        )
        content_id = f"syn-content-{idx:05d}-{uuid4().hex[:6]}"
        run_id = f"syn-run-{idx:05d}-{uuid4().hex[:6]}"
        job_id = f"syn-job-{idx:05d}-{uuid4().hex[:6]}"
        ts = base_time + timedelta(minutes=idx * 5)
        summary_text = f"# {title}\n\n核心观点：合成测试短语 TOKEN_{idx:05d}，用于验证全文检索与渲染性能。"

        content = store.create_content(
            kind=ContentKind.ARTICLE if is_ai_article else kind,
            platform=SourcePlatform.LOCAL if is_ai_article else platform,
            title=title,
            author=f"作者{idx % 25}",
            thumbnail_url=None if idx % 7 == 0 else f"https://example.invalid/cover/{idx}.jpg",
            acquisition_method="ai_authored" if is_ai_article else "link",
            tag_ids=[tag_ids[idx % len(tag_ids)], tag_ids[(idx + 3) % len(tag_ids)]],
            _content_id=content_id,
        )
        if is_ai_article:
            created_ai_authored += 1

        archive_dir = archive_root / f"item-{idx:05d}"
        if write_files and idx < 200:
            written = write_archive(
                archive_root,
                ArchiveBundle(
                    record=build_record(
                        content,
                        model="synthetic-model",
                        prompt_version="synthetic-v1",
                        transcript_source="subtitle",
                        analyzed_at=ts,
                    ),
                    summary_markdown=summary_text,
                    transcript={
                        "source_kind": "subtitle",
                        "segments": [{"start_seconds": 0.0, "end_seconds": 5.0, "text": f"字幕原话 SUB_{idx:05d}"}],
                    },
                ),
            )
            archive_dir = written.directory

        metadata = {"archive_path": str(archive_dir)}
        if in_collection:
            col_group = idx // 10
            metadata["collection_id"] = f"syn-col-{col_group:04d}"
            metadata["collection_title"] = f"合成合集 #{col_group:04d}"
            metadata["collection_total"] = 3

        with store.session_factory.begin() as session:
            row = session.get(ContentRow, content_id)
            if row is not None:
                row.created_at = ts
                row.updated_at = ts
                row.introduction = f"简介摘要 {idx:05d}：用于测试列表展示与搜索命中。"
                if is_soft_deleted:
                    row.deleted_at = ts + timedelta(hours=1)
                    created_deleted += 1
            session.add(
                AnalysisRunRow(
                    id=run_id,
                    content_id=content_id,
                    status="completed",
                    settings_snapshot={},
                    prompt_version="synthetic-v1",
                    created_at=ts,
                    updated_at=ts,
                )
            )
            session.flush()
            session.add(
                JobRow(
                    id=job_id,
                    analysis_run_id=run_id,
                    type="analyze",
                    state=JobState.COMPLETED.value,
                    progress=100,
                    checkpoint="indexed",
                    metadata_json=metadata,
                    created_at=ts,
                    completed_at=ts,
                    updated_at=ts,
                )
            )
            session.add(
                ContentSummaryRow(
                    content_id=content_id,
                    summary_text=summary_text,
                    transcript_text=f"字幕原话 SUB_{idx:05d}",
                    updated_at=ts,
                )
            )
            if is_multi_version:
                created_multi_version += 1
                for ver in (1, 2):
                    session.add(
                        SummaryVersionRow(
                            id=f"syn-ver-{idx:05d}-v{ver}",
                            content_id=content_id,
                            version_number=ver,
                            origin="synthetic",
                            template="general",
                            markdown=f"{summary_text}\n\n版本 v{ver}",
                            material_level="M2",
                            created_at=ts + timedelta(minutes=ver),
                        )
                    )

    return {
        "count": count,
        "soft_deleted": created_deleted,
        "ai_authored": created_ai_authored,
        "multi_version": created_multi_version,
        "db_path": str(db_path),
        "archive_root": str(archive_root),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate isolated synthetic knowledge library.")
    parser.add_argument("--count", type=int, default=100, help="Number of items (e.g. 0, 100, 1000, 5000)")
    parser.add_argument("--output-dir", type=Path, required=True, help="Target isolated directory")
    parser.add_argument("--no-files", action="store_true", help="Skip writing archive files for faster DB-only benchmarks")
    args = parser.parse_args()
    result = generate_synthetic_library(args.output_dir, args.count, write_files=not args.no_files)
    print(result)


if __name__ == "__main__":
    main()
