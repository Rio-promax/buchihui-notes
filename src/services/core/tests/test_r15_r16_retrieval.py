from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from app.archive.schema import ARCHIVE_SCHEMA_VERSION
from app.archive.writer import render_markdown
from app.db.store import SQLiteStore
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.knowledge.ask_index import AskIndex
from app.knowledge.rag import RagService


def _seed_archived_content(
    store: SQLiteStore,
    archive_root: Path,
    *,
    title: str,
    summary_markdown: str,
    transcript_text: str,
    published_at: datetime | None = None,
) -> str:
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title=title,
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash=f"hash-{title}-{id(summary_markdown)}",
        published_at=published_at,
    )
    _, job = store.create_analysis_run(content.id, AnalysisSettings("test-model"))
    archive_dir = archive_root / content.id
    archive_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": ARCHIVE_SCHEMA_VERSION,
        "content_id": content.id,
        "content_hash": content.content_hash,
        "title": title,
        "source_platform": "local",
        "source_url": f"local://{content.id}",
        "transcript_source": "text",
        "analyzed_at": "2026-11-30T10:00:00Z",
        "model": "test-model",
        "prompt_version": "v1",
        "tags": [],
    }
    (archive_dir / "record.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (archive_dir / "index.md").write_text(render_markdown(record, summary_markdown), encoding="utf-8")
    (archive_dir / "transcript.txt").write_text(transcript_text, encoding="utf-8")
    job.metadata["archive_path"] = str(archive_dir)
    job.state = JobState.COMPLETED
    store.save_job(job)
    store.upsert_summary(content.id, summary_markdown, transcript_text=transcript_text)
    return content.id


def test_r15_short_keyword_search_respects_scope_and_returns_hits(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'r15.db').as_posix()}")
    archive_root = tmp_path / "archives"
    c1 = _seed_archived_content(
        store,
        archive_root,
        title="AI 检索短词测试",
        summary_markdown="# 总结\n\n猫和 AI 都是高频短词。",
        transcript_text="正文提到猫和 AI 的具体用法。",
    )
    c2 = _seed_archived_content(
        store,
        archive_root,
        title="未命中短词",
        summary_markdown="# 总结\n\n这里只有普通文本。",
        transcript_text="不包含目标短词。",
    )
    index = AskIndex(store, archive_root=archive_root)
    assert index.sync_latest(c1).status in {"indexed", "partial"}
    assert index.sync_latest(c2).status in {"indexed", "partial"}

    # 1-char & 2-char queries must hit c1 and respect content_ids scope
    assert {hit.content_id for hit in index.search_keyword("猫")} == {c1}
    assert {hit.content_id for hit in index.search_keyword("AI")} == {c1}
    assert index.search_keyword("猫", content_ids=[c2]) == ()


def test_r15_vector_search_chunks_over_900_ids_and_preserves_global_topk(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'r15_vec.db').as_posix()}")
    archive_root = tmp_path / "archives"
    vectors = {
        "内容一": [0.0, 1.0, 0.0, 0.0],
        "原文一": [0.0, 1.0, 0.0, 0.0],
        "内容二": [0.8, 0.6, 0.0, 0.0],
        "原文二": [0.8, 0.6, 0.0, 0.0],
        "内容三": [1.0, 0.0, 0.0, 0.0],
        "原文三": [1.0, 0.0, 0.0, 0.0],
    }

    class _FakeVecBackend:
        dimension = 4
        config = {
            "engine": "fake-test-embedding",
            "model_id": "fake-v1",
            "dimension": 4,
            "batch_size": 16,
            "source_map": "archive-transcript-v1",
            "span_rule": "one-transcript-segment-v1",
        }

        def embed_documents(self, texts: list[str], *, timeout: float = 60) -> list[list[float]]:
            return [vectors.get(t, [0.0, 1.0, 0.0, 0.0]) for t in texts]

        def embed_query(self, query: str, *, timeout: float = 60) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

    index = AskIndex(store, archive_root=archive_root, embedding_backend=_FakeVecBackend())

    c_far = _seed_archived_content(
        store, archive_root, title="远距离", summary_markdown="内容一", transcript_text="原文一"
    )
    c_near = _seed_archived_content(
        store, archive_root, title="近距离", summary_markdown="内容二", transcript_text="原文二"
    )
    c_out = _seed_archived_content(
        store, archive_root, title="范围外最近", summary_markdown="内容三", transcript_text="原文三"
    )
    assert index.sync_latest(c_far).status in {"indexed", "partial"}
    assert index.sync_latest(c_near).status in {"indexed", "partial"}
    assert index.sync_latest(c_out).status in {"indexed", "partial"}

    # Build >900 content_ids spanning 2 chunks so both c_far and c_near are tested across chunks
    filler_ids = [f"content_missing_{i}" for i in range(905)]
    scoped_ids = [c_far, *filler_ids, c_near]
    hits = index.search_vector(
        "查询",
        limit=1,
        content_ids=scoped_ids,
        query_vector=[1.0, 0.0, 0.0, 0.0],
    )
    assert len(hits) == 1
    assert hits[0].content_id == c_near


def test_r16_rag_date_filter_has_no_8h_timezone_shift(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'r16.db').as_posix()}")
    archive_root = tmp_path / "archives"
    # Stored as naive UTC in SQLite: 2026-11-30 02:00:00 UTC == 2026-11-30 10:00:00 Asia/Shanghai
    cid = _seed_archived_content(
        store,
        archive_root,
        title="临界时区内容",
        summary_markdown="测试正文",
        transcript_text="测试原文",
        published_at=datetime(2026, 11, 30, 2, 0, 0, tzinfo=UTC),
    )
    index = AskIndex(store, archive_root=archive_root)
    rag = RagService(store, index)
    scope = rag.freeze_scope({"kind": "all"})

    # Local Shanghai window 09:00..11:00 (01:00Z..03:00Z) MUST include 02:00Z (10:00+08:00)
    res_hit = rag._query_contents(
        {
            "filters": {
                "published_at": {
                    "gte": "2026-11-30T09:00:00",
                    "lte": "2026-11-30T11:00:00",
                }
            }
        },
        scope,
    )
    assert [item["content_id"] for item in res_hit["items"]] == [cid]

    # Local Shanghai window 00:00..08:00 (previous day 16:00Z..00:00Z) MUST exclude 02:00Z
    res_miss = rag._query_contents(
        {
            "filters": {
                "published_at": {
                    "gte": "2026-11-30T00:00:00",
                    "lte": "2026-11-30T08:00:00",
                }
            }
        },
        scope,
    )
    assert res_miss["items"] == []
