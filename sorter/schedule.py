"""The weekly check, as a Windows Task Scheduler task: Sundays from 10:00, with a random delay of up to 4 hours,
and as soon as possible after a missed Sunday (the PC was off). It runs as you, only while you're logged in, so
no password is stored and your browser's Instagram login is there to read.

On a Mac it is a launchd LaunchAgent instead (~/Library/LaunchAgents): Sundays at 10:00, or when the Mac wakes
up if it was asleep then. It also runs as you, only while you're logged in."""
import os
import plistlib
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

TASK_NAME = "Instagram sorter weekly check"


def task_xml(command: str, arguments: str, workdir: str) -> str:
    today = date.today()
    sunday = today + timedelta(days=(6 - today.weekday()) % 7)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Reads your newest Instagram saves (read-only) and sorts them.</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{sunday.isoformat()}T10:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <RandomDelay>PT4H</RandomDelay>
      <ScheduleByWeek><DaysOfWeek><Sunday /></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT6H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def quiet_python(python: str) -> str:
    """pythonw.exe next to python.exe, so no black window pops up on Sunday."""
    w = Path(python).with_name("pythonw.exe")
    return str(w) if w.exists() else python


def _check(r, what: str) -> None:
    if r.returncode != 0:
        raise RuntimeError(f"Windows didn't {what}: {(r.stderr or r.stdout or '').strip()}")


# -- Mac: launchd ---------------------------------------------------------------------------------------------
MAC_LABEL = "com.instagram-sorter.weekly"
MAC_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"  # launchd starts with almost no PATH


def mac_plist_path(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / "Library" / "LaunchAgents" / f"{MAC_LABEL}.plist"


def mac_plist(python: str, workdir: str, log_dir: str) -> bytes:
    return plistlib.dumps({
        "Label": MAC_LABEL,
        "ProgramArguments": [python, "-m", "sorter", "sync", "--scheduled"],
        "WorkingDirectory": workdir,
        "StartCalendarInterval": {"Weekday": 0, "Hour": 10, "Minute": 0},  # 0 = Sunday
        "EnvironmentVariables": {"PATH": MAC_PATH},
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": str(Path(log_dir) / "weekly-check.log"),
        "StandardErrorPath": str(Path(log_dir) / "weekly-check.log"),
    })


def _mac_install(runner, python: str, home: Path | None) -> str:
    from . import config
    plist = mac_plist_path(home)
    plist.parent.mkdir(parents=True, exist_ok=True)
    logs = config.data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(mac_plist(python, str(Path(__file__).resolve().parent.parent), str(logs)))
    domain = f"gui/{os.getuid()}"
    runner(["launchctl", "bootout", domain, str(plist)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    r = runner(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True,
               stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"macOS didn't start the weekly check: {(r.stderr or r.stdout or '').strip()}")
    return "The weekly check is on: Sundays at 10:00, or when the Mac wakes up if it was asleep then."


def _mac_remove(runner, home: Path | None) -> str:
    plist = mac_plist_path(home)
    if plist.exists():
        runner(["launchctl", "bootout", f"gui/{os.getuid()}", str(plist)], capture_output=True, text=True,
               stdin=subprocess.DEVNULL)
        plist.unlink()
    return "The weekly check is off."


def install(*, runner=subprocess.run, platform: str = sys.platform, python: str = sys.executable,
            tmp_dir=None, home: Path | None = None) -> str:
    if platform == "darwin":
        return _mac_install(runner, python, home)
    if platform != "win32":
        raise RuntimeError("The weekly check uses Windows Task Scheduler or macOS launchd, so it only works on Windows and Mac. "
                           "Run `py -m sorter sync` by hand (or from cron) elsewhere.")
    workdir = str(Path(__file__).resolve().parent.parent)
    xml = task_xml(quiet_python(python), "-m sorter sync --scheduled", workdir)
    with tempfile.TemporaryDirectory(dir=tmp_dir) as d:
        f = Path(d) / "task.xml"
        f.write_text(xml, encoding="utf-16")
        r = runner(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(f), "/F"],
                   capture_output=True, text=True, stdin=subprocess.DEVNULL)
    _check(r, "create the weekly task")
    return "The weekly check is on: Sundays from 10:00 (at a random time within 4 hours), or at the next start " \
           "if the PC was off."


def remove(*, runner=subprocess.run, platform: str = sys.platform, home: Path | None = None) -> str:
    if platform == "darwin":
        return _mac_remove(runner, home)
    if platform != "win32":
        raise RuntimeError("The weekly check uses Windows Task Scheduler or macOS launchd, so it only exists on Windows and Mac.")
    r = runner(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True,
               stdin=subprocess.DEVNULL)
    _check(r, "remove the weekly task")
    return "The weekly check is off."


def is_on(*, runner=subprocess.run, platform: str = sys.platform, home: Path | None = None) -> bool | None:
    """True or False on Windows and Mac; None elsewhere (or if Task Scheduler can't be asked)."""
    if platform == "darwin":
        return mac_plist_path(home).exists()
    if platform != "win32":
        return None
    try:
        r = runner(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, text=True,
                   stdin=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0
