"""Copies of the library, so a broken disk or a bad update never loses your sorting.

A copy is made with SQLite's own backup call (safe while the sorter is running) into data/backups/, before every
import, every weekly check, every database upgrade, every bulk undo, and once a day while posts are being read.
The newest 7 are kept, plus the newest one of every month. If settings.json names a "backup_dir" (a OneDrive
folder, say), each copy is also put there. Thumbnails are not copied: they come back when a post is read again.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import settings as ST
from .filelock import take_lock

KEEP_NEWEST = 7
DAILY_S = 24 * 3600
NAME = re.compile(r"^library-(\d{8})-(\d{6})(?:-[a-z0-9-]+)?\.db$")


def backups_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "backups"


def _stamp(now: float | None = None) -> str:
    return datetime.fromtimestamp(now if now is not None else time.time()).strftime("%Y%m%d-%H%M%S")


def _slug(reason: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (reason or "").lower()).strip("-")[:30]


def list_backups(data_dir: Path) -> list[Path]:
    """Newest first."""
    d = backups_dir(data_dir)
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir() if NAME.match(p.name)), key=lambda p: p.name[8:23], reverse=True)


def last_backup_at(data_dir: Path) -> float | None:
    found = list_backups(data_dir)
    if not found:
        return None
    m = NAME.match(found[0].name)
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()


def _copy(src: sqlite3.Connection, dest: Path) -> None:
    tmp = dest.with_suffix(".part")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    try:
        src.backup(out)
    finally:
        out.close()
    os.replace(tmp, dest)


def make_backup(db_path: Path, reason: str = "", *, conn: sqlite3.Connection | None = None,
                now: float | None = None) -> Path | None:
    """Copy the library now. None when there is no library yet. Never raises for a full disk or a missing second
    folder: a failed backup must not stop an import; the home page shows when the last one was made."""
    db_path = Path(db_path)
    if conn is None and not db_path.exists():
        return None
    data_dir = db_path.parent
    d = backups_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    name = f"library-{_stamp(now)}" + (f"-{_slug(reason)}" if _slug(reason) else "") + ".db"
    dest = d / name
    n = 1
    while dest.exists():  # two in one second
        n += 1
        dest = d / name.replace(".db", f"-{n}.db")
    try:
        if conn is not None:
            _copy(conn, dest)
        else:
            src = sqlite3.connect(db_path, timeout=30)
            try:
                _copy(src, dest)
            finally:
                src.close()
    except (sqlite3.Error, OSError):
        dest.unlink(missing_ok=True)
        dest.with_suffix(".part").unlink(missing_ok=True)
        return None
    prune(data_dir)
    extra = str(ST.load(data_dir).get("backup_dir") or "").strip()
    if extra:
        try:
            target = Path(os.path.expandvars(os.path.expanduser(extra)))
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, target / dest.name)
            prune_folder(target)
        except OSError:
            pass
    return dest


def backup_conn(conn: sqlite3.Connection, reason: str) -> Path | None:
    """Back up the library this connection has open (in-memory test libraries are skipped)."""
    row = next((r for r in conn.execute("PRAGMA database_list") if r[1] == "main"), None)
    if not row or not row[2]:
        return None
    return make_backup(Path(row[2]), reason, conn=conn)


def _keep(paths: list[Path]) -> set[Path]:
    keep = set(paths[:KEEP_NEWEST])
    months: set[str] = set()
    for p in paths:  # newest first: the first seen of each month is that month's newest
        m = NAME.match(p.name)
        month = m.group(1)[:6]
        if month not in months:
            months.add(month)
            keep.add(p)
    return keep


def prune(data_dir: Path) -> None:
    prune_folder(backups_dir(data_dir))


def prune_folder(folder: Path) -> None:
    paths = sorted((p for p in Path(folder).iterdir() if NAME.match(p.name)), key=lambda p: p.name[8:23],
                   reverse=True)
    for p in set(paths) - _keep(paths):
        try:
            p.unlink()
        except OSError:
            pass


def backup_if_due(db_path: Path, reason: str = "daily", *, conn=None, now: float | None = None,
                  every_s: float = DAILY_S) -> Path | None:
    """A copy if the last one is older than a day (used while a long reading run goes on)."""
    last = last_backup_at(Path(db_path).parent)
    t = now if now is not None else time.time()
    if last is not None and t - last < every_s:
        return None
    return make_backup(db_path, reason, conn=conn, now=now)


def restore(db_path: Path, source: Path) -> Path:
    """Put a backup back in place of the library. The sorter must be closed. The library as it is now is
    backed up first, so a restore can itself be undone. Returns that safety copy."""
    db_path, source = Path(db_path), Path(source)
    if not source.is_file():
        raise ValueError(f"There is no backup at {source}.")
    try:
        check = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        try:
            ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            check.execute("SELECT COUNT(*) FROM posts").fetchone()
        finally:
            check.close()
    except sqlite3.Error as e:
        raise ValueError(f"{source.name} is not a library backup the sorter can read ({e}).") from e
    if not ok:
        raise ValueError(f"{source.name} is damaged; pick another backup.")
    data_dir = db_path.parent
    held = take_lock(data_dir / "reader.lock", 20 * 60)
    if held is None:
        raise RuntimeError("Posts are being read right now. Close the sorter (Ctrl+C in its window), then try again.")
    try:
        if _app_running():
            raise RuntimeError("The sorter is open. Close it (Ctrl+C in its window), then try again.")
        safety = make_backup(db_path, "before-restore")
        for suffix in ("-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        tmp = db_path.with_suffix(".restoring")
        shutil.copy2(source, tmp)
        os.replace(tmp, db_path)
        return safety
    finally:
        held.unlink(missing_ok=True)


def _app_running() -> bool:
    import socket
    from . import config
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", config.port())) == 0
