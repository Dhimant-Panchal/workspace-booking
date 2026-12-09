from __future__ import annotations

import sqlite3
from pathlib import Path

from app.auth import hash_password

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"
DEMO_PASSWORD = "password123"


def get_connection(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _seed_data(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO locations (id, name, timezone) VALUES (?, ?, ?)",
        [
            (1, "London Central", "Europe/London"),
            (2, "Manchester Deansgate", "Europe/London"),
            (3, "New York Midtown", "America/New_York"),
        ],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO rooms (id, location_id, name, capacity) VALUES (?, ?, ?, ?)",
        [
            (1, 1, "Focus Pod A", 4),
            (2, 1, "Boardroom B", 10),
            (3, 1, "Thames Meeting Room", 6),
            (4, 1, "Quiet Booth 1", 2),
            (5, 2, "Canal View Room", 8),
            (6, 2, "Workshop Studio", 12),
            (7, 3, "Bryant Park Suite", 8),
            (8, 3, "Lexington Huddle", 4),
        ],
    )
    seeded_users = [
        (1, "alice.morgan@example.com", "Alice Morgan"),
        (2, "bob.chen@example.com", "Bob Chen"),
        (3, "claire.patel@example.com", "Claire Patel"),
        (4, "david.kim@example.com", "David Kim"),
        (5, "elena.rossi@example.com", "Elena Rossi"),
        (6, "marcus.wright@example.com", "Marcus Wright"),
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO users (id, email, full_name, password_hash) VALUES (?, ?, ?, ?)",
        [
            (uid, email, name, hash_password(DEMO_PASSWORD))
            for uid, email, name in seeded_users
        ],
    )


def init_db(db_path: Path | str) -> None:
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = get_connection(db_path)
    try:
        conn.executescript(schema_sql)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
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
        conn.execute("DELETE FROM sessions;")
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
