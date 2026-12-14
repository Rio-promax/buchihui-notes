from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.db.models import Base, ContentFavoriteFolderRow, FavoriteFolderRow
from app.db.store import SQLiteStore
from app.domain.models import ContentKind, SourcePlatform


def test_r26_alembic_head_matches_orm_metadata_and_is_idempotent(tmp_path: Path) -> None:
    core_root = Path(__file__).parents[1]
    alembic_db = tmp_path / "alembic.db"
    config = Config(str(core_root / "alembic.ini"))
    config.set_main_option("script_location", str(core_root / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{alembic_db.as_posix()}")

    command.upgrade(config, "head")
    # Running upgrade again must be a clean no-op
    command.upgrade(config, "head")

    orm_db = tmp_path / "orm.db"
    orm_engine = create_engine(f"sqlite:///{orm_db.as_posix()}")
    Base.metadata.create_all(orm_engine)
    alembic_engine = create_engine(f"sqlite:///{alembic_db.as_posix()}")

    alembic_insp = inspect(alembic_engine)
    orm_insp = inspect(orm_engine)
    alembic_tables = set(alembic_insp.get_table_names()) - {"alembic_version"}
    orm_tables = set(orm_insp.get_table_names())
    assert alembic_tables == orm_tables

    for table in sorted(orm_tables):
        a_cols = {c["name"] for c in alembic_insp.get_columns(table)}
        o_cols = {c["name"] for c in orm_insp.get_columns(table)}
        assert a_cols == o_cols, f"column mismatch on {table}: {a_cols ^ o_cols}"


def test_r26_startup_clears_legacy_folder_rows_without_dropping_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_folders.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    store = SQLiteStore(db_url)
    content = store.create_content(
        kind=ContentKind.ARTICLE,
        title="旧收藏夹内容",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h-r26",
        favorite=True,
    )
    now = datetime.now(UTC)
    with store.session_factory.begin() as session:
        session.add(FavoriteFolderRow(
            id="legacy-folder", name="旧目录", parent_id=None,
            created_at=now, updated_at=now,
        ))
        session.flush()
        session.add(ContentFavoriteFolderRow(
            content_id=content.id, folder_id="legacy-folder", created_at=now,
        ))
    with store.engine.begin() as conn:
        conn.exec_driver_sql(
            "DELETE FROM app_settings WHERE key = 'migration_20261210_favorite_folders_cleared'"
        )
    store.engine.dispose()

    upgraded = SQLiteStore(db_url)
    restored = upgraded.get_content(content.id)
    assert restored.favorite is True
    assert restored.starred is False
    assert "favorite_folders" in inspect(upgraded.engine).get_table_names()
    assert "content_favorite_folders" in inspect(upgraded.engine).get_table_names()
    with upgraded.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM favorite_folders").scalar_one() == 0
        assert connection.exec_driver_sql("SELECT COUNT(*) FROM content_favorite_folders").scalar_one() == 0


def test_submission_item_migration_backfills_existing_job_keys(tmp_path: Path) -> None:
    core_root = Path(__file__).parents[1]
    db_path = tmp_path / "legacy_submission_keys.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    binding = {
        "platform": "bilibili",
        "canonical_identity": "https://www.bilibili.com/video/BVlegacy",
        "settings": {"summary_style": "general"},
    }
    metadata = {
        "submission_item_id": "00000000-0000-0000-0000-000000000021",
        "submission_binding": binding,
    }
    created_at = datetime.now(UTC).isoformat()
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) VALUES ('0021_submission_item_receipts')"
        )
        connection.exec_driver_sql(
            "CREATE TABLE submission_item_receipts ("
            "submission_item_id VARCHAR(36) NOT NULL PRIMARY KEY, "
            "binding_json JSON NOT NULL, response_json JSON NOT NULL, "
            "created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE jobs (id VARCHAR(80) PRIMARY KEY, metadata_json JSON NOT NULL, "
            "created_at DATETIME NOT NULL)"
        )
        connection.execute(
            text("INSERT INTO jobs (id, metadata_json, created_at) VALUES (:id, :metadata, :created_at)"),
            {"id": "job-legacy", "metadata": json.dumps(metadata), "created_at": created_at},
        )

    config = Config(str(core_root / "alembic.ini"))
    config.set_main_option("script_location", str(core_root / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(config, "head")

    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT binding_json, response_json, job_id "
                "FROM submission_item_receipts "
                "WHERE submission_item_id = :submission_item_id"
            ),
            {"submission_item_id": metadata["submission_item_id"]},
        ).mappings().one()
    assert json.loads(row["binding_json"]) == binding
    assert json.loads(row["response_json"]) == {}
    assert row["job_id"] == "job-legacy"
