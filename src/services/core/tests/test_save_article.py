import json
from datetime import UTC, datetime

import pytest

from app.archive.schema import build_record
from app.archive.writer import ArchiveBundle, write_archive
from app.db.models import AnalysisRunRow, JobRow
from app.db.store import SQLiteStore
from app.domain.models import ContentKind, SourcePlatform
from app.knowledge.ask_index import AskIndex
from app.knowledge.rag import RagService
from app.workflows.save_article import save_article


def test_save_article_is_visible_searchable_and_idempotent(tmp_path):
    store = SQLiteStore("sqlite:///:memory:")
    index = AskIndex(store, tmp_path)
    store.create_tag("综述")
    source = store.create_content(kind=ContentKind.ARTICLE, platform=SourcePlatform.LOCAL,
                                  title="原始资料", thumbnail_url="https://example.com/cover.png")
    scope = {"content_ids": [source.id]}
    args = {"title": "检索综述", "markdown": "稀疏检索和向量检索各有适用范围。",
            "tags": ["综述", "检索"],
            "source_ids": [source.id], "cover_source_id": source.id}

    saved = save_article(store, index, query_id="query-1", scope=scope, args=args)
    assert save_article(store, index, query_id="query-1", scope=scope, args=args) == saved
    assert "folder_path" not in saved
    assert saved["index_status"] == "indexed"
    content_id = saved["content_id"]
    entry = store.get_history_entry(content_id)
    assert not entry.content.starred
    assert entry.content.source.thumbnail_url == source.source.thumbnail_url
    assert set(store.tag_names(content_id)) == {"综述", "检索"}
    record = next(tmp_path.rglob("record.json"))
    assert json.loads(record.read_text(encoding="utf-8"))["source_contents"][0]["content_id"] == source.id
    assert any(hit.content_id == content_id for hit in index.search_keyword("稀疏检索"))


def test_save_article_rolls_back_tags_when_archive_fails(tmp_path, monkeypatch):
    store = SQLiteStore("sqlite:///:memory:")
    index = AskIndex(store, tmp_path)

    def unavailable(*args, **kwargs):
        raise OSError("archive unavailable")

    monkeypatch.setattr("app.workflows.save_article.write_archive", unavailable)
    with pytest.raises(OSError, match="archive unavailable"):
        save_article(store, index, query_id="query-2", scope={"content_ids": []},
                     args={"title": "新文章", "markdown": "正文",
                           "tags": ["新标签"], "source_ids": []})
    assert store.list_tags() == []


@pytest.mark.parametrize(("question", "should_save"), [
    ("把这篇总结保存下来", True),
    ("只总结资料，不要保存", False),
])
def test_ask_only_writes_when_user_requests_save(tmp_path, monkeypatch, question, should_save):
    store = SQLiteStore("sqlite:///:memory:")
    service = RagService(store, AskIndex(store, tmp_path))
    source = store.create_content(
        kind=ContentKind.ARTICLE, platform=SourcePlatform.LOCAL,
        title="检索材料", thumbnail_url="https://example.com/cover.png",
    )
    now = datetime.now(UTC)
    summary = "材料说明稀疏检索与向量检索的适用场景。"
    archive = write_archive(
        service.index.archive_root,
        ArchiveBundle(
            record=build_record(source, model="test-model", prompt_version="v1",
                                transcript_source="plain_text", analyzed_at=now),
            summary_markdown=summary,
            transcript={"language": "zh", "source_kind": "plain_text", "segments": [
                {"start_seconds": 0, "end_seconds": 5, "text": summary},
            ]},
        ),
    ).directory
    store.upsert_summary(source.id, summary)
    store.create_summary_version(
        source.id, summary, template="general", origin="original",
        summary_strength="standard", material_level="M2", source_version="test-v1",
    )
    with store.session_factory.begin() as session:
        run_id = "run-save-article-source"
        session.add(AnalysisRunRow(
            id=run_id, content_id=source.id, status="completed", settings_snapshot={},
            prompt_version="v1", created_at=now, updated_at=now,
        ))
        session.flush()
        session.add(JobRow(
            id="job-save-article-source", analysis_run_id=run_id, type="analyze",
            state="completed", attempt=1, progress=100, checkpoint="indexed",
            metadata_json={"archive_path": str(archive)}, created_at=now,
            completed_at=now, updated_at=now,
        ))
    service.index.sync_content(source.id, archive, summary_text=summary)
    scope = service.freeze_scope({"kind": "all"})
    session = service.rag_store.create_session("保存文章", scope)
    query = service.rag_store.create_query(session["id"], question, scope)

    class Generator:
        calls = 0

        def structured_json_request_bytes(self, *_args, **_kwargs):
            return 1000

        def complete_json(self, prompt, _schema, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                assert ('"name":"create_article"' in prompt) is should_save
                # Also simulate a model emitting the hidden tool without authorization.
                return {"actions": [{"tool": "create_article", "args": {
                    "title": "检索笔记",
                    "tags": [], "cover_source_id": None, "use_previous": False,
                }}], "answer": "", "citations": []}, {}
            return {"actions": [], "answer": "检索需要检查引用材料。", "citations": []}, {}

    generator = Generator()
    monkeypatch.setattr(service, "summarizer", lambda: generator)
    service.run_query(query["id"])
    saved = service.rag_store.get_query(query["id"])
    assert saved["status"] == "completed", saved["trace"]
    assert bool(saved["result"].get("saved_article")) is should_save
    if should_save:
        assert store.get_content(saved["result"]["saved_article"]["content_id"]).starred is False
