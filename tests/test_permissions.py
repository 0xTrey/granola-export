import os
import stat

from granola_export.store import MeetingStore, secure_db_path


def test_store_restricts_database_and_directory(tmp_path):
    parent = tmp_path / "store"
    parent.mkdir(mode=0o755)
    db = parent / "meetings.db"
    MeetingStore(db)

    assert stat.S_IMODE(parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_existing_database_and_sidecars_are_tightened(tmp_path):
    parent = tmp_path / "store"
    parent.mkdir(mode=0o755)
    db = parent / "meetings.db"
    files = [db, parent / "meetings.db-wal", parent / "meetings.db-shm"]
    for path in files:
        path.write_bytes(b"old")
        os.chmod(path, 0o644)

    secure_db_path(db)

    assert stat.S_IMODE(parent.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in files)
