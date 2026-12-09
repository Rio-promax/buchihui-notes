from __future__ import annotations

from pathlib import Path

from app.db.store import SQLiteStore
from app.knowledge.rag import RagStore


def test_list_sessions_returns_all_active_sessions_over_50_and_decrements_on_archive(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'ask_sessions.db').as_posix()}")
    rag = RagStore(store)
    scope = {"kind": "all", "content_ids": [], "favorite_folder_ids": [], "tag_ids": []}

    created = [rag.create_session(f"会话 {i}", scope) for i in range(55)]

    active = rag.list_sessions(archived=False)
    assert len(active) == 55
    assert len(rag.list_sessions(limit=20, archived=False)) == 20
    assert rag.list_sessions(archived=True) == []

    rag.set_session_archived(created[0]["id"], True)

    active_after = rag.list_sessions(archived=False)
    archived_after = rag.list_sessions(archived=True)
    assert len(active_after) == 54
    assert len(archived_after) == 1
    assert archived_after[0]["id"] == created[0]["id"]


def test_delete_archived_sessions_only_deletes_archived(tmp_path: Path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'ask_sessions_delete_all.db').as_posix()}")
    rag = RagStore(store)
    scope = {"kind": "all", "content_ids": [], "favorite_folder_ids": [], "tag_ids": []}

    s1 = rag.create_session("归档1", scope)
    s2 = rag.create_session("归档2", scope)
    s3 = rag.create_session("活跃1", scope)
    rag.set_session_archived(s1["id"], True)
    rag.set_session_archived(s2["id"], True)

    deleted = rag.delete_archived_sessions()
    assert deleted == 2
    assert rag.list_sessions(archived=True) == []
    active = rag.list_sessions(archived=False)
    assert [s["id"] for s in active] == [s3["id"]]
    assert rag.delete_archived_sessions() == 0
