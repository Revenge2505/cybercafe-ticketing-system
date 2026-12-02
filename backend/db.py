"""SQLite storage for Cyber Counter."""
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stations (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    type         TEXT NOT NULL,
    out_of_order INTEGER NOT NULL DEFAULT 0,
    removed      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS plans (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    type    TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes > 0),
    price   INTEGER NOT NULL CHECK (price >= 0),
    removed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tickets (
    code         TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    minutes      INTEGER NOT NULL,
    minutes_left INTEGER NOT NULL CHECK (minutes_left >= 0),
    customer     TEXT NOT NULL DEFAULT '',
    sold_at      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY,
    station_id   INTEGER NOT NULL REFERENCES stations(id),
    customer     TEXT NOT NULL DEFAULT '',
    phone        TEXT NOT NULL DEFAULT '',
    started_at   INTEGER NOT NULL,
    paid_minutes INTEGER NOT NULL,
    ended_at     INTEGER,
    ticket_code  TEXT REFERENCES tickets(code)
);
-- A station can have only one running session, even if two counters click at once.
CREATE UNIQUE INDEX IF NOT EXISTS one_running_session
    ON sessions(station_id) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS dues (
    id         INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    amount     INTEGER NOT NULL,
    plan_label TEXT NOT NULL,
    kind       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bookings (
    id             INTEGER PRIMARY KEY,
    station_id     INTEGER NOT NULL REFERENCES stations(id),
    customer       TEXT NOT NULL,
    phone          TEXT NOT NULL DEFAULT '',
    starts_at      INTEGER NOT NULL,
    minutes        INTEGER NOT NULL,
    advance        INTEGER NOT NULL DEFAULT 0,
    advance_method TEXT NOT NULL DEFAULT 'UPI',
    status         TEXT NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open', 'done', 'cancel', 'noshow'))
);
CREATE TABLE IF NOT EXISTS queue (
    id        INTEGER PRIMARY KEY,
    token     INTEGER NOT NULL,
    customer  TEXT NOT NULL,
    type      TEXT NOT NULL,
    joined_at INTEGER NOT NULL
);
-- Payments are never deleted, only voided, so the day's cash always adds up.
CREATE TABLE IF NOT EXISTS payments (
    id         INTEGER PRIMARY KEY,
    at         INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    method     TEXT NOT NULL CHECK (method IN ('UPI', 'Cash')),
    kind       TEXT NOT NULL,
    plan_label TEXT NOT NULL DEFAULT '',
    station_id INTEGER,
    customer   TEXT NOT NULL DEFAULT '',
    voided     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS payments_by_time ON payments(at);
CREATE INDEX IF NOT EXISTS sessions_by_start ON sessions(started_at);
"""

DEFAULT_STATIONS = (
    [(f"PC {i:02d}", "PC") for i in range(1, 7)]
    + [(f"Rig {i:02d}", "Gaming PC") for i in range(1, 5)]
    + [(f"PS5 {i:02d}", "PS5") for i in range(1, 3)]
)
DEFAULT_PLANS = [
    ("30 min", "PC", 30, 20), ("1 hour", "PC", 60, 35), ("3 hours", "PC", 180, 90),
    ("1 hour", "Gaming PC", 60, 60), ("3 hours", "Gaming PC", 180, 150),
    ("1 hour · 2 players", "PS5", 60, 120), ("1 hour · 4 players", "PS5", 60, 180),
]


def connect(path: str) -> sqlite3.Connection:
    # isolation_level=None: we open transactions ourselves with BEGIN IMMEDIATE.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")  # readers don't block the writer
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 0:
        with transaction(conn):
            conn.executemany("INSERT INTO stations(name, type) VALUES (?, ?)", DEFAULT_STATIONS)
            conn.executemany(
                "INSERT INTO plans(name, type, minutes, price) VALUES (?, ?, ?, ?)", DEFAULT_PLANS)
            conn.execute("INSERT OR IGNORE INTO settings VALUES ('cafe', 'Cyber Counter')")


@contextmanager
def transaction(conn: sqlite3.Connection):
    """All-or-nothing writes. IMMEDIATE takes the write lock up front, so two
    counters changing the same thing are handled one after the other."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def get_setting(conn, key, default=""):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))
