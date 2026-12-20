"""The Update button: get the newest version with git, install what changed, restart. Never half-applies.

Steps: refuse if the clone has local changes; `git pull --ff-only`; if pyproject.toml changed, reinstall; check the
new code at least imports; on any failure go back to the old commit (`git reset --keep`) and say so. The restart
is done by the caller: it lets the post being read finish, starts a fresh sorter that waits for the port, and exits.
"""
from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


@dataclass
class UpdateResult:
    ok: bool
    changed: bool
    message: str


def _git(args: list[str], runner, root: Path):
    return runner(["git", *args], cwd=str(root), capture_output=True, text=True, stdin=subprocess.DEVNULL,
                  timeout=300)


def _tail(r) -> str:
    out = ((r.stderr or "") + "\n" + (r.stdout or "")).strip().splitlines()
    return " ".join(out[-3:])


def extras() -> str:
    """The optional parts installed now, so a reinstall keeps them."""
    have = ["ai"] if importlib.util.find_spec("anthropic") else []
    if importlib.util.find_spec("fastembed"):
        have.append("vision")
    if importlib.util.find_spec("ultralytics"):
        have.append("products")
    if importlib.util.find_spec("google_auth_oauthlib"):
        have.append("gdocs")
    return f".[{','.join(have)}]" if have else "."


def update(*, runner=subprocess.run, root: Path = REPO, python: str = sys.executable) -> UpdateResult:
    if not (root / ".git").exists():
        return UpdateResult(False, False, f"{root} is not a git clone, so it can't update itself. "
                                          "Update it the way you installed it.")
    try:
        st = _git(["status", "--porcelain", "--untracked-files=no"], runner, root)
    except (OSError, subprocess.SubprocessError) as e:
        return UpdateResult(False, False, f"Git could not be run ({e}). Is Git installed?")
    if st.returncode != 0:
        return UpdateResult(False, False, "Git could not read the sorter's folder: " + _tail(st))
    if st.stdout.strip():
        files = ", ".join(line[3:] for line in st.stdout.strip().splitlines()[:5])
        return UpdateResult(False, False, f"Nothing was changed: files in the sorter's folder were edited by hand "
                                          f"({files}). Undo those edits first (git checkout -- .), then update.")
    old = _git(["rev-parse", "HEAD"], runner, root).stdout.strip()
    py_before = (root / "pyproject.toml").read_bytes() if (root / "pyproject.toml").exists() else b""
    pull = _git(["pull", "--ff-only"], runner, root)
    if pull.returncode != 0:
        _git(["reset", "--keep", old], runner, root)
        return UpdateResult(False, False, "The update could not be downloaded, so nothing changed: " + _tail(pull))
    new = _git(["rev-parse", "HEAD"], runner, root).stdout.strip()
    if new == old:
        return UpdateResult(True, False, "Already up to date.")

    def undo(why: str) -> UpdateResult:
        back = _git(["reset", "--keep", old], runner, root)
        if back.returncode != 0:
            return UpdateResult(False, True, why + " Going back to the old version failed too: " + _tail(back)
                                + f" Run `git reset --keep {old[:10]}` in {root}.")
        if py_before != ((root / "pyproject.toml").read_bytes() if (root / "pyproject.toml").exists() else b""):
            runner([python, "-m", "pip", "install", "-q", "-e", extras()], cwd=str(root), capture_output=True,
                   text=True, stdin=subprocess.DEVNULL, timeout=1800)
        return UpdateResult(False, False, why + " Nothing changed: the sorter is back on the version you had.")

    py_after = (root / "pyproject.toml").read_bytes() if (root / "pyproject.toml").exists() else b""
    if py_after != py_before:
        r = runner([python, "-m", "pip", "install", "-q", "-e", extras()], cwd=str(root), capture_output=True,
                   text=True, stdin=subprocess.DEVNULL, timeout=1800)
        if r.returncode != 0:
            return undo("Installing what the new version needs failed: " + _tail(r))
    check = runner([python, "-c", "import sorter.web, sorter.__main__"], cwd=str(root), capture_output=True, text=True,
                   stdin=subprocess.DEVNULL, timeout=300)
    if check.returncode != 0:
        return undo("The new version would not start: " + _tail(check))
    log = _git(["log", "--format=%s", f"{old}..{new}"], runner, root).stdout.strip().splitlines()
    return UpdateResult(True, True, f"Updated ({len(log)} change{'s' if len(log) != 1 else ''}). Restarting ...")


def start_fresh_copy(port: int, *, root: Path = REPO, python: str = sys.executable, popen=subprocess.Popen) -> None:
    """Start a new sorter that waits until this one has let go of the port. On Windows it gets its own window."""
    args = [python, "-m", "sorter", "--wait-for-port"]
    kw: dict = {"cwd": str(root)}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
    else:
        kw["start_new_session"] = True
    popen(args, **kw)


def wait_for_port(port: int, timeout_s: float = 120) -> bool:
    """True once 127.0.0.1:port is free (the old sorter has exited)."""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) if os.name != "nt" else None
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                pass
        time.sleep(0.5)
    return False
