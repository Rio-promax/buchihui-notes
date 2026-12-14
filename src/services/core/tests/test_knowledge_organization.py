from __future__ import annotations

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from threading import Event
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event

from app.api.main import _sync_content_organization_metadata, create_app
from app.api.schemas import (
    AskScopeRequest,
    TriageApplyRequest,
    TriagePreviewRequest,
    TriageRefineMaybeRequest,
    TriageSuggestRequest,
)
from app.db.models import ContentFavoriteFolderRow, FavoriteFolderRow
from app.db.rag_store import RagStore
from app.db.store import SQLiteStore
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform, resolve_effective_domain_ids


def _create_content(store: SQLiteStore, *, favorite: bool = False):
    return store.create_content(
        kind=ContentKind.ARTICLE,
        title="Organization test",
        platform=SourcePlatform.WEB,
        favorite=favorite,
    )


def _seed_legacy_folder(store: SQLiteStore, content_id: str, folder_id: str = "legacy-folder") -> None:
    now = datetime.now(UTC)
    with store.session_factory.begin() as session:
        session.add(FavoriteFolderRow(
            id=folder_id, name="legacy", parent_id=None, created_at=now, updated_at=now,
        ))
        session.flush()
        session.add(ContentFavoriteFolderRow(
            content_id=content_id, folder_id=folder_id, created_at=now,
        ))


def test_concurrent_batch_tag_appends_preserve_both_changes(tmp_path) -> None:
    url = f"sqlite:///{(tmp_path / 'concurrent.db').as_posix()}"
    first = SQLiteStore(url)
    second = SQLiteStore(url)
    content = _create_content(first)
    first.create_analysis_run(content.id, AnalysisSettings(model="test-model"))
    archive = tmp_path / "archive"
    archive.mkdir()
    record_path = archive / "record.json"
    record_path.write_text(json.dumps({"content_id": content.id, "tags": []}), encoding="utf-8")
    entry = first.get_history_entry(content.id)
    entry.job.metadata["archive_path"] = str(archive)
    first.save_job(entry.job)
    tag_a = first.create_tag("first")
    tag_b = first.create_tag("second")
    first_has_read = Event()
    second_is_writing = Event()

    @event.listens_for(first.engine, "after_cursor_execute")
    def pause_after_read(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT content_tags.tag_id"):
            first_has_read.set()
            assert second_is_writing.wait(5)

    @event.listens_for(second.engine, "before_cursor_execute")
    def signal_write_attempt(conn, cursor, statement, parameters, context, executemany):
        if statement == "BEGIN IMMEDIATE":
            second_is_writing.set()

    def append_and_sync(store, tag):
        report = store.batch_organize([content.id], operation="add_tags", tag_ids=[tag.id])
        for content_id in report["succeeded"]:
            _sync_content_organization_metadata(store, content_id)
        return report

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(append_and_sync, first, tag_a)
        assert first_has_read.wait(5)
        future_b = pool.submit(append_and_sync, second, tag_b)
        assert future_a.result(timeout=10)["succeeded"] == [content.id]
        assert future_b.result(timeout=10)["succeeded"] == [content.id]

    assert set(first.tag_ids(content.id)) == {tag_a.id, tag_b.id}
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert set(record["tags"]) == set(first.tag_names(content.id)) == {"first", "second"}


def test_effective_domains_keep_auto_manual_and_cleared_states_separate() -> None:
    assert resolve_effective_domain_ids("auto", [], ["T15", "T16"]) == ("T15", "T16")
    assert resolve_effective_domain_ids("manual", ["T01"], ["T15"]) == ("T01",)
    assert resolve_effective_domain_ids("cleared", [], ["T15"]) == ()


def test_content_organization_metadata_persists_and_survives_reclassification(tmp_path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'knowledge.db').as_posix()}")
    content = _create_content(store)
    rag_store = RagStore(store)
    rag_store.initialize_catalog()

    rag_store.replace_topics(
        content.id,
        source_version="source-v1",
        material_level="M1",
        topics=[{"topic_id": "T15", "role": "primary", "discussion": "substantive"}],
        source_refs=["segment-1"],
    )
    assert store.get_content(content.id).domain_ids == ("T15",)

    store.update_content(
        content.id,
        starred=True,
        purposes=["knowledge", "tool", "knowledge"],
        domain_ids=["T01"],
    )
    rag_store.replace_topics(
        content.id,
        source_version="source-v2",
        material_level="M1",
        topics=[{"topic_id": "T16", "role": "primary", "discussion": "substantive"}],
        source_refs=["segment-2"],
    )
    manual = store.get_content(content.id)
    assert manual.starred is True
    assert manual.purposes == ("knowledge", "tool")
    assert manual.domain_override_state == "manual"
    assert manual.domain_ids == ("T01",)

    store.update_content(content.id, domain_ids=[])
    cleared = store.get_content(content.id)
    assert cleared.domain_override_state == "cleared"
    assert cleared.domain_ids == ()

    store.update_content(content.id, domain_reset_to_auto=True, purposes=[])
    automatic = store.get_content(content.id)
    assert automatic.domain_override_state == "auto"
    assert automatic.domain_ids == ("T16",)
    assert automatic.purposes == ()


