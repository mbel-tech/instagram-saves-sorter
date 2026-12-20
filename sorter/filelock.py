"""A lock file shared between the open sorter and the weekly check (separate programs)."""
import os
import time
from pathlib import Path


def take_lock(path: Path, stale_s: float) -> Path | None:
    """Create path; None if another program holds it. A lock not touched for stale_s was left by a crash."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if time.time() - path.stat().st_mtime > stale_s:
            path.unlink()
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return path


def touch(path: Path) -> None:
    try:
        os.utime(path)
    except OSError:
        pass
