"""data_dir/settings.json: the sorter's own settings (publish settings stay in publish.json).

backup_dir       a second folder for backups (a OneDrive folder, say); empty means none
price_input      dollars per million input tokens (Claude Haiku 5.5 by default)
price_output     dollars per million output tokens
price_search     dollars per web search
tmdb_api_key     a free TMDB v3 key for "where to watch" on films and series (or set TMDB_API_KEY)
tmdb_region      the country whose streaming services are shown (IT by default)
igdb_client_id   your free Twitch developer app's Client ID, for videogame covers from IGDB (or IGDB_CLIENT_ID)
igdb_client_secret  that app's Client Secret (or IGDB_CLIENT_SECRET)
recipes_dir      where each recipe's .md file goes; empty means data_dir/recipes
browser          whose Instagram login to read: firefox (default), chrome, safari, edge or brave (or SORTER_BROWSER)
recipes_doc_id   the Recipes Google Doc the sorter keeps up to date (set by `py -m sorter recipes-doc setup`)
auto_publish_hours  publish to the phone by itself this often, when new posts were filed (2 by default, 0 = off)
instagram_login  true: the sorter may read Instagram with your browser's login; false (default): it never does
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {"backup_dir": "", "price_input": 0.10, "price_output": 0.50, "price_search": 0.01,
            "tmdb_api_key": "", "tmdb_region": "IT", "igdb_client_id": "", "igdb_client_secret": "", "recipes_dir": "", "recipes_doc_id": "",
            "auto_publish_hours": 2.0, "instagram_login": False}
NUMBERS = ("price_input", "price_output", "price_search", "auto_publish_hours")


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "settings.json"


def load(data_dir: Path) -> dict:
    try:
        raw = json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in NUMBERS:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
                if v < 0:
                    continue
            out[k] = v
    return out


def save(data_dir: Path, **changes) -> dict:
    st = load(data_dir)
    st.update(changes)
    p = _path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return load(data_dir)


def login_on(data_dir: Path) -> bool:
    """May the sorter use your Instagram login? Only when Settings says so (SORTER_INSTAGRAM_LOGIN=1 or 0 wins)."""
    env = os.environ.get("SORTER_INSTAGRAM_LOGIN")
    return env == "1" if env in ("0", "1") else load(data_dir).get("instagram_login") is True


LOGIN_OFF = ("Reading Instagram with your login is off, so the sorter asked Instagram nothing. "
             "You can turn it on in Settings.")


def tmdb_key(data_dir: Path) -> str:
    """The TMDB key from Settings, else from the TMDB_API_KEY environment variable."""
    return str(load(data_dir).get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()


def igdb_codes(data_dir: Path) -> tuple[str, str]:
    """IGDB's Client ID and Client Secret from Settings, else from IGDB_CLIENT_ID / IGDB_CLIENT_SECRET."""
    st = load(data_dir)
    cid = str(st.get("igdb_client_id") or os.environ.get("IGDB_CLIENT_ID") or "").strip()
    secret = str(st.get("igdb_client_secret") or os.environ.get("IGDB_CLIENT_SECRET") or "").strip()
    return cid, secret
