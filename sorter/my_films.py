"""Films and series you add by hand (my_films.json in the repo), next to the ones saved on Instagram.

Each entry joins your films box as "to watch" when the app starts, once: after that the card is yours, and changing,
moving or letting it go in the app sticks. There is no Instagram post behind it, so nothing here is ever read from
Instagram or sent to Claude, and its link opens the page given in the file. The sorter never writes the file.

    [{"id": "my-dune", "title": "Dune", "kind": "film", "year": "2021", "genre": "...", "creator": "director",
      "link": "https://...", "summary": "..."}]

"id" starts with "my-" (small letters, digits, dashes) and must not change later. "kind" is film or series.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from . import db as D
from .cards import save_card

FILE = Path(__file__).resolve().parent.parent / "my_films.json"
BOX_NAME = "Films and TV"  # made only when you have no films box at all
_ID = re.compile(r"my-[a-z0-9-]{1,60}")
_FIELDS = ("title", "kind", "year", "genre", "creator")


def is_own(post) -> bool:
    """True for a film added by hand: there is no Instagram post to open or read."""
    return post["shortcode"].startswith("my-") and "instagram.com/" not in post["url"]


def own_ids(conn: sqlite3.Connection) -> set[int]:
    return {r["id"] for r in conn.execute("SELECT id, shortcode, url FROM posts WHERE shortcode LIKE 'my-%'")
            if is_own(r)}


def read_all(file: Path | None = None) -> list[dict]:
    """The valid entries of the file; a missing or broken file means none."""
    try:
        raw = json.loads(Path(file or FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in raw if isinstance(f, dict) and _ID.fullmatch(str(f.get("id") or ""))
            and str(f.get("title") or "").strip() and str(f.get("link") or "").startswith("https://")
            ] if isinstance(raw, list) else []


def _films_box(conn: sqlite3.Connection) -> int | None:
    """Your fullest films box, never a Leave alone or hidden one. None when those are the only ones."""
    boxes = [r[0] for r in conn.execute(
        "SELECT c.id FROM collections c LEFT JOIN post_collections pc ON pc.collection_id = c.id "
        "WHERE c.type = 'films_tv' GROUP BY c.id ORDER BY COUNT(pc.post_id) DESC, c.id")]
    if not boxes:
        return D.create_box(conn, BOX_NAME, "films_tv")
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    return next((b for b in boxes if b not in off), None)


def add_missing(conn: sqlite3.Connection) -> list[str]:
    """Add the films of the file that the library has never had. Returns their titles."""
    known = {r[0] for r in conn.execute("SELECT shortcode FROM posts WHERE shortcode LIKE 'my-%'")}
    new = [f for f in read_all() if f["id"] not in known]
    box = _films_box(conn) if new else None
    if box is None:
        return []
    now = int(time.time())
    for f in new:
        with conn:
            pid = conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) "
                               "VALUES (?, ?, '', ?, ?)", (f["id"], f["link"], now, now)).lastrowid
        fields = {k: str(f.get(k) or "").strip() for k in _FIELDS} | {"status": "to watch"}
        save_card(conn, pid, summary=str(f.get("summary") or ""), fields=fields, sources=dict.fromkeys(fields, "you"))
        D.add_to_box(conn, pid, box)
    return [f["title"] for f in new]
