"""Where the library lives and which port the app uses."""
import os
import sys
from pathlib import Path

COLLECTION_TYPES = ("workouts", "places", "shopping", "resources", "tattoo_artists", "furniture", "films_tv", "books", "games", "podcasts", "diy", "recipes", "palettes", "none")


def data_dir() -> Path:
    env = os.environ.get("SORTER_DATA_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "instagram-sorter"
    old = Path.home() / ".instagram-sorter"
    if sys.platform == "darwin" and not old.exists():
        return Path.home() / "Library" / "Application Support" / "instagram-sorter"
    return old


BROWSERS = {"firefox": "Firefox", "chrome": "Chrome", "safari": "Safari", "edge": "Edge", "brave": "Brave"}


def browser() -> str:
    """The browser whose Instagram login the sorter reads: SORTER_BROWSER, else "browser" in settings.json
    (the Mac setup writes it), else Firefox."""
    name = os.environ.get("SORTER_BROWSER")
    if not name:
        try:
            import json
            name = json.loads((data_dir() / "settings.json").read_text(encoding="utf-8")).get("browser")
        except (OSError, ValueError, AttributeError):
            name = None
    name = str(name or "firefox").strip().lower()
    return name if name in BROWSERS else "firefox"


def browser_label() -> str:
    """The browser's name for messages ("Firefox", "Safari")."""
    return BROWSERS[browser()]


def db_path() -> Path:
    return data_dir() / "library.db"


def site_dir() -> Path:
    return data_dir() / "site"


def port() -> int:
    return int(os.environ.get("SORTER_PORT", "8765"))


KEYCHAIN_SERVICE = "instagram-sorter"


def load_mac_keys(run=None, platform: str = sys.platform) -> list[str]:
    """On a Mac, the setup keeps the Claude API key in the login Keychain (never in a file). Put it in
    ANTHROPIC_API_KEY for this run when that isn't already set. Returns the names it set."""
    if platform != "darwin" or os.environ.get("ANTHROPIC_API_KEY"):
        return []
    import subprocess
    run = run or subprocess.run
    try:
        r = run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "ANTHROPIC_API_KEY", "-w"],
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    key = (r.stdout or "").strip() if r.returncode == 0 else ""
    if not key:
        return []
    os.environ["ANTHROPIC_API_KEY"] = key
    return ["ANTHROPIC_API_KEY"]
