from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect


def test_initial_migration_up_and_down(tmp_path) -> None:
    database_path = Path(tmp_path) / "migration.db"
    core_root = Path(__file__).parents[1]
    config = Config(str(core_root / "alembic.ini"))
    config.set_main_option("script_location", str(core_root / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")

    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{database_path.as_posix()}")
    tables = set(inspect(engine).get_table_names())
    content_columns = {column["name"] for column in inspect(engine).get_columns("content_items")}
    assert {
        "published_at",
        "acquired_at",
        "category",
        "favorite",
        "deleted_at",
        "processing_model",
        "introduction",
    } <= content_columns
    folder_columns = {column["name"] for column in inspect(engine).get_columns("favorite_folders")}
    assert "parent_id" in folder_columns
    feedback_columns = {column["name"] for column in inspect(engine).get_columns("summary_feedback")}
    assert "context_json" in feedback_columns
    event_columns = {column["name"] for column in inspect(engine).get_columns("job_events")}
    assert {
        "job_id",
        "sequence",
        "attempt",
        "event_type",
        "occurred_at",
    } <= event_columns

    assert {
        "alembic_version",
        "content_items",
        "analysis_runs",
        "jobs",
        "job_events",
        "content_summaries",
        "summary_versions",
        "summary_feedback",
        "job_feedback",
        "app_settings",
        "platform_connections",
        "rag_developer_tag_reviews",
        "tags",
        "content_tags",
        "asr_segments",
        "asr_performance_samples",
    } <= tables

    segment_columns = {
        column["name"] for column in inspect(engine).get_columns("asr_segments")
    }
    assert {
        "job_id",
        "config_fingerprint",
        "segment_index",
        "lease_owner",
        "lease_expires_at",
        "worker_generation",
        "text",
        "status",
    } <= segment_columns
    review_columns = {
        column["name"] for column in inspect(engine).get_columns("rag_developer_tag_reviews")
    }
    assert {
        "tag_id", "decision", "reviewer", "candidate_name", "candidate_definition",
        "same_concept", "canonical_tag_id", "material_evidence", "created_at",
    } <= review_columns
    command.downgrade(config, "base")
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}


def test_runtime_schema_upgrades_legacy_ask_chunk_columns(tmp_path) -> None:
    from app.db.store import SQLiteStore

    database_path = Path(tmp_path) / "legacy-ask-index.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    store = SQLiteStore(database_url)
    with store.engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX IF EXISTS ix_ask_index_chunk_source_order")
        connection.exec_driver_sql("DROP INDEX IF EXISTS ix_ask_index_chunks_chunk_ordinal")
        for column in ("chunk_ordinal", "source_refs"):
            connection.exec_driver_sql(f"ALTER TABLE ask_index_chunks DROP COLUMN {column}")
        for column in (
            "chunking_error_code", "chunking_output_tokens", "chunking_input_bytes",
            "chunking_calls", "chunking_model", "chunking_status", "chunking_input_hash",
            "chunking_trace",
        ):
            connection.exec_driver_sql(f"ALTER TABLE ask_index_contents DROP COLUMN {column}")
    store.engine.dispose()

    SQLiteStore(database_url)

    engine = create_engine(database_url)
    chunk_columns = {column["name"] for column in inspect(engine).get_columns("ask_index_chunks")}
    assert {"source_refs", "chunk_ordinal"} <= chunk_columns
    chunk_state_columns = {
        column["name"] for column in inspect(engine).get_columns("ask_index_contents")
    }
    assert {
        "chunking_input_hash", "chunking_status", "chunking_model", "chunking_calls",
        "chunking_input_bytes", "chunking_output_tokens", "chunking_error_code", "chunking_trace",
    } <= chunk_state_columns


def test_runtime_schema_migrates_legacy_categories_once(tmp_path, monkeypatch) -> None:
    from app.db.store import SQLiteStore
    from app.domain.models import ContentKind, SourcePlatform

    migration_setting = "internal_migration_legacy_categories_to_tags"
    database_path = Path(tmp_path) / "legacy-category.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    legacy_store = SQLiteStore(database_url)
    assert legacy_store.get_setting(migration_setting) is None
    content = legacy_store.create_content(
        kind=ContentKind.VIDEO,
        title="旧分类内容",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/legacy-category",
        category="旧分类",
    )
    with legacy_store.engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE content_tags")
        connection.exec_driver_sql("DROP TABLE tags")
    legacy_store.engine.dispose()

    original_ensure_runtime_schema = SQLiteStore._ensure_runtime_schema

    def interrupt_after_create_all(self, **kwargs):
        raise RuntimeError("injected runtime schema failure")

    monkeypatch.setattr(SQLiteStore, "_ensure_runtime_schema", interrupt_after_create_all)
    with pytest.raises(RuntimeError, match="injected runtime schema failure"):
        SQLiteStore(database_url)
    assert legacy_store.get_setting(migration_setting) == "pending"
    monkeypatch.setattr(SQLiteStore, "_ensure_runtime_schema", original_ensure_runtime_schema)

    migrated_store = SQLiteStore(database_url)
    assert migrated_store.get_setting(migration_setting) == "done"
    assert migrated_store.tag_names(content.id) == ["旧分类"]
    tag_id = migrated_store.tag_ids(content.id)[0]
    migrated_store.delete_tag(tag_id)
    migrated_store.engine.dispose()

    restarted_store = SQLiteStore(database_url)
    assert restarted_store.get_setting(migration_setting) == "done"
    assert restarted_store.list_tags() == []
    assert restarted_store.tag_names(content.id) == []
    restarted_store.engine.dispose()

    modern_database_path = Path(tmp_path) / "modern-category.db"
    modern_database_url = f"sqlite:///{modern_database_path.as_posix()}"
    modern_store = SQLiteStore(modern_database_url)
    assert modern_store.get_setting(migration_setting) is None
    deleted_content = modern_store.create_content(
        kind=ContentKind.VIDEO,
        title="已删除标签的内容",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/deleted-category",
        category="已删除标签",
    )
    unbound_content = modern_store.create_content(
        kind=ContentKind.VIDEO,
        title="已解绑标签的内容",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/unbound-category",
        category="已解绑标签",
    )
    modern_store.delete_tag(modern_store.tag_ids(deleted_content.id)[0])
    modern_store.update_content(unbound_content.id, tag_ids=[])
    modern_store.engine.dispose()

    restarted_modern_store = SQLiteStore(modern_database_url)
    assert restarted_modern_store.get_setting(migration_setting) is None
    assert (
        restarted_modern_store.get_content(deleted_content.id).category == "已删除标签"
    )
    assert (
        restarted_modern_store.get_content(unbound_content.id).category == "已解绑标签"
    )
    assert [tag.name for tag in restarted_modern_store.list_tags()] == ["已解绑标签"]
    assert restarted_modern_store.tag_names(deleted_content.id) == []
    assert restarted_modern_store.tag_names(unbound_content.id) == []
    restarted_modern_store.engine.dispose()


def test_taxonomy_migration_converts_0009_categories_before_store_start(tmp_path) -> None:
    from app.db.store import SQLiteStore

    database_path = Path(tmp_path) / "0009-category.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    core_root = Path(__file__).parents[1]
    config = Config(str(core_root / "alembic.ini"))
    config.set_main_option("script_location", str(core_root / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url)

    command.upgrade(config, "0009_job_events")
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for content_id in ("legacy-one", "legacy-two"):
            connection.exec_driver_sql(
                "INSERT INTO content_items "
                "(id, kind, title, platform, category, created_at, updated_at) "
                "VALUES (?, 'video', ?, 'bilibili', 'legacy-category', ?, ?)",
                (
                    content_id,
                    content_id,
                    "2026-11-30T00:00:00+00:00",
                    "2026-11-30T00:00:00+00:00",
                ),
            )
    engine.dispose()

    command.upgrade(config, "head")
    store = SQLiteStore(database_url)
    assert store.tag_names("legacy-one") == ["legacy-category"]
    assert store.tag_names("legacy-two") == ["legacy-category"]
    assert store.tag_ids("legacy-one") == store.tag_ids("legacy-two")
    assert [tag.name for tag in store.list_tags()] == ["legacy-category"]
    store.engine.dispose()

    restarted_store = SQLiteStore(database_url)
    assert [tag.name for tag in restarted_store.list_tags()] == ["legacy-category"]
    restarted_store.engine.dispose()
