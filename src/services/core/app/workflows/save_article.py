"""Save an AI-authored article as a completed library entry."""

from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select, text

from app.archive.schema import build_record
from app.archive.writer import ArchiveBundle, write_archive
from app.db.models import AnalysisRunRow, ContentRow, ContentSummaryRow, FavoriteFolderRow, JobRow
from app.db.store import _get_or_create_tag
from app.domain.models import ContentKind, SourcePlatform


def resolve_folder(folders, location):
    clean = location.strip()
    if not clean:
        raise ValueError("收藏夹名称不能为空")
    if clean in folders:
        return folders[clean]
    if "/" in clean:
        parent_id = None
        for name in clean.split("/"):
            matches = [row for row in folders.values()
                       if row.parent_id == parent_id and row.name.casefold() == name.strip().casefold()]
            if len(matches) != 1:
                raise ValueError(f"无法唯一定位收藏夹：{clean}")
            parent_id = matches[0].id
        return folders[parent_id]
    matches = [row for row in folders.values() if row.name.casefold() == clean.casefold()]
    if len(matches) != 1:
        raise ValueError(f"无法唯一定位收藏夹：{clean}")
    return matches[0]


def save_article(store, index, *, query_id, scope, args):
    content_id = "content-" + sha256(query_id.encode()).hexdigest()[:32]
    run_id = "run-" + content_id.removeprefix("content-")
    job_id = "job-" + content_id.removeprefix("content-")
    written = None
    try:
        with store.session_factory.begin() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            job = session.get(JobRow, job_id)
            if job is not None:
                content = session.get(ContentRow, content_id)
                if content is None or content.deleted_at is not None:
                    raise ValueError("此请求之前保存的文章已删除")
                result = dict(job.metadata_json["saved_article"])
                archive_path = Path(job.metadata_json["archive_path"])
                summary = session.get(ContentSummaryRow, content_id).summary_text
            else:
                title = args["title"].strip()
                body = args["markdown"].strip()
                if not title or not body:
                    raise ValueError("文章标题和正文不能为空")
                folders = {row.id: row for row in session.scalars(select(FavoriteFolderRow))}
                folder = None
                if args.get("folder") in {"收藏根目录", "根目录"}:
                    pass
                elif args.get("folder"):
                    folder = resolve_folder(folders, args["folder"])
                elif len(scope.get("favorite_folder_ids", [])) == 1:
                    folder = resolve_folder(folders, scope["favorite_folder_ids"][0])
                if args.get("new_folder"):
                    folder = store.create_favorite_folder(
                        args["new_folder"], parent_id=folder.id if folder else None, _session=session,
                    )
                    session.flush()
                    folder = session.get(FavoriteFolderRow, folder.id)
                    folders[folder.id] = folder
                sources = []
                for source_id in dict.fromkeys(args["source_ids"]):
                    source = session.get(ContentRow, source_id)
                    if source_id not in scope["content_ids"] or source is None or source.deleted_at is not None:
                        raise ValueError(f"来源条目不可用：{source_id}")
                    sources.append({"content_id": source.id, "title": source.title})
                thumbnail = None
                if args.get("cover_source_id"):
                    source_id = args["cover_source_id"]
                    source = session.get(ContentRow, source_id)
                    if (source_id not in scope["content_ids"] or source is None
                            or source.deleted_at is not None or not source.thumbnail_url):
                        raise ValueError("指定条目没有可用封面")
                    thumbnail = source.thumbnail_url
                tags = {}
                for name in args["tags"]:
                    clean_name = name.strip()
                    if clean_name:
                        tag = _get_or_create_tag(session, clean_name)
                        tags[tag.id] = tag.name
                content = store.create_content(
                    kind=ContentKind.ARTICLE, platform=SourcePlatform.LOCAL, title=title,
                    thumbnail_url=thumbnail, acquisition_method="ai_authored", favorite=True,
                    favorite_folder_ids=[folder.id] if folder else [], tag_ids=list(tags),
                    _session=session, _content_id=content_id,
                )
                session.flush()
                folder_path = []
                folder_id = folder.id if folder else None
                while folder:
                    folder_path.append(folder.name)
                    folder = folders.get(folder.parent_id)
                result = {"content_id": content_id, "title": title, "folder_id": folder_id,
                          "folder_path": list(reversed(folder_path)), "tags": list(tags.values())}
                now = datetime.now(UTC)
                summary = body
                if sources:
                    source_lines = [f"- {source['title']} [[article-source:{number}]]"
                                    for number, source in enumerate(sources, start=1)]
                    summary += "\n\n## 来源条目\n\n" + "\n".join(source_lines)
                record = build_record(
                    content, model="AI 问答", prompt_version="ai-authored-v1",
                    transcript_source="ai_authored", analyzed_at=now, tags=tuple(tags.values()),
                    material_level="M2",
                )
                record["source_contents"] = sources
                written = write_archive(
                    index.archive_root, ArchiveBundle(record, summary, {
                        "source_kind": "ai_authored", "position_kind": "detail_only",
                        "segments": [{"text": paragraph} for paragraph in body.split("\n\n") if paragraph.strip()],
                    }), cleanup_on_error=True,
                )
                archive_path = written.directory
                session.add(AnalysisRunRow(
                    id=run_id, content_id=content_id, status="completed",
                    settings_snapshot={}, prompt_version="ai-authored-v1", created_at=now, updated_at=now,
                ))
                session.flush()
                session.add(JobRow(
                    id=job_id, analysis_run_id=run_id, type="analyze", state="completed", progress=100,
                    checkpoint="indexed", metadata_json={"archive_path": str(archive_path), "saved_article": result},
                    created_at=now, completed_at=now, updated_at=now,
                ))
                session.add(ContentSummaryRow(content_id=content_id, summary_text=summary, updated_at=now))
    except Exception:
        if written:
            written.index.unlink(missing_ok=True)
            written.record.unlink(missing_ok=True)
            written.transcript.unlink(missing_ok=True)
            written.directory.rmdir()
        raise
    indexed = index.sync_content(content_id, archive_path, summary_text=summary)
    return {**result, "index_status": indexed.status}
