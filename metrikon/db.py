"""Database access. One connection, one schema, no magic."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .config import DATA, ROOT  # noqa: F401  (re-exported for modules)

# Lets you run the pipeline or the tests on a separate database without
# touching the working one. Human decisions are the most valuable thing in it
# and must never be experimented on.
DB_PATH = Path(os.environ.get("METRIKON_DB") or (DATA / "archive.db"))
SCHEMA = Path(__file__).resolve().parent / "schema.sql"


# Long background stages (stitching, template clustering) write to the same
# database as the web queue. In WAL mode readers are not blocked, but there is
# a single writer, and while it holds a transaction the queue's card-locking
# requests fail. The default 5 s is not enough, so we wait longer: a slow
# answer to the operator is better than a spurious 500.
BUSY_TIMEOUT_MS = 30_000


_MIGRATED: set[str] = set()


def migrate(conn: sqlite3.Connection) -> None:
    """Migrations for two-way sync between a worker copy and the hub (sync.py).

    Decision ids differ between copies, so decisions are identified by a
    global uid. Old decisions get uid = 'legacy-<id>': both copies grew from
    the same snapshot, so their old ids coincide and give the same uid. New
    ones get a random uid from a trigger, independent of who inserts them.
    """
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "review_decision" in have:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(review_decision)")}
        if "uid" not in cols:
            conn.execute("ALTER TABLE review_decision ADD COLUMN uid TEXT")
        conn.execute("UPDATE review_decision SET uid = 'legacy-' || id WHERE uid IS NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_decision_uid ON review_decision(uid)")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_decision_uid
            AFTER INSERT ON review_decision WHEN NEW.uid IS NULL
            BEGIN UPDATE review_decision SET uid = lower(hex(randomblob(16))) WHERE id = NEW.id; END""")
    conn.execute("CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT)")
    # Live state of remote compute: worker heartbeat and last progress line.
    if "compute_job" in have:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(compute_job)")}
        for col in ("progress", "progress_at"):
            if col not in cols:
                conn.execute(f"ALTER TABLE compute_job ADD COLUMN {col} TEXT")
    conn.execute("CREATE TABLE IF NOT EXISTS worker_seen ("
                 " worker TEXT PRIMARY KEY, seen_at TEXT NOT NULL)")
    # Agreement of two engines on a line: 0 = identical reading, 1 = nothing
    # in common. NULL means no second pass has run on this line yet.
    if "line_text" in have:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(line_text)")}
        if "agreement" not in cols:
            conn.execute("ALTER TABLE line_text ADD COLUMN agreement REAL")
        if "second_engine" not in cols:
            conn.execute("ALTER TABLE line_text ADD COLUMN second_engine TEXT")
    conn.commit()


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA synchronous = NORMAL")
    key = str(Path(path).resolve())
    if key not in _MIGRATED:
        _MIGRATED.add(key)
        migrate(conn)
    return conn


# Columns added to existing tables. CREATE TABLE IF NOT EXISTS silently skips
# a table that exists, so new columns have to be added separately.
MIGRATIONS = [
    ("fact", "text_hash", "TEXT"),
    ("compute_job", "priority", "INTEGER NOT NULL DEFAULT 0"),
    # Model draft rejected by the consistency check (for norm-check cards).
    ("line_norm", "draft", "TEXT"),
    # metrikon 0.2: documents come from any source, not only a zip of PDFs.
    ("document", "source", "TEXT"),
    ("document", "kind", "TEXT NOT NULL DEFAULT 'pdf'"),
    ("document", "added_at", "TEXT"),
]


def init(path: Path | None = None) -> sqlite3.Connection:
    conn = connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    for table, col, decl in MIGRATIONS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    # connect() migrated before the tables existed on a fresh database.
    migrate(conn)
    conn.commit()
    return conn
