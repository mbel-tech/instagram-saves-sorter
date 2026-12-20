"""`py -m sorter shortcut`: a desktop icon that starts the sorter and opens it, and (if you say yes) the same
shortcut in the Startup folder, so the sorter starts when you log in to Windows."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .updater import REPO

NAME = "Instagram sorter.lnk"


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def script(link: Path, python: str, workdir: Path, minimized: bool = False) -> str:
    """PowerShell that writes one .lnk (WScript.Shell is on every Windows; nothing to install)."""
    return "; ".join([
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + _ps_quote(link) + ")",
        "$s.TargetPath = " + _ps_quote(python),
        "$s.Arguments = '-m sorter --open'",
        "$s.WorkingDirectory = " + _ps_quote(workdir),
        "$s.Description = 'Sort your Instagram saved posts'",
        f"$s.WindowStyle = {7 if minimized else 1}",
        "$s.Save()",
    ])


def folders() -> tuple[Path, Path]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    desktop = home / "Desktop"
    onedrive = os.environ.get("OneDrive")
    if not desktop.exists() and onedrive and (Path(onedrive) / "Desktop").exists():
        desktop = Path(onedrive) / "Desktop"
    startup = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / \
        "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return desktop, startup


MAC_NAME = "Instagram sorter.command"
MAC_LOGIN_LABEL = "com.instagram-sorter.app"


def mac_command(python: str, workdir: Path) -> str:
    """A double-clickable Terminal file: starts the sorter and opens it in the browser."""
    q = lambda v: "'" + str(v).replace("'", "'\\''") + "'"
    return "#!/bin/bash\n" \
           "# Starts the Instagram sorter and opens it. Close this window (or press Ctrl+C) to stop it.\n" \
           f"cd {q(workdir)} && exec {q(python)} -m sorter --open\n"


def mac_login_plist(python: str, workdir: Path) -> bytes:
    import plistlib
    return plistlib.dumps({"Label": MAC_LOGIN_LABEL, "ProgramArguments": [python, "-m", "sorter"],
                           "WorkingDirectory": str(workdir), "RunAtLoad": True,
                           "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}})


def _make_mac(startup: bool, python: str, home: Path | None) -> list[str]:
    home = Path(home or Path.home())
    link = home / "Desktop" / MAC_NAME
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text(mac_command(python, REPO), encoding="utf-8")
    link.chmod(0o755)
    made = [str(link)]
    agent = home / "Library" / "LaunchAgents" / f"{MAC_LOGIN_LABEL}.plist"
    if startup:
        agent.parent.mkdir(parents=True, exist_ok=True)
        agent.write_bytes(mac_login_plist(python, REPO))  # launchd picks it up at the next login
        made.append(str(agent))
    else:
        agent.unlink(missing_ok=True)  # answering no also turns an earlier yes off
    return made


def make(startup: bool, *, runner=subprocess.run, platform: str = sys.platform, python: str = sys.executable,
         where: tuple[Path, Path] | None = None, home: Path | None = None) -> list[str]:
    if platform == "darwin":
        return _make_mac(startup, python, home)
    if platform != "win32":
        raise RuntimeError("Shortcuts are made for Windows and Mac. Elsewhere, start the sorter with `python -m sorter`.")
    desktop, start_dir = where or folders()
    made = []
    jobs = [(desktop / NAME, False)]
    if startup:
        jobs.append((start_dir / NAME, True))
    for link, minimized in jobs:
        link.parent.mkdir(parents=True, exist_ok=True)
        r = runner(["powershell", "-NoProfile", "-NonInteractive", "-Command", script(link, python, REPO, minimized)],
                   capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError(f"Windows didn't make the shortcut {link}: {(r.stderr or r.stdout or '').strip()}")
        made.append(str(link))
    if not startup:
        (start_dir / NAME).unlink(missing_ok=True)  # answering no also turns an earlier yes off
    return made