def test_runtime_schema_adds_organization_columns_without_promoting_legacy_favorite(tmp_path) -> None:
    database_path = tmp_path / "legacy.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    store = SQLiteStore(database_url)
    content = _create_content(store, favorite=True)
    with store.engine.begin() as connection:
        for column in (
            "manual_domain_ids",
            "domain_override_state",
            "purposes",
            "starred",
        ):
            connection.exec_driver_sql(f"ALTER TABLE content_items DROP COLUMN {column}")
    store.engine.dispose()

    upgraded = SQLiteStore(database_url)
    restored = upgraded.get_content(content.id)
    assert restored.favorite is True
    assert restored.starred is False
    assert restored.purposes == ()
    assert restored.domain_override_state == "auto"
    assert restored.domain_ids == ()


def test_content_api_uses_new_organization_fields_and_rejects_legacy_writes(tmp_path) -> None:
    app = create_app("sqlite:///:memory:", tmp_path / "archive")
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/contents",
            json={
                "kind": "article",
                "title": "API organization test",
                "platform": "web",
                "starred": True,
                "purposes": ["knowledge"],
                "domain_ids": ["T15"],
            },
        )
        assert created.status_code == 201
        content = created.json()
        assert content["starred"] is True
        assert content["purposes"] == ["knowledge"]
        assert content["domain_ids"] == ["T15"]
        assert content["domain_names"] == ["人工智能"]
        assert content["domain_override_state"] == "manual"
        assert "favorite" not in content
        assert "favorite_folder_ids" not in content

        path = f"/api/v1/contents/{content['id']}"
        tag = client.post("/api/v1/tags", json={"name": "待复习"}).json()
        updated = client.patch(path, json={
            "tag_ids": [tag["id"]],
            "domain_ids": ["T15", "T01"],
            "purposes": ["tool"],
        })
        assert updated.status_code == 200
        persisted = client.get(path).json()
        assert persisted["tag_ids"] == [tag["id"]]
        assert set(persisted["domain_ids"]) == {"T15", "T01"}
        assert persisted["purposes"] == ["tool"]
        assert persisted["starred"] is True

        cleared = client.patch(path, json={"domain_ids": [], "purposes": []})
        assert cleared.status_code == 200
        persisted = client.get(path).json()
        assert persisted["domain_ids"] == []
        assert persisted["domain_override_state"] == "cleared"
        assert persisted["purposes"] == []
        assert persisted["tag_ids"] == [tag["id"]]

        rejected = client.patch(f"/api/v1/contents/{content['id']}", json={"favorite": True})
        assert rejected.status_code == 422

        rejected_folder = client.post("/api/v1/favorite-folders", json={"name": "old"})
        assert rejected_folder.status_code == 422
        rejected_groups = client.post(
            "/api/v1/contents/batch-groups",
            json={"content_ids": [content["id"]], "mode": "append", "folder_ids": ["old"]},
        )
        assert rejected_groups.status_code == 422


