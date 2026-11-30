"""
MeetingStore -- read-only query API over the granola-export SQLite database.

Consumer-facing. Only depends on sqlite3 (stdlib). Does not import granola_reader.
"""

import sqlite3
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

DB_PATH = Path.home() / ".local" / "share" / "granola-export" / "meetings.db"

SCHEMA = """\
CREATE TABLE IF NOT EXISTS meetings (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    date          TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    start_time    TEXT,
    end_time      TEXT,
    meeting_type  TEXT,
    valid_meeting INTEGER,
    user_notes    TEXT,
    summary       TEXT,
    has_panel     INTEGER DEFAULT 0,
    exported_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS panels (
    id            TEXT PRIMARY KEY,
    meeting_id    TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    title         TEXT,
    template      TEXT,
    content       TEXT,
    sort_order    INTEGER DEFAULT 0,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS attendees (
    meeting_id    TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    name          TEXT,
    email         TEXT,
    domain        TEXT,
    is_personal   INTEGER DEFAULT 0,
    PRIMARY KEY (meeting_id, email)
);

CREATE TABLE IF NOT EXISTS sync_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_meetings_date ON meetings(date);
CREATE INDEX IF NOT EXISTS idx_attendees_domain ON attendees(domain);
CREATE INDEX IF NOT EXISTS idx_panels_meeting ON panels(meeting_id);
CREATE INDEX IF NOT EXISTS idx_panels_template ON panels(template);
"""


def secure_db_path(db_path: Path) -> None:
    """Restrict the database directory and file before SQLite opens it."""
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(db_path.parent, 0o700)
    if db_path.exists():
        os.chmod(db_path, 0o600)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            os.chmod(sidecar, 0o600)


class MeetingStore:
    """Read-only query interface to the granola-export SQLite database."""

    def __init__(self, db_path: Optional[Path] = None):
        self._db_path = db_path or DB_PATH
        self._ensure_db()

    def _ensure_db(self):
        """Create database and schema if they don't exist."""
        secure_db_path(self._db_path)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
        secure_db_path(self._db_path)

    def _connect(self) -> sqlite3.Connection:
        secure_db_path(self._db_path)
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _rows_to_dicts(self, rows: list[sqlite3.Row]) -> list[dict]:
        return [dict(r) for r in rows]

    def _attach_attendees(self, meetings: list[dict]) -> list[dict]:
        """Attach attendees list to each meeting dict."""
        if not meetings:
            return meetings
        ids = [m["id"] for m in meetings]
        placeholders = ",".join("?" * len(ids))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM attendees WHERE meeting_id IN ({placeholders})",
                ids,
            ).fetchall()
        by_meeting: dict[str, list[dict]] = {}
        for r in rows:
            d = dict(r)
            mid = d.pop("meeting_id")
            by_meeting.setdefault(mid, []).append(d)
        for m in meetings:
            m["attendees"] = by_meeting.get(m["id"], [])
        return meetings

    # -- Single meeting --

    def get(self, meeting_id: str) -> Optional[dict]:
        """Get a single meeting by ID."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
        if not row:
            return None
        meetings = self._attach_attendees([dict(row)])
        return meetings[0]

    # -- Date queries --

    def meetings_on(self, date: str) -> list[dict]:
        """All meetings on a specific date (YYYY-MM-DD)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meetings WHERE date = ? ORDER BY start_time",
                (date,),
            ).fetchall()
        return self._attach_attendees(self._rows_to_dicts(rows))

    def meetings_between(self, start: str, end: str) -> list[dict]:
        """Meetings in a date range (inclusive, YYYY-MM-DD)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meetings WHERE date BETWEEN ? AND ? ORDER BY date, start_time",
                (start, end),
            ).fetchall()
        return self._attach_attendees(self._rows_to_dicts(rows))

    def meetings_since(self, days: int = 7) -> list[dict]:
        """Meetings from the last N days."""
        start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        end = datetime.now().strftime("%Y-%m-%d")
        return self.meetings_between(start, end)

    # -- Attendee / domain queries --

    def by_domain(self, domain: str, days: int = 30) -> list[dict]:
        """Meetings with attendees from a specific email domain."""
        start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT DISTINCT m.* FROM meetings m
                   JOIN attendees a ON a.meeting_id = m.id
                   WHERE a.domain = ? AND m.date >= ?
                   ORDER BY m.date DESC, m.start_time""",
                (domain, start),
            ).fetchall()
        return self._attach_attendees(self._rows_to_dicts(rows))

    def by_attendee(self, email: str) -> list[dict]:
        """Meetings with a specific attendee by email."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT DISTINCT m.* FROM meetings m
                   JOIN attendees a ON a.meeting_id = m.id
                   WHERE a.email = ?
                   ORDER BY m.date DESC, m.start_time""",
                (email,),
            ).fetchall()
        return self._attach_attendees(self._rows_to_dicts(rows))

    def domains_active(self, days: int = 30) -> list[dict]:
        """Company domains with meeting counts in the last N days."""
        start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT a.domain, COUNT(DISTINCT a.meeting_id) as meeting_count
                   FROM attendees a
                   JOIN meetings m ON m.id = a.meeting_id
                   WHERE a.is_personal = 0 AND a.domain != '' AND m.date >= ?
                   GROUP BY a.domain
                   ORDER BY meeting_count DESC""",
                (start,),
            ).fetchall()
        return self._rows_to_dicts(rows)

    # -- Panel queries --

    def panels_for(self, meeting_id: str) -> list[dict]:
        """Individual panels for a meeting."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM panels WHERE meeting_id = ? ORDER BY sort_order",
                (meeting_id,),
            ).fetchall()
        return self._rows_to_dicts(rows)

    def panels_by_template(self, template: str) -> list[dict]:
        """All panels matching a template slug across meetings."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT p.*, m.title as meeting_title, m.date as meeting_date
                   FROM panels p
                   JOIN meetings m ON m.id = p.meeting_id
                   WHERE p.template = ?
                   ORDER BY m.date DESC""",
                (template,),
            ).fetchall()
        return self._rows_to_dicts(rows)

    # -- Attendees --

    def attendees_for(self, meeting_id: str) -> list[dict]:
        """Attendees for a meeting."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM attendees WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchall()
        return self._rows_to_dicts(rows)

    # -- Meta --

    def last_sync(self) -> Optional[str]:
        """Last sync timestamp."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM sync_meta WHERE key = 'last_run'"
            ).fetchone()
        return row["value"] if row else None

    def meeting_count(self) -> int:
        """Total meetings in the database."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) as cnt FROM meetings").fetchone()
        return row["cnt"]
