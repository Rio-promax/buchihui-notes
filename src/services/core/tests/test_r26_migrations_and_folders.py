from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.db.models import Base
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


def test_r26_delete_parent_folder_nulls_children_on_legacy_table_and_cleans_dangling(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_folders.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    store = SQLiteStore(db_url)

    # Simulate a legacy favorite_folders table without ON DELETE SET NULL FK on parent_id
    with store.engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.exec_driver_sql("DROP TABLE content_favorite_folders")
        conn.exec_driver_sql("DROP TABLE favorite_folders")
        conn.exec_driver_sql(
            "CREATE TABLE favorite_folders ("
            "id VARCHAR(80) PRIMARY KEY, "
            "name VARCHAR(120) NOT NULL UNIQUE, "
            "created_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE content_favorite_folders ("
            "content_id VARCHAR(80) NOT NULL, "
            "folder_id VARCHAR(80) NOT NULL, "
            "created_at DATETIME NOT NULL, "
            "PRIMARY KEY (content_id, folder_id))"
        )
    store.engine.dispose()

    reopened = SQLiteStore(db_url)
    parent = reopened.create_favorite_folder("父目录")
    child = reopened.create_favorite_folder("子目录", parent_id=parent.id)
    grandchild = reopened.create_favorite_folder("孙目录", parent_id=child.id)
    item = reopened.create_content(
        kind=ContentKind.ARTICLE,
        title="子目录内容",
        platform=SourcePlatform.LOCAL,
        canonical_url=None,
        content_hash="h-r26",
    )
    reopened.update_content(item.id, favorite=True, favorite_folder_ids=[child.id, grandchild.id])

    reopened.delete_favorite_folder(parent.id)
    folders = {f.id: f for f in reopened.list_favorite_folders()}
    assert parent.id not in folders
    assert folders[child.id].parent_id is None
    assert folders[grandchild.id].parent_id == child.id
    assert set(reopened.favorite_folder_ids(item.id)) == {child.id, grandchild.id}

    # Inject a dangling parent_id and verify startup _ensure_runtime_schema cleans it
    with reopened.engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE favorite_folders SET parent_id = 'missing-parent' WHERE id = :cid",
            {"cid": child.id},
        )
    reopened.engine.dispose()

    cleaned = SQLiteStore(db_url)
    assert {f.id: f for f in cleaned.list_favorite_folders()}[child.id].parent_id is None
