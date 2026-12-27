"""Look like the browser whose Instagram login the sorter borrows.

The sorter reads Instagram with your Firefox login. Before, it sent that login with three different browser
names (an old "Firefox 133", yt-dlp's own Chrome-like name, and a bare "Mozilla/5.0"). One login seen from
several browsers at once is what a stolen login looks like, and on 2026-12-21 Instagram locked the account
as "someone may have logged in". Now every request names the Firefox version that is really installed, read
from the same Firefox profile the login comes from, and the languages that Firefox sends.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from . import config

FALLBACK_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
FALLBACK_LANG = "en-US,en;q=0.5"
_VERSION = re.compile(r"^LastVersion=(\d+)\.", re.M)
_LANGS = re.compile(r'user_pref\("intl\.accept_languages",\s*"([^"]*)"\);')


def firefox_roots(platform: str = sys.platform) -> list[Path]:
    """Folders that hold Firefox profiles on this computer."""
    home = Path.home()
    if platform == "win32":
        base = os.environ.get("APPDATA")
        return [Path(base) / "Mozilla" / "Firefox" / "Profiles"] if base else []
    if platform == "darwin":
        return [home / "Library" / "Application Support" / "Firefox" / "Profiles"]
    return [home / ".mozilla" / "firefox", home / "snap" / "firefox" / "common" / ".mozilla" / "firefox"]


def firefox_profile(roots: list[Path] | None = None) -> Path | None:
    """The profile yt-dlp takes the login from: the one whose cookies changed last."""
    best, best_t = None, -1.0
    for root in roots if roots is not None else firefox_roots():
        try:
            dirs = [d for d in root.iterdir() if d.is_dir()]
        except OSError:
            continue
        for d in dirs:
            try:
                t = (d / "cookies.sqlite").stat().st_mtime
            except OSError:
                continue
            if t > best_t:
                best, best_t = d, t
    return best


def firefox_major(profile: Path | None) -> int | None:
    """The main Firefox version that last opened this profile (compatibility.ini), e.g. 146."""
    if profile is None:
        return None
    try:
        m = _VERSION.search((profile / "compatibility.ini").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return int(m.group(1)) if m and 60 <= int(m.group(1)) < 1000 else None


def _os_part(platform: str) -> str:
    if platform == "win32":
        return "Windows NT 10.0; Win64; x64"
    if platform == "darwin":
        return "Macintosh; Intel Mac OS X 10.15"
    return "X11; Linux x86_64"


def accept_language(profile: Path | None) -> str:
    """The Accept-Language header Firefox builds from its language list, if you set one in Settings."""
    if profile is None:
        return FALLBACK_LANG
    try:
        m = _LANGS.search((profile / "prefs.js").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return FALLBACK_LANG
    langs = [x.strip() for x in (m.group(1) if m else "").split(",") if x.strip()]
    if not langs:
        return FALLBACK_LANG
    n = len(langs)
    parts = [langs[0]]
    for i, lang in enumerate(langs[1:], 1):
        q = int((1 - i / n) * 10 + 0.5) / 10  # Firefox rounds to one decimal: 0.75 -> 0.8
        parts.append(f"{lang};q={max(q, 0.1):.1f}")
    return ",".join(parts)


def identity(platform: str = sys.platform, roots: list[Path] | None = None) -> dict:
    """{"User-Agent": ..., "Accept-Language": ...} for every request that carries your Instagram login."""
    if config.browser() != "firefox":
        return {"User-Agent": FALLBACK_UA, "Accept-Language": FALLBACK_LANG}
    profile = firefox_profile(roots)
    major = firefox_major(profile)
    ua = (f"Mozilla/5.0 ({_os_part(platform)}; rv:{major}.0) Gecko/20100101 Firefox/{major}.0"
          if major else FALLBACK_UA)
    return {"User-Agent": ua, "Accept-Language": accept_language(profile)}


def user_agent() -> str:
    return identity()["User-Agent"]