def test_ask_scope_forbids_legacy_fields_and_requires_selected_ids() -> None:
    with pytest.raises(ValidationError):
        AskScopeRequest.model_validate({"kind": "all", "favorite_folder_ids": ["legacy"]})
    with pytest.raises(ValidationError):
        AskScopeRequest.model_validate({"kind": "selected", "content_ids": []})


def test_triage_phase_requests_reject_unknown_outer_and_nested_fields() -> None:
    invalid = [
        (TriageSuggestRequest, {"content_ids": ["c1"], "target_kind": "tag", "extra": True}),
        (TriageSuggestRequest, {"content_ids": ["c1"], "target_kind": "tag", "selected_groups": [{"name": "标签", "extra": True}]}),
        (TriagePreviewRequest, {"batch_content_ids": ["c1"], "target_kind": "tag", "extra": True}),
        (TriagePreviewRequest, {"batch_content_ids": ["c1"], "target_kind": "tag", "groups": [{"id": "g1", "name": "标签", "extra": True}]}),
        (TriageRefineMaybeRequest, {"batch_content_ids": ["c1"], "target_kind": "tag", "prior_maybe": [{"group_id": "g1", "content_id": "c1", "extra": True}]}),
        (TriageRefineMaybeRequest, {"batch_content_ids": ["c1"], "target_kind": "tag", "prior_maybe": [{"group_id": "g1", "content_id": "c1"}], "extra": True}),
        (TriageApplyRequest, {"apply_token": "token", "target_kind": "tag", "extra": True}),
        (TriageApplyRequest, {"apply_token": "token", "target_kind": "tag", "groups": [{"client_id": "g1", "name": "标签", "kind": "tag", "extra": True}]}),
        (TriageApplyRequest, {"apply_token": "token", "target_kind": "tag", "assignments": [{"group_client_id": "g1", "content_id": "c1", "extra": True}]}),
    ]
    for model, payload in invalid:
        with pytest.raises(ValidationError):
            model.model_validate(payload)


def test_batch_domain_noop_preserves_auto_and_domain_changes_follow_three_states(tmp_path) -> None:
    store = SQLiteStore(f"sqlite:///{(tmp_path / 'batch.db').as_posix()}")
    content = _create_content(store)
    rag_store = RagStore(store)
    rag_store.initialize_catalog()
    rag_store.replace_topics(
        content.id,
        source_version="source-v1",
        material_level="M1",
        topics=[{"topic_id": "T15", "role": "primary", "discussion": "substantive"}],
        source_refs=["segment-1"],
    )

    unchanged = store.batch_organize(
        [content.id], operation="add_domains", domain_ids=["T15"],
    )
    assert unchanged["skipped"] == [content.id]
    assert store.get_content(content.id).domain_override_state == "auto"

    added = store.batch_organize(
        [content.id], operation="add_domains", domain_ids=["T01"],
    )
    assert added["succeeded"] == [content.id]
    assert store.get_content(content.id).domain_ids == ("T15", "T01")
    assert store.get_content(content.id).domain_override_state == "manual"

    removed = store.batch_organize(
        [content.id], operation="remove_domains", domain_ids=["T01", "T15"],
    )
    assert removed["succeeded"] == [content.id]
    assert store.get_content(content.id).domain_override_state == "cleared"
    assert store.get_content(content.id).domain_ids == ()

    reset = store.batch_organize([content.id], operation="reset_domains_to_auto")
    assert reset["succeeded"] == [content.id]
    assert store.get_content(content.id).domain_override_state == "auto"
    assert store.get_content(content.id).domain_ids == ("T15",)


