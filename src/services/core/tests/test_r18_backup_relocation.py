from __future__ import annotations

from pathlib import Path

from app.archive.relocation import RELOCATED_JOB_KEYS, plan_migration, relocated_metadata
from app.db.store import SQLiteStore
from app.domain.models import ContentKind, SourcePlatform
from app.knowledge.rag import RagStore


def test_r18_restore_snapshot_handles_folder_hierarchy_name_collisions_and_rag_sessions(tmp_path: Path) -> None:
    src = SQLiteStore(f"sqlite:///{(tmp_path / 'src.db').as_posix()}")
    src_rag = RagStore(src)
    parent = src.create_favorite_folder("工作")
    child = src.create_favorite_folder("AI 资料", parent_id=parent.id)
    content = src.create_content(
        kind=ContentKind.ARTICLE,
        title="归档文章",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h-r18",
    )
    src.update_content(content.id, favorite=True, favorite_folder_ids=[child.id])
    session = src_rag.create_session(
        "工作问答会话",
        {
            "kind": "favorites",
            "content_ids": [content.id],
            "favorite_folder_ids": [child.id],
            "tag_ids": [],
        },
    )

    snapshot = src.export_snapshot()
    # Reverse favorite_folders order so child comes before parent in snapshot!
    snapshot["tables"]["favorite_folders"] = list(reversed(snapshot["tables"]["favorite_folders"]))

    dst = SQLiteStore(f"sqlite:///{(tmp_path / 'dst.db').as_posix()}")
    dst_rag = RagStore(dst)
    # Create an existing folder with same name "工作" but different ID to force UNIQUE collision
    existing_parent = dst.create_favorite_folder("工作")

    result = dst.restore_snapshot(snapshot)
    assert result["rag_sessions"] == 1

    folders = {f.name: f for f in dst.list_favorite_folders()}
    assert folders["工作"].id == existing_parent.id
    assert folders["AI 资料"].parent_id == existing_parent.id
    assert dst.favorite_folder_ids(content.id) == [folders["AI 资料"].id]

    restored_sessions = dst_rag.list_sessions()
    assert len(restored_sessions) == 1
    assert restored_sessions[0]["id"] == session["id"]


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
