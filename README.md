# granola-export

SQLite-backed meeting store populated from Granola's local Electron cache. Gives all pipelines a single, queryable, token-efficient data layer instead of each consumer parsing the raw cache independently.

## Setup

```bash
pip install -e ~/Projects/granola-export
```

Requires `granola-reader` (installed separately).

## Usage

### CLI

```bash
# Sync last 30 days of meetings with panels into SQLite
granola-export sync

# Sync with options
granola-export sync --days 60 --force    # Re-export all, ignore change detection
granola-export sync --dry-run            # Preview without writing

# Check database status
granola-export status
```

### Python API

```python
from granola_export import MeetingStore

store = MeetingStore()

# Date queries
store.meetings_on("2026-02-11")
store.meetings_between("2026-01-01", "2026-01-31")
store.meetings_since(days=7)

# Attendee / domain queries
store.by_domain("folloze.com", days=30)
store.by_attendee("jane@company.com")
store.domains_active(days=30)

# Panel queries
store.panels_for(meeting_id)
store.panels_by_template("meeting-summary-consolidated")

# Metadata
store.meeting_count()
store.last_sync()
```

All methods return `dict` or `list[dict]`. Meeting dicts include an `attendees` list.

## Database

Location: `~/.local/share/granola-export/meetings.db`

Tables: `meetings`, `panels`, `attendees`, `sync_meta`.

Change detection compares `updated_at` timestamps from the Granola cache against stored values, so re-syncs skip unchanged meetings.

## Cron

Hourly launchd agent runs 8am-8pm:

```bash
# Install
launchctl load ~/Library/LaunchAgents/com.treyharnden.granola-export.plist

# Unload
launchctl unload ~/Library/LaunchAgents/com.treyharnden.granola-export.plist
```

Logs: `~/Library/Logs/granola-export/`

## Design decisions

- No transcript storage. Transcripts stay in `granola_reader` for rare ad-hoc queries.
- `summary` column stores concatenated panel text for fast single-column reads. The `panels` table exists for structured access (e.g., filtering by template slug).
- `attendees.domain` is pre-extracted at write time so domain-based queries avoid runtime email parsing.
- `store.py` depends only on `sqlite3` (stdlib). Consumers never need to import `granola_reader`.