def test_legacy_folder_upgrade_creates_full_backup_and_leaves_empty_tables(tmp_path) -> None:
    database_path = tmp_path / "old.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    store = SQLiteStore(database_url)
    content = _create_content(store, favorite=True)
    _seed_legacy_folder(store, content.id)
    with store.session_factory.begin() as session:
        now = datetime.now(UTC)
        session.add(FavoriteFolderRow(
            id="nested-folder", name="Nested", parent_id="legacy-folder",
            created_at=now, updated_at=now,
        ))
        session.flush()
        session.add(ContentFavoriteFolderRow(
            content_id=content.id, folder_id="nested-folder", created_at=now,
        ))
    tag = store.create_tag("retained")
    store.update_content(content.id, tag_ids=[tag.id])
    legacy_scope = {"kind": "all", "tag_ids": [tag.id]}
    rag_store = RagStore(store)
    session_id = rag_store.create_session("Legacy", legacy_scope)["id"]
    query_id = rag_store.create_query(session_id, "Saved question", legacy_scope)["id"]
    legacy_folder_scope = {"kind": "favorites", "favorite_folder_ids": ["nested-folder"],
                           "content_ids": [content.id]}
    folder_session_id = rag_store.create_session("Folder", legacy_folder_scope)["id"]
    with store.engine.begin() as connection:
        connection.exec_driver_sql(
            "DELETE FROM app_settings WHERE key = 'migration_20261210_favorite_folders_cleared'"
        )
    store.engine.dispose()

    upgraded = SQLiteStore(database_url)
    assert upgraded.get_content(content.id).favorite is True
    assert upgraded.get_content(content.id).starred is False
    with upgraded.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM favorite_folders").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM content_favorite_folders").scalar_one() == 0
    backup_paths = list(tmp_path.glob("old.pre-folder-cleanup-*.db"))
    assert len(backup_paths) == 1
    upgraded_rag = RagStore(upgraded)
    assert upgraded.tag_ids(content.id) == [tag.id]
    assert upgraded_rag.get_session(session_id)["scope"] == legacy_scope
    assert upgraded_rag.get_query(query_id)["scope"] == legacy_scope
    assert upgraded_rag.get_session(folder_session_id)["scope"] == legacy_folder_scope

    # Restore into a separate database and read the old tables directly.
    rolled_back_path = tmp_path / "rolled-back.db"
    with closing(sqlite3.connect(backup_paths[0])) as backup:
        with closing(sqlite3.connect(rolled_back_path)) as restored:
            backup.backup(restored)
    with closing(sqlite3.connect(rolled_back_path)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("PRAGMA foreign_key_check").fetchall() == []
        assert restored.execute("SELECT id, favorite FROM content_items").fetchall() == [(content.id, 1)]
        assert restored.execute("SELECT id, parent_id FROM favorite_folders ORDER BY id").fetchall() == [
            ("legacy-folder", None), ("nested-folder", "legacy-folder"),
        ]
        assert restored.execute("SELECT folder_id FROM content_favorite_folders WHERE content_id = ? ORDER BY folder_id",
                                (content.id,)).fetchall() == [("legacy-folder",), ("nested-folder",)]
        assert restored.execute("SELECT tag_id FROM content_tags WHERE content_id = ?",
                                (content.id,)).fetchall() == [(tag.id,)]
        assert restored.execute("SELECT id FROM rag_queries").fetchall() == [(query_id,)]


def test_restore_snapshot_remaps_scope_columns_and_never_restores_folder_rows(tmp_path) -> None:
    source = SQLiteStore(f"sqlite:///{(tmp_path / 'source.db').as_posix()}")
    content = _create_content(source)
    _seed_legacy_folder(source, content.id)
    tag = source.create_tag("shared")
    source.update_content(content.id, tag_ids=[tag.id])
    source_rag = RagStore(source)
    session = source_rag.create_session(
        "legacy scope", {"kind": "filtered", "content_ids": [content.id], "tag_ids": [tag.id]},
    )
    query = source_rag.create_query(session["id"], "question", session["scope"])
    snapshot = source.export_snapshot()

    target = SQLiteStore(f"sqlite:///{(tmp_path / 'target.db').as_posix()}")
    replacement_tag = target.create_tag("shared")
    target.restore_snapshot(snapshot)
    restored = RagStore(target).get_session(session["id"])
    restored_query = RagStore(target).get_query(query["id"])
    assert restored["scope"]["tag_ids"] == [replacement_tag.id]
    assert restored_query["scope"]["tag_ids"] == [replacement_tag.id]
    with target.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM favorite_folders").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM content_favorite_folders").scalar_one() == 0
