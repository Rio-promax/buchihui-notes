from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from app.archive.relocation import RELOCATED_JOB_KEYS, plan_migration, relocated_metadata
from app.db.models import ContentFavoriteFolderRow, FavoriteFolderRow
from app.db.store import SQLiteStore
from app.domain.models import ContentKind, SourcePlatform
from app.knowledge.rag import RagStore


def test_r18_restore_snapshot_remaps_legacy_scope_fields_and_skips_folder_rows(tmp_path: Path) -> None:
    src = SQLiteStore(f"sqlite:///{(tmp_path / 'src.db').as_posix()}")
    src_rag = RagStore(src)
    content = src.create_content(
        kind=ContentKind.ARTICLE,
        title="归档文章",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h-r18",
    )
    source_tag = src.create_tag("shared")
    src.update_content(content.id, tag_ids=[source_tag.id])
    now = datetime.now(UTC)
    with src.session_factory.begin() as session_db:
        session_db.add(FavoriteFolderRow(
            id="legacy-folder", name="旧目录", parent_id=None,
            created_at=now, updated_at=now,
        ))
        session_db.flush()
        session_db.add(ContentFavoriteFolderRow(
            content_id=content.id, folder_id="legacy-folder", created_at=now,
        ))
    session = src_rag.create_session(
        "工作问答会话",
        {
            "kind": "favorites",
            "content_ids": [content.id],
            "favorite_folder_ids": ["legacy-folder"],
            "tag_ids": [source_tag.id],
        },
    )
    query = src_rag.create_query(session["id"], "问题", session["scope"])

    snapshot = src.export_snapshot()
    for row in snapshot["tables"]["rag_sessions"]:
        row["scope_json"] = row.pop("scope")
    for row in snapshot["tables"]["rag_queries"]:
        row["scope_snapshot_json"] = row.pop("scope_snapshot")

    dst = SQLiteStore(f"sqlite:///{(tmp_path / 'dst.db').as_posix()}")
    dst_rag = RagStore(dst)
    target_tag = dst.create_tag("shared")
    with dst.session_factory.begin() as session_db:
        session_db.add(FavoriteFolderRow(
            id="mapped-folder", name="旧目录", parent_id=None,
            created_at=now, updated_at=now,
        ))

    result = dst.restore_snapshot(snapshot)
    assert result["rag_sessions"] == 1
    restored_session = dst_rag.get_session(session["id"])
    restored_query = dst_rag.get_query(query["id"])
    for restored_scope in (restored_session["scope"], restored_query["scope"]):
        assert restored_scope["content_ids"] == [content.id]
        assert restored_scope["favorite_folder_ids"] == ["mapped-folder"]
        assert restored_scope["legacy_favorite_folder_names"] == ["旧目录"]
        assert restored_scope["tag_ids"] == [target_tag.id]
    with dst.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id FROM favorite_folders").fetchall() == [("mapped-folder",)]
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM content_favorite_folders").scalar_one() == 0


def test_r18_relocation_includes_all_derived_archive_paths(tmp_path: Path) -> None:
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    (old_root / "archives" / "c1").mkdir(parents=True)
    new_root.mkdir(parents=True)
    extra_img = old_root / ".xhs_images" / "cover.jpg"
    extra_img.parent.mkdir(parents=True)
    extra_img.write_bytes(b"img")

    metadata = {
        "archive_path": str(old_root / "archives" / "c1"),
        "checkpoint_dir": str(old_root / ".checkpoints" / "j1"),
        "audio_path": str(old_root / ".tmp" / "a.wav"),
        "transcript_path": str(old_root / ".checkpoints" / "j1" / "transcript.json"),
        "chunks_path": str(old_root / ".checkpoints" / "j1" / "chunks.json"),
        "summary_path": str(old_root / ".checkpoints" / "j1" / "summary.json"),
        "summary_image_path": str(extra_img),
    }
    moved = relocated_metadata(metadata, old_root, new_root)
    assert moved is not None
    for key in RELOCATED_JOB_KEYS:
        assert str(new_root) in str(moved[key])
    plan = plan_migration(old_root, new_root, [metadata])
    assert extra_img.resolve() in plan.items
