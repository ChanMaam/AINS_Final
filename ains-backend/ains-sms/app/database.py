import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "ains.db")


def _connect() -> sqlite3.Connection:
    # timeout helps SQLite wait instead of instantly failing on locks
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row

    # ✅ Fix "database is locked" issues
    conn.execute("PRAGMA journal_mode=WAL;")        # better concurrency
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")       # wait 5s for locks

    return conn


@contextmanager
def get_db():
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()
