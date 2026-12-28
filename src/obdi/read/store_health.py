"""Whether the store can be used at all, asked cheaply enough for a probe that runs every minute.

`/healthz` used to prove only that the serve loop answers. On 2026-12-27 the data volume filled,
every page that opens the store failed with "disk I/O error", and the container read healthy for
the day and a half until somebody looked.

It never opens the store the way a page does: that path creates and migrates, and a probe must
change nothing.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

#: Below this a write to the store cannot be relied on. It is a floor for "stopped", not a
#: warning: `alerts.disk_finding` speaks long before it.
MIN_FREE_BYTES = 16 * 2**20


def store_fault(db_path: Path) -> str:
    """What stops the store being used, in words safe to show anybody, or "" for nothing.

    The room left is asked as well as the read, because a full volume can still be read while
    another process holds the store open.
    """
    path = Path(db_path)
    if not path.exists():
        return "there is no store to read"
    try:
        if shutil.disk_usage(path.parent).free < MIN_FREE_BYTES:
            return "the data volume has no room left to write"
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error) as fault:
        # Busy is not broken: a rebuild holding the store must not read as a dead instance.
        if getattr(fault, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return ""
        return f"the store cannot be read ({type(fault).__name__})"
    return ""
