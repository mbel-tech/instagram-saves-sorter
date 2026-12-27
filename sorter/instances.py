"""Find out what holds the sorter's port, and stop an older sorter so the new code can start.

After `git pull`, a sorter that is still open (often the window the Update button opened) keeps the port and keeps
running the code it started with. `py -m sorter` asks it who it is:
- the same code: nothing to do, it is already the sorter you want;
- other code: it is asked to close (it finishes the post being read and any upload first), then the new one starts;
- a sorter from before this check existed (it cannot be asked): it is recognised by its reading-status answer, the
  program holding the port must be Python, and only then is it stopped by its process number;
- anything else on the port is never touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

APP = "instagram-sorter"
QUIT_HEADER = "X-Sorter-Quit"  # a custom header: a web page in a browser cannot send it to the sorter
CLOSE_WAIT_S = 10 * 60  # how long an asked sorter may take to finish its post or upload
KILL_WAIT_S = 30
HERE = Path(__file__).resolve().parent
_SUFFIXES = {".py", ".html", ".js", ".css", ".txt", ".json"}


def code_id(root: Path = HERE) -> str:
    """A short fingerprint of the sorter's code files as they are on disk now."""
    h = hashlib.sha256()
    for f in sorted(root.rglob("*")):
        if f.suffix in _SUFFIXES and f.is_file() and "__pycache__" not in f.parts:
            h.update(f.relative_to(root).as_posix().encode())
            try:
                h.update(f.read_bytes())
            except OSError:
                pass
    return h.hexdigest()[:16]


def commit(root: Path = HERE.parent) -> str:
    """The git commit the clone is on (read from .git, no git program needed); "" when unknown."""
    try:
        head = (root / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head[:7]
        ref = head[5:]
        loose = root / ".git" / ref
        if loose.is_file():
            return loose.read_text(encoding="utf-8").strip()[:7]
        packed = root / ".git" / "packed-refs"
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line[:7]
    except OSError:
        pass
    return ""


@dataclass
class Found:
    kind: str  # "free", "same", "older" (can be asked to close), "legacy" (older, cannot be asked), "other"
    info: dict = field(default_factory=dict)

    @property
    def is_older_sorter(self) -> bool:
        return self.kind in ("older", "legacy")


# -- talking to whatever holds the port ----------------------------------------------------------------------
_OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # this computer only: never through a proxy


def _get_json(url: str, timeout: float = 3) -> dict | None:
    try:
        with _OPEN.open(urllib.request.Request(url, headers={"Accept": "application/json"}),
                                    timeout=timeout) as r:
            data = json.loads(r.read(200_000).decode("utf-8", "replace"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _post_json(url: str, timeout: float = 5) -> dict | None:
    req = urllib.request.Request(url, data=b"", method="POST", headers={QUIT_HEADER: "1", "Accept": "application/json"})
    try:
        with _OPEN.open(req, timeout=timeout) as r:
            data = json.loads(r.read(200_000).decode("utf-8", "replace"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def port_in_use(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _looks_like_old_sorter(st: dict | None) -> bool:
    """The reading-status answer every sorter since the first version gives at /understand/status."""
    return bool(st) and "running" in st and "left" in st and "failed_total" in st


def check(port: int, *, get=_get_json, in_use=port_in_use, mine: str | None = None) -> Found:
    if not in_use(port):
        return Found("free")
    base = f"http://127.0.0.1:{port}"
    me = get(base + "/api/whoami")
    if me and me.get("app") == APP:
        same = me.get("code") == (mine if mine is not None else code_id())
        return Found("same" if same else "older", me)
    if _looks_like_old_sorter(get(base + "/understand/status")):
        return Found("legacy", {})
    return Found("other", {})


# -- which program holds the port, and is it Python --------------------------------------------------------------
def _run(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20)
        return r.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def listening_pid(port: int, *, run=_run, platform: str = sys.platform) -> int:
    """The process number listening on 127.0.0.1:port, or 0 when it can't be told."""
    if platform == "win32":
        for line in run(["netstat", "-ano", "-p", "TCP"]).splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" \
                    and re.search(rf"(^|[:\]]){port}$", parts[1]) and parts[1].rsplit(":", 1)[0] in ("127.0.0.1", "0.0.0.0", "[::]", "[::1]"):
                return int(parts[4]) if parts[4].isdigit() else 0
        return 0
    out = run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]).split()
    return int(out[0]) if out and out[0].isdigit() else 0


def program_of(pid: int, *, run=_run, platform: str = sys.platform) -> str:
    """The program file (Windows) or command line (Mac, Linux) of a process; "" when unknown."""
    if pid <= 0:
        return ""
    if platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    return buf.value
            finally:
                k32.CloseHandle(h)
        except (OSError, AttributeError):
            pass
        return ""
    return run(["ps", "-o", "command=", "-p", str(pid)]).strip()


def is_python(program: str) -> bool:
    words = program.replace("\\", "/").split()
    return bool(words) and "python" in words[0].rsplit("/", 1)[-1].lower()


def _stop_pid(pid: int, *, run=_run, platform: str = sys.platform, kill=os.kill) -> None:
    if platform == "win32":
        run(["taskkill", "/PID", str(pid), "/T", "/F"])  # a console program has no "please close" message
    else:
        try:
            kill(pid, signal.SIGTERM)  # the server's own clean shutdown
        except OSError:
            pass


def _wait_free(port: int, timeout_s: float, *, in_use=port_in_use, sleep=time.sleep, clock=time.monotonic) -> bool:
    end = clock() + timeout_s
    while clock() < end:
        if not in_use(port):
            return True
        sleep(0.5)
    return not in_use(port)


def replace(port: int, found: Found, *, say=print, post=_post_json, in_use=port_in_use, run=_run,
            platform: str = sys.platform, kill=os.kill, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Close the older sorter on the port. True once the port is free. Never stops a program that isn't the sorter."""
    if not found.is_older_sorter:
        return False
    waits = dict(in_use=in_use, sleep=sleep, clock=clock)
    if found.kind == "older":
        made = found.info.get("commit") or "unknown"
        say(f"An older sorter (version {made}) is still open. Asking it to close ...")
        answer = post(f"http://127.0.0.1:{port}/api/quit")
        if answer and answer.get("busy"):
            say("It finishes the post it is reading (or its upload) first. That can take a few minutes.")
        if _wait_free(port, CLOSE_WAIT_S if answer is not None else KILL_WAIT_S, **waits):
            return True
        say("It did not close by itself.")
    else:
        say("An older sorter (from before this check existed) is still open, so it cannot be asked to close.")
    pid = found.info.get("pid") or listening_pid(port, run=run, platform=platform)
    program = program_of(pid, run=run, platform=platform)
    if not pid or not is_python(program):
        say(f"Could not tell which program holds port {port} ({program or 'unknown'}), so nothing was stopped.")
        return False
    say(f"Stopping it (process {pid}). A post it was reading is read again later.")
    _stop_pid(pid, run=run, platform=platform, kill=kill)
    return _wait_free(port, KILL_WAIT_S, **waits)
