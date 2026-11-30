"""
Granola export engine -- syncs Granola local cache into a SQLite database.

Cron-facing. Depends on granola_reader for reading the cache.

Usage:
    granola-export sync [--days N] [--force] [--dry-run]
    granola-export status
"""

import argparse
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from granola_reader import GranolaReader

from .store import DB_PATH, SCHEMA, secure_db_path

PERSONAL_DOMAINS = frozenset({
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com",
    "me.com", "aol.com", "protonmail.com", "live.com", "msn.com",
    "googlemail.com", "ymail.com",
    "resource.calendar.google.com",
})


def _connect(db_path: Path) -> sqlite3.Connection:
    secure_db_path(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    secure_db_path(db_path)
    return conn


def _extract_domain(email: str) -> tuple[str, bool]:
    """Return (domain, is_personal) from an email address."""
    if "@" not in email:
        return ("", False)
    domain = email.split("@")[1].lower()
    return (domain, domain in PERSONAL_DOMAINS)


def sync(
    db_path: Path = DB_PATH,
    days: int = 30,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """
    Sync meetings from Granola cache into SQLite.

    Returns stats dict with keys: checked, inserted, updated, skipped, errors.
    """
    gr = GranolaReader()
    state = gr._load()
    docs = state["documents"]
    doc_panels = state.get("documentPanels", {})

    conn = _connect(db_path)
    now = datetime.now(timezone.utc).isoformat()

    meetings = gr.get_meetings(days=days)
    # Only sync meetings that have panels (AI summaries)
    meetings = [m for m in meetings if m["has_panel"]]

    stats = {"checked": len(meetings), "inserted": 0, "updated": 0, "skipped": 0, "errors": 0}

    for m in meetings:
        doc_id = m["id"]
        doc = docs.get(doc_id, {})
        doc_updated = doc.get("updated_at", "")

        # Change detection: skip if updated_at hasn't changed
        if not force:
            existing = conn.execute(
                "SELECT updated_at FROM meetings WHERE id = ?", (doc_id,)
            ).fetchone()
            if existing and existing["updated_at"] == doc_updated:
                stats["skipped"] += 1
                continue

        is_update = conn.execute(
            "SELECT 1 FROM meetings WHERE id = ?", (doc_id,)
        ).fetchone() is not None

        try:
            notes = gr.get_notes(doc_id)

            # Build concatenated summary from panels
            summary_parts = [p["content"] for p in notes["panels"] if p["content"]]
            summary = "\n\n".join(summary_parts)

            # Calendar event times
            gce = doc.get("google_calendar_event") or {}
            start_time = ""
            end_time = ""
            if gce.get("start"):
                start_time = gce["start"].get("dateTime", gce["start"].get("date", ""))
            if gce.get("end"):
                end_time = gce["end"].get("dateTime", gce["end"].get("date", ""))

            if dry_run:
                action = "update" if is_update else "insert"
                print(f"  [{action}] {m['date']} {m['title'][:60]}")
                stats["updated" if is_update else "inserted"] += 1
                continue

            # Upsert meeting
            conn.execute(
                """INSERT INTO meetings (id, title, date, created_at, updated_at,
                   start_time, end_time, meeting_type, valid_meeting,
                   user_notes, summary, has_panel, exported_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                   title=excluded.title, updated_at=excluded.updated_at,
                   start_time=excluded.start_time, end_time=excluded.end_time,
                   meeting_type=excluded.meeting_type, valid_meeting=excluded.valid_meeting,
                   user_notes=excluded.user_notes, summary=excluded.summary,
                   has_panel=excluded.has_panel, exported_at=excluded.exported_at""",
                (
                    doc_id, m["title"], m["date"], m["created_at"], doc_updated,
                    start_time, end_time, m.get("type", ""), int(bool(m.get("valid_meeting"))),
                    notes["user_notes"], summary, 1, now,
                ),
            )

            # Replace panels
            conn.execute("DELETE FROM panels WHERE meeting_id = ?", (doc_id,))
            raw_panels = doc_panels.get(doc_id, {})
            for i, panel in enumerate(notes["panels"]):
                panel_id = panel.get("id", f"{doc_id}_panel_{i}")
                # Get updated_at from raw panel data
                raw = raw_panels.get(panel_id, {}) if isinstance(raw_panels, dict) else {}
                panel_updated = raw.get("updated_at", "") if isinstance(raw, dict) else ""
                conn.execute(
                    """INSERT INTO panels (id, meeting_id, title, template, content, sort_order, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        panel_id, doc_id, panel.get("title", ""),
                        panel.get("template", ""), panel.get("content", ""),
                        i, panel_updated,
                    ),
                )

            # Replace attendees
            conn.execute("DELETE FROM attendees WHERE meeting_id = ?", (doc_id,))
            for att in m.get("attendees", []):
                email = att.get("email", "")
                if not email:
                    continue
                domain, is_personal = _extract_domain(email)
                conn.execute(
                    """INSERT OR IGNORE INTO attendees (meeting_id, name, email, domain, is_personal)
                       VALUES (?, ?, ?, ?, ?)""",
                    (doc_id, att.get("name", ""), email, domain, int(is_personal)),
                )

            conn.commit()
            stats["updated" if is_update else "inserted"] += 1

        except Exception as e:
            stats["errors"] += 1
            print(f"  ERROR {doc_id[:8]}: {e}", file=sys.stderr)

    # Update sync metadata
    if not dry_run:
        conn.execute(
            "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('last_run', ?)",
            (now,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO sync_meta (key, value) VALUES ('last_days', ?)",
            (str(days),),
        )
        conn.commit()

    conn.close()
    return stats


def status(db_path: Path = DB_PATH):
    """Print database status."""
    if not db_path.exists():
        print("Database not found. Run 'granola-export sync' first.")
        return

    secure_db_path(db_path)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    count = conn.execute("SELECT COUNT(*) as cnt FROM meetings").fetchone()["cnt"]
    panel_count = conn.execute("SELECT COUNT(*) as cnt FROM panels").fetchone()["cnt"]
    attendee_count = conn.execute("SELECT COUNT(*) as cnt FROM attendees").fetchone()["cnt"]

    last_run = conn.execute(
        "SELECT value FROM sync_meta WHERE key = 'last_run'"
    ).fetchone()
    last_days = conn.execute(
        "SELECT value FROM sync_meta WHERE key = 'last_days'"
    ).fetchone()

    date_range = conn.execute(
        "SELECT MIN(date) as earliest, MAX(date) as latest FROM meetings"
    ).fetchone()

    conn.close()

    print(f"Database: {db_path}")
    print(f"Size: {db_path.stat().st_size / 1024:.1f} KB")
    print(f"Meetings: {count}")
    print(f"Panels: {panel_count}")
    print(f"Attendees: {attendee_count}")
    if date_range["earliest"]:
        print(f"Date range: {date_range['earliest']} to {date_range['latest']}")
    if last_run:
        print(f"Last sync: {last_run['value']}")
    if last_days:
        print(f"Last sync window: {last_days['value']} days")


def main():
    parser = argparse.ArgumentParser(
        description="Sync Granola meeting data to SQLite"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Sync meetings from Granola cache")
    p_sync.add_argument("--days", type=int, default=30, help="Lookback days (default: 30)")
    p_sync.add_argument("--force", action="store_true", help="Re-export all, ignoring change detection")
    p_sync.add_argument("--dry-run", action="store_true", help="Show what would be synced without writing")

    sub.add_parser("status", help="Show database status")

    args = parser.parse_args()

    if args.command == "sync":
        mode = "DRY RUN" if args.dry_run else "sync"
        print(f"Starting {mode} (last {args.days} days)...")
        stats = sync(days=args.days, force=args.force, dry_run=args.dry_run)
        print(
            f"Done: {stats['checked']} checked, "
            f"{stats['inserted']} inserted, {stats['updated']} updated, "
            f"{stats['skipped']} skipped, {stats['errors']} errors"
        )
    elif args.command == "status":
        status()


if __name__ == "__main__":
    main()
