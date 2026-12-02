"""Load sqlite-vec on the DBAPI connection that will use its virtual tables."""

import sqlite3


class SQLiteVecUnavailableError(RuntimeError):
    """sqlite-vec could not be loaded on this SQLite connection."""


def load_sqlite_vec(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("SELECT vec_version()").fetchone()
        return
    except sqlite3.OperationalError:
        pass

    try:
        import sqlite_vec

        connection.enable_load_extension(True)
        try:
            sqlite_vec.load(connection)
        finally:
            connection.enable_load_extension(False)
    except Exception as error:
        raise SQLiteVecUnavailableError(
            "sqlite-vec 未安装或无法载入；请安装项目依赖 sqlite-vec"
        ) from error
