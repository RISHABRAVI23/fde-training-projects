"""SQLite connection handling and the schema.

SQLite (Python's built-in sqlite3) keeps the drill runnable without Docker.
The SQL is written to be portable to PostgreSQL.
"""

import os
import sqlite3
from collections.abc import Iterator

DEFAULT_DB_PATH = "tickets.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    email   TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    venue       TEXT    NOT NULL,
    starts_at   TEXT    NOT NULL,   -- ISO 8601 in UTC, e.g. '2026-12-31T18:00:00'
    capacity    INTEGER NOT NULL CHECK (capacity > 0),
    price_paise INTEGER NOT NULL CHECK (price_paise >= 0)
);

CREATE TABLE IF NOT EXISTS bookings (
    id          INTEGER PRIMARY KEY,
    event_id    INTEGER NOT NULL REFERENCES events (id),
    user_id     INTEGER REFERENCES users (id),      -- NULL for a guest checkout
    guest_email TEXT,
    quantity    INTEGER NOT NULL,
    total_paise INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'confirmed'
                        CHECK (status IN ('confirmed', 'cancelled')),
    created_at  TEXT    NOT NULL,
    CHECK (user_id IS NOT NULL OR guest_email IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS bookings_event_id_idx ON bookings (event_id);
CREATE INDEX IF NOT EXISTS bookings_user_id_idx ON bookings (user_id);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key        TEXT PRIMARY KEY,
    booking_id INTEGER NOT NULL REFERENCES bookings (id)
);
"""


def db_path() -> str:
    return os.environ.get("TICKETS_DB", DEFAULT_DB_PATH)


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI dependency: one connection per request, always closed."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
