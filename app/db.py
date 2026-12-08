from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _seed_data(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO locations (id, name, timezone) VALUES (?, ?, ?)",
        (1, "Neptune HQ", "UTC"),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO rooms (id, location_id, name, capacity) VALUES (?, ?, ?, ?)",
        [
            (1, 1, "Focus Pod A", 4),
            (2, 1, "Boardroom B", 10),
        ],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO users (id, email, full_name) VALUES (?, ?, ?)",
        [
            (1, "alice@example.com", "Alice"),
            (2, "bob@example.com", "Bob"),
        ],
    )


def init_db(db_path: Path | str) -> None:
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = get_connection(db_path)
    try:
        conn.executescript(schema_sql)
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("BEGIN IMMEDIATE;")
        _seed_data(conn)
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def reset_db(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE;")
    try:
        conn.execute("DELETE FROM bookings;")
        conn.execute("DELETE FROM rooms;")
        conn.execute("DELETE FROM users;")
        conn.execute("DELETE FROM locations;")
        _seed_data(conn)
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
