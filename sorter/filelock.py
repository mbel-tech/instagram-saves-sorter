"""A lock file shared between the open sorter and the weekly check (separate programs)."""
import os
import time
from pathlib import Path


def pid_alive(pid: int) -> bool:
    """True when a program with this process number is running. Never stops or signals it."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it runs, as another user; otherwise it is gone
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX only: signal 0 just checks
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _owner(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


def take_lock(path: Path, stale_s: float) -> Path | None:
    """Create path; None if another program holds it. A lock not touched for stale_s was left by a crash, and so is
    one whose program has stopped (closed window, Stop-Process): that one is taken over at once, not after stale_s."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        owner = _owner(path)
        if time.time() - path.stat().st_mtime > stale_s or (owner and owner != os.getpid() and not pid_alive(owner)):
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
