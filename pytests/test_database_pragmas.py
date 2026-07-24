from sqlite3 import connect

from src.common.database.database import _SQLITE_BUSY_TIMEOUT_MS, set_sqlite_pragma


def test_sqlite_connections_wait_for_transient_write_locks() -> None:
    connection = connect(":memory:")
    try:
        set_sqlite_pragma(connection, None)
        busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()
    finally:
        connection.close()

    assert busy_timeout == (_SQLITE_BUSY_TIMEOUT_MS,)
