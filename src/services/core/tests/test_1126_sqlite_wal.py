from datetime import UTC, datetime

from app.db.models import AppSettingRow
from app.db.store import SQLiteStore


def _pragma(store: SQLiteStore, name: str):
    with store.engine.connect() as connection:
        return connection.exec_driver_sql(f"PRAGMA {name}").scalar_one()


def test_disk_database_uses_wal_normal_and_keeps_commit_rollback_after_reopen(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'knowledge.db').as_posix()}"
    store = SQLiteStore(database_url)

    assert _pragma(store, "journal_mode").lower() == "wal"
    assert _pragma(store, "synchronous") == 1
    assert _pragma(store, "busy_timeout") == 5000

    store.set_setting("committed", "visible")
    try:
        with store.session_factory.begin() as session:
            session.add(
                AppSettingRow(
                    key="rolled-back",
                    value="discarded",
                    updated_at=datetime.now(UTC),
                )
            )
            raise RuntimeError("rollback probe")
    except RuntimeError as error:
        assert str(error) == "rollback probe"

    store.engine.dispose()
    reopened = SQLiteStore(database_url)

    assert _pragma(reopened, "journal_mode").lower() == "wal"
    assert _pragma(reopened, "synchronous") == 1
    assert _pragma(reopened, "busy_timeout") == 5000
    assert reopened.get_setting("committed") == "visible"
    assert reopened.get_setting("rolled-back") is None
    assert reopened.export_snapshot()["settings"]["committed"] == "visible"
    reopened.engine.dispose()


def test_in_memory_databases_keep_memory_journal_and_full_synchronous():
    for database_url in ("sqlite://", "sqlite:///:memory:"):
        store = SQLiteStore(database_url)

        assert _pragma(store, "journal_mode").lower() == "memory"
        assert _pragma(store, "synchronous") == 2

        store.engine.dispose()
