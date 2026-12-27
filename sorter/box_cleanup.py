"""The box cleanup you asked for on 2026-12-21 ("sort the boxes better to streamline the filing"). Runs once at
app start, after the setup file, and is one change on Recent changes, so Undo puts every box back where it was.

What it does, each step only when it still applies (a box you have already moved or renamed is left as it is):
- Boxes in the wrong place go back where filing expects them:
  Giapponesazioooone (any number of "o") and AmsterDAM go inside Altri posti, about Japan and Amsterdam;
  Shops and Restaurants go back inside Altri posti (from AmsterDAM and Milanazione);
  "Claude plugins, connectors and tips" (with Claude tips inside) goes inside AI, next to Repos.
- Look-alike boxes become one:
  Tattoo inspiration becomes Art inspiration > Tattoos (merged into it when that box exists already);
  Recipes and cooking holds recipes (it lost its type when Food and recipes was merged into it);
  AI video tools is merged into AI.
Leave alone and hidden boxes are never touched, and nothing here asks Claude or Instagram anything.
"""
from __future__ import annotations

import re
import sqlite3

from . import db as D

MARK = "cleanup:2026-12-21"

PLACES_TOP = "Altri posti"
INTO_PLACES = {  # box name -> what it is about, when it has nothing set
    "giapponesazioooone": {"country": "Japan"},
    "amsterdam": {"city": "Amsterdam", "country": "Netherlands", "lat": 52.3676, "lon": 4.9041},
}
BACK_INTO_PLACES = ("Shops", "Restaurants")
CLAUDE_TIPS, AI_TOP = "Claude plugins, connectors and tips", "AI"
TATTOO_OLD, TATTOO_NEW, ART = "Tattoo inspiration", "Tattoos", "Art inspiration"
RECIPES_BOX = "Recipes and cooking"
AI_VIDEO = "AI video tools"


def key(name: str) -> str:
    """Names match ignoring case, spaces and repeated letters ("Giapponesaziooone" is "Giapponesazioooone")."""
    k = " ".join(str(name or "").split()).casefold()
    return re.sub(r"(.)\1+", r"\1", k)


def _done(conn) -> bool:
    conn.execute("CREATE TABLE IF NOT EXISTS setup_made (name TEXT PRIMARY KEY)")
    return conn.execute("SELECT 1 FROM setup_made WHERE name = ?", (MARK,)).fetchone() is not None


def _boxes(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name, type, parent_id, source FROM collections ORDER BY id")]


def run(conn: sqlite3.Connection, *, backup: bool = True) -> list[str]:
    """Do the cleanup once. Returns one line per thing changed (empty when there was nothing to do)."""
    from . import bulk as BK
    if _done(conn):
        return []
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    if backup and conn.execute("SELECT 1 FROM collections LIMIT 1").fetchone():
        from .backup import backup_conn
        backup_conn(conn, "before-box-cleanup")
    steps: list[dict] = []
    said: list[str] = []

    def find(name: str, parent: int | None | str = "any") -> list[dict]:
        return [b for b in _boxes(conn) if key(b["name"]) == key(name) and b["id"] not in off
                and (parent == "any" or b["parent_id"] == parent)]

    def top(name: str) -> dict | None:
        hit = find(name, None) or find(name)
        return hit[0] if hit else None

    def move(b: dict, parent: dict) -> bool:
        if b["parent_id"] == parent["id"] or b["id"] == parent["id"]:
            return False
        try:
            D.move_box(conn, b["id"], parent["id"])
        except (ValueError, sqlite3.IntegrityError):  # a same-named box is there already
            return False
        steps.append({"op": "move_box", "box": b["id"], "before": b["parent_id"]})
        said.append(f"Moved {b['name']} into {parent['name']}.")
        return True

    def merge(keep: dict, goes: dict) -> bool:
        from . import box_merge as BM
        try:
            BM.merge(conn, keep["id"], goes["id"], backup=False)  # its own change on Recent changes
        except ValueError as e:
            said.append(f"Left {goes['name']} as it is: {e}")
            return False
        said.append(f"Merged {goes['name']} into {keep['name']}.")
        return True

    places = top(PLACES_TOP)
    if places is not None:
        for name, about in INTO_PLACES.items():
            for b in find(name):
                if b["parent_id"] is None and move(b, places):
                    _about_once(conn, b["id"], about, steps)
        for name in BACK_INTO_PLACES:
            for b in find(name):
                if b["parent_id"] == places["id"]:
                    continue
                there = find(name, places["id"])
                if there:
                    merge(there[0], b)
                else:
                    move(b, places)

    ai = top(AI_TOP)
    if ai is not None:
        for b in find(CLAUDE_TIPS):
            if b["parent_id"] != ai["id"]:
                move(b, ai)
        for b in find(AI_VIDEO):
            if b["parent_id"] == ai["id"]:
                merge(ai, b)

    art = top(ART)
    if art is not None:
        for b in find(TATTOO_OLD):
            there = find(TATTOO_NEW, art["id"])
            if there:
                merge(there[0], b)
                continue
            if not move(b, art):
                continue
            try:
                with conn:
                    conn.execute("UPDATE collections SET name = ? WHERE id = ?", (TATTOO_NEW, b["id"]))
            except sqlite3.IntegrityError:
                continue
            steps.append({"op": "rename_box", "box": b["id"], "before": b["name"]})
            said.append(f"Renamed {b['name']} to {TATTOO_NEW}.")

    for b in find(RECIPES_BOX):
        if D.effective_type(conn, b["id"]) == "none":
            D.set_collection_type(conn, b["id"], "recipes")
            steps.append({"op": "set_type", "box": b["id"], "before": b["type"]})
            said.append(f"{b['name']} now holds recipes.")

    if steps:
        BK.new_batch(conn, "box_cleanup", "Box cleanup: boxes moved back to their place", steps)
    with conn:
        conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (MARK,))
    return said


def _about_once(conn, cid: int, about: dict, steps: list[dict]) -> None:
    from . import about as AB
    if AB.get_about(conn, cid):
        return
    before = conn.execute("SELECT about FROM collections WHERE id = ?", (cid,)).fetchone()[0] or ""
    AB.set_about(conn, cid, about.get("city", ""), about.get("country", ""), lat=about.get("lat"),
                 lon=about.get("lon"), lookup=lambda q: None)
    steps.append({"op": "set_about", "box": cid, "before": before})
