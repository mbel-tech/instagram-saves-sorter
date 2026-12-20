"""A ready-made setup for your boxes (box_setup.json in the repo, or SORTER_BOX_SETUP): types, which box a
collection goes inside, and which boxes to leave alone. It is applied only to collections an import has just
created, so anything you change later in the app is never undone.

    {"boxes": {"Altri posti": {"type": "places"},
               "Milanazione": {"inside": "Altri posti"},
               "Studio inspo": {"leave_alone": true}}}
"""
import json
import os
from pathlib import Path

from . import config
from . import db as D


REPO = Path(__file__).resolve().parent.parent


def setup_path() -> Path:
    """SORTER_BOX_SETUP, else box_setup.json in the data folder (your own, kept out of the code folder so
    updates never clash with it), else box_setup.json in the repo, else the starter setup (box_setup.starter.json:
    a few common boxes for someone with no collections)."""
    env = os.environ.get("SORTER_BOX_SETUP")
    if env:
        return Path(env)
    for p in (config.data_dir() / "box_setup.json", REPO / "box_setup.json"):
        if p.exists():
            return p
    return REPO / "box_setup.starter.json"


def load_setup(path: Path | None = None) -> dict:
    try:
        raw = json.loads(Path(path or setup_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"boxes": {}}
    boxes = raw.get("boxes") if isinstance(raw, dict) else None
    return {"boxes": {k: v for k, v in boxes.items() if isinstance(k, str) and isinstance(v, dict)}
            if isinstance(boxes, dict) else {}}


def apply_setup(conn, setup: dict, new_ids: list[int]) -> list[str]:
    """Apply the setup to the boxes in new_ids. Returns the names it changed."""
    new = set(new_ids)
    key = lambda n: " ".join(str(n).split()).casefold()
    by_name = {}
    for r in conn.execute("SELECT id, name FROM collections WHERE parent_id IS NULL ORDER BY id"):
        by_name.setdefault(key(r["name"]), r["id"])
    for r in conn.execute("SELECT id, name FROM collections WHERE source = 'instagram' ORDER BY id"):
        by_name.setdefault(key(r["name"]), r["id"])
    done = []
    for name, rule in setup.get("boxes", {}).items():
        cid = by_name.get(key(name))
        if cid is None or cid not in new:
            continue
        if rule.get("type") in config.COLLECTION_TYPES:
            D.set_collection_type(conn, cid, rule["type"])
        if rule.get("leave_alone") is True:
            D.set_leave_alone(conn, cid, True)
        _set_about_once(conn, cid, rule)
        parent = by_name.get(key(rule.get("inside") or ""))
        if parent and parent != cid:
            try:
                D.move_box(conn, cid, parent)
            except ValueError:
                pass
        done.append(name)
    return done


def create_missing(conn, setup: dict) -> list[str]:
    """Make the boxes marked "create": true that don't exist yet (a sub-box needs its "inside" box).

    Each one is made only once, so a box you later move or rename is not made again.
    """
    conn.execute("CREATE TABLE IF NOT EXISTS setup_made (name TEXT PRIMARY KEY)")
    key = lambda n: " ".join(str(n).split()).casefold()
    made_before = {r[0] for r in conn.execute("SELECT name FROM setup_made")}
    rows = lambda: [dict(r) for r in conn.execute(
        "SELECT id, name, parent_id FROM collections ORDER BY parent_id IS NOT NULL, id")]
    boxes = rows()
    made = []
    for name, rule in setup.get("boxes", {}).items():
        if rule.get("create") is not True or key(name) in made_before or not name.strip():
            continue
        inside = rule.get("inside")
        parent = None
        if inside:
            parent = next((b["id"] for b in boxes if key(b["name"]) == key(inside)), None)
            if parent is None:
                continue
        siblings = [b for b in boxes if key(b["name"]) == key(name) and b["parent_id"] == parent]
        if not siblings:
            if parent is not None:
                cid = D.create_subbox(conn, parent, name.strip())
            else:
                with conn:
                    cid = conn.execute("INSERT INTO collections (name, type, parent_id, source) "
                                       "VALUES (?, 'none', NULL, 'user')", (name.strip(),)).lastrowid
            if rule.get("type") in config.COLLECTION_TYPES:
                D.set_collection_type(conn, cid, rule["type"])
            made.append(name)
            boxes = rows()
        with conn:
            conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (key(name),))
    # "move_existing": true moves a box that already exists into its "inside" box, once.
    made_before = {r[0] for r in conn.execute("SELECT name FROM setup_made")}
    for name, rule in setup.get("boxes", {}).items():
        mark = "move:" + key(name)
        if rule.get("move_existing") is not True or not rule.get("inside") or mark in made_before:
            continue
        box = next((b for b in boxes if key(b["name"]) == key(name)), None)
        parent = next((b for b in boxes if key(b["name"]) == key(rule["inside"])), None)
        if box is None or parent is None or box["id"] == parent["id"]:
            continue
        try:
            D.move_box(conn, box["id"], parent["id"])
        except ValueError:
            pass
        if rule.get("type") in config.COLLECTION_TYPES:
            D.set_collection_type(conn, box["id"], rule["type"])
        with conn:
            conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (mark,))
        made.append(name)
        boxes = rows()
    # "about" says once what an existing box is about (a box you have already set keeps yours).
    for name, rule in setup.get("boxes", {}).items():
        mark = "about:" + key(name)
        if not isinstance(rule.get("about"), dict) or mark in made_before:
            continue
        found = [b for b in boxes if key(b["name"]) == key(name)]
        for b in found:
            _set_about_once(conn, b["id"], rule)
        if found:
            with conn:
                conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (mark,))
    # "hide": true hides a box once (the AI leaves it alone, it is off the phone and out of the lists).
    for name, rule in setup.get("boxes", {}).items():
        mark = "hide:" + key(name)
        if rule.get("hide") is not True or mark in made_before:
            continue
        for b in [b for b in boxes if key(b["name"]) == key(name)]:
            hide_box(conn, b["id"])
        if any(key(b["name"]) == key(name) for b in boxes):
            with conn:
                conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (mark,))
            made.append(name)
    return made


def _set_about_once(conn, cid: int, rule: dict) -> None:
    from . import about as AB
    ab = rule.get("about")
    if not isinstance(ab, dict) or AB.get_about(conn, cid):
        return
    AB.set_about(conn, cid, str(ab.get("city") or ""), str(ab.get("country") or ""), lat=ab.get("lat"),
                 lon=ab.get("lon"), lookup=lambda q: None)  # no lookup while importing: coordinates come with it


def hide_box(conn, cid: int) -> None:
    from .publish.snapshot import set_phone_hidden
    D.set_hidden(conn, cid, True)
    set_phone_hidden(config.data_dir(), cid, True)


def refile_suggested(conn) -> int:
    """Posts already read whose suggested box is set to auto_file go into it (after the setup changes)."""
    from . import pipeline as PL
    n = 0
    alone = D.left_alone_posts(conn)
    for r in conn.execute("SELECT post_id, suggested_box FROM analysis WHERE status = 'done' AND suggested_box != ''"
                          ).fetchall():
        if r[0] not in alone:
            inside = conn.execute("SELECT 1 FROM post_collections pc JOIN collections c ON c.id = pc.collection_id "
                                  "WHERE pc.post_id = ? AND c.name = ?", (r[0], r[1].split(" > ")[-1])).fetchone()
            if not inside and PL.auto_file(conn, r[0], r[1]):
                n += 1
    return n
