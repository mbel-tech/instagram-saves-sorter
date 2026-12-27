"""Duplicate boxes made before "one name per thing" (names.py): find boxes that mean the same thing ("Workout"
and "Workouts", "Ristoranti" and "Restaurants") and merge one into the other when you press Merge.

Merge moves every post into the box you keep, then deletes the empty box. A backup is made first and the whole
merge is one change on Recent changes, so Undo puts the box and its posts back.
Nothing a post carries is lost: its card (fields, summary, tags, notes), its read, its flags and its files stay as
they are, because they belong to the post, not to the box. What belongs to the box that goes is carried over:
- the date each post was filed (kept, not reset to the day of the merge) and how it was filed;
- what the box is about (a city or a country), when the kept box has none;
- the things Split filed into it (post_things), which now point at the kept box;
- its "not the same box" answers are put away with it, so a later box that gets the same id inherits none.
Refused, so nothing has to be dropped or guessed: boxes of two different kinds (Places and Recipes: the posts
would stop counting as one of them; use Move inside instead), and a box on the phone with one kept off it (the
merge would change what the phone shows: put both on or both off first).
Undo is refused when a new box has taken the deleted box's id since, so posts never land in the wrong box.
When the box you keep has no type (not even from a box above it) and the box that goes has one, the kept box takes
that type. Otherwise merging "Food and recipes" into "Recipes and cooking" made every recipe stop counting as one,
and the recipe files and the Recipes Doc lost them (2026-12-21).

Never offered: Leave alone or hidden boxes, a box with boxes inside it as the one that goes, and pairs where
both boxes come from Instagram (deleting a collection the next import brings back helps nobody).
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from . import db as D
from . import names as N


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS box_not_same (a INTEGER NOT NULL, b INTEGER NOT NULL, "
                 "PRIMARY KEY (a, b))")


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _has_children(conn, cid: int) -> bool:
    return conn.execute("SELECT 1 FROM collections WHERE parent_id = ? LIMIT 1", (cid,)).fetchone() is not None


def _parent(conn, cid: int):
    row = conn.execute("SELECT parent_id FROM collections WHERE id = ?", (cid,)).fetchone()
    return row[0] if row else None


def _keeper(a: dict, b: dict) -> tuple[dict, dict]:
    """(keep, goes): an Instagram box stays; else the box with a type; else the one with more posts."""
    def score(x):
        return (x["source"] == "instagram", x["type"] != "none", x["count"], -x["id"])
    return (a, b) if score(a) >= score(b) else (b, a)


def _can_go(conn, box: dict) -> bool:
    return box["source"] == "user" and not _has_children(conn, box["id"])


def find(conn: sqlite3.Connection) -> list[dict]:
    """Pairs of boxes that look like the same box: [{"keep": box, "goes": box}], boxes as in D.flat_boxes."""
    ensure_table(conn)
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    boxes = [b for b in D.flat_boxes(conn) if b["id"] not in off]  # flat_boxes leaves hidden boxes out too
    not_same = {(r[0], r[1]) for r in conn.execute("SELECT a, b FROM box_not_same")}
    parent = {b["id"]: _parent(conn, b["id"]) for b in boxes}
    by_key: dict[str, list[dict]] = defaultdict(list)
    for b in boxes:
        k = N.concept_key(b["path"].split(" > ")[-1])
        if k:
            by_key[k].append(b)
    out, seen = [], set()

    def offer(x, y):
        p = _pair(x["id"], y["id"])
        if p in seen or p in not_same:
            return
        keep, goes = _keeper(x, y)
        if not _can_go(conn, goes):
            keep, goes = goes, keep
            if not _can_go(conn, goes):
                return
        seen.add(p)
        out.append({"keep": keep, "goes": goes})

    for group in by_key.values():
        if len(group) < 2:
            continue
        siblings: dict = defaultdict(list)
        for b in group:
            siblings[parent[b["id"]]].append(b)
        for same_parent in siblings.values():  # "Workout" and "Workouts" side by side
            for i, x in enumerate(same_parent):
                for y in same_parent[i + 1:]:
                    offer(x, y)
        top = [b for b in group if parent[b["id"]] is None]
        inner = [b for b in group if parent[b["id"]] is not None]
        if len(top) == 1 and len(inner) == 1:  # "Restaurants" on top and the one "Altri posti > Restaurants"
            offer(top[0], inner[0])
    return sorted(out, key=lambda p: p["keep"]["path"].casefold())


def not_same(conn: sqlite3.Connection, a: int, b: int) -> None:
    ensure_table(conn)
    with conn:
        conn.execute("INSERT OR IGNORE INTO box_not_same (a, b) VALUES (?, ?)", _pair(a, b))


def merge(conn: sqlite3.Connection, keep_id: int, goes_id: int, *, backup: bool = True) -> int:
    """Move every post of goes into keep, then delete goes. One undoable change. Returns posts moved."""
    from . import bulk as BK
    if keep_id == goes_id:
        raise ValueError("Pick two different boxes.")
    keep, goes = D.get_collection(conn, keep_id), D.get_collection(conn, goes_id)
    if keep is None or goes is None:
        raise ValueError("That box doesn't exist any more.")
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    if keep_id in off or goes_id in off:
        raise ValueError("Leave alone and hidden boxes are never merged.")
    if goes["source"] != "user":
        raise ValueError(f"{goes['name']} comes from Instagram, so it can't be the box that goes.")
    if _has_children(conn, goes_id):
        raise ValueError(f"{goes['name']} has boxes inside it. Move them out first.")
    why = why_not(conn, keep_id, goes_id)
    if why:
        raise ValueError(why)
    if backup:
        from .backup import backup_conn
        backup_conn(conn, "before-merge")
    N.ensure_table(conn)
    ensure_table(conn)
    row = dict(conn.execute("SELECT * FROM collections WHERE id = ?", (goes_id,)).fetchone())
    members = [dict(r) for r in conn.execute(
        "SELECT post_id, how, added_at FROM post_collections WHERE collection_id = ?", (goes_id,))]
    taken_out = [list(r) for r in conn.execute(
        "SELECT post_id, hidden_at FROM hidden_memberships WHERE collection_id = ?", (goes_id,))]
    aliases = [r[0] for r in conn.execute("SELECT key FROM box_aliases WHERE box_id = ?", (goes_id,))]
    steps, moved = [], 0
    takes_type = goes["type"] != "none" and D.effective_type(conn, keep_id) == "none"
    with conn:
        if takes_type:  # the kept box carries on what the box that goes was for
            conn.execute("UPDATE collections SET type = ? WHERE id = ?", (goes["type"], keep_id))
            steps.append({"op": "set_type", "box": keep_id, "before": keep["type"]})
        keep_about = conn.execute("SELECT about FROM collections WHERE id = ?", (keep_id,)).fetchone()[0] or ""
        if row.get("about") and not keep_about:  # the city or country the box was about
            conn.execute("UPDATE collections SET about = ? WHERE id = ?", (row["about"], keep_id))
            steps.append({"op": "set_about", "box": keep_id, "before": keep_about})
        things = [list(r) for r in conn.execute(
            "SELECT post_id, idx FROM post_things WHERE box_id = ?", (goes_id,))] if _has_table(conn, "post_things") else []
        if things:  # the things Split filed into the box that goes
            conn.execute("UPDATE post_things SET box_id = ? WHERE box_id = ?", (keep_id, goes_id))
            steps.append({"op": "things_box", "box": goes_id, "rows": things})
        not_same_rows = [list(r) for r in conn.execute("SELECT a, b FROM box_not_same WHERE a = ? OR b = ?",
                                                       (goes_id, goes_id))]
        conn.execute("DELETE FROM box_not_same WHERE a = ? OR b = ?", (goes_id, goes_id))
        for m in members:
            cur = conn.execute("INSERT INTO post_collections (post_id, collection_id, added_at, how) "
                               "VALUES (?, ?, COALESCE(?, strftime('%s','now')), ?) ON CONFLICT DO NOTHING",
                               (m["post_id"], keep_id, m["added_at"], m["how"] or "hand"))
            if cur.rowcount:
                steps.append({"op": "add", "post": m["post_id"], "box": keep_id})
                moved += 1
        for m in members:
            steps.append({"op": "remove", "post": m["post_id"], "box": goes_id, "how": m["how"],
                          "at": m["added_at"]})
        conn.execute("DELETE FROM post_collections WHERE collection_id = ?", (goes_id,))
        conn.execute("DELETE FROM hidden_memberships WHERE collection_id = ?", (goes_id,))
        conn.execute("UPDATE box_aliases SET box_id = ? WHERE box_id = ?", (keep_id, goes_id))
        k = N.concept_key(goes["name"])
        new_alias = bool(k) and conn.execute("SELECT 1 FROM box_aliases WHERE key = ?", (k,)).fetchone() is None
        if new_alias:  # later reads that propose the old name go to the box you kept
            conn.execute("INSERT INTO box_aliases (key, box_id, at) VALUES (?, ?, strftime('%s','now'))",
                         (k, keep_id))
        conn.execute("DELETE FROM box_hidden WHERE collection_id = ?", (goes_id,))
        conn.execute("DELETE FROM collections WHERE id = ?", (goes_id,))
    # Undo runs the steps backwards, so this last step runs first: the box comes back, then its posts.
    steps.append({"op": "delete_box", "box": goes_id, "row": row, "taken_out": taken_out,
                  "aliases": aliases, "new_alias": k if new_alias else "", "not_same": not_same_rows})
    BK.new_batch(conn, "merge_boxes", f"Merged box {goes['name']} into {keep['name']}", steps)
    return moved


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _phone_off(conn, cid: int) -> bool:
    from . import config
    from .publish.snapshot import load_settings
    return cid in load_settings(config.data_dir())["hidden_boxes"]


def why_not(conn: sqlite3.Connection, keep_id: int, goes_id: int) -> str:
    """Why these two boxes can't be merged without losing or changing something, or "" when they can."""
    keep, goes = D.get_collection(conn, keep_id), D.get_collection(conn, goes_id)
    if keep is None or goes is None:
        return "That box doesn't exist any more."
    kt, gt = D.effective_type(conn, keep_id), D.effective_type(conn, goes_id)
    if kt != "none" and gt != "none" and kt != gt:
        from .types import TYPES
        label = lambda t: TYPES[t].label if t in TYPES else t
        return (f"{goes['name']} ({label(gt)}) and {keep['name']} ({label(kt)}) are for different kinds of posts, "
                "so a merge would lose what one of them knows. Use Move inside instead.")
    if _phone_off(conn, keep_id) != _phone_off(conn, goes_id):
        return (f"One of {goes['name']} and {keep['name']} is kept off the phone and the other is not. "
                "Put both on or both off the phone first (the switch on each box page), then merge.")
    return ""


def undo_step(conn: sqlite3.Connection, s: dict) -> int:
    """Put a deleted box back (called by bulk.undo, inside its transaction)."""
    row = s["row"]
    there = conn.execute("SELECT name, parent_id FROM collections WHERE id = ?", (s["box"],)).fetchone()
    if there is not None and (there[0], there[1]) != (row.get("name"), row.get("parent_id")):
        raise ValueError(f"A newer box, {there[0]}, now uses the merged box's number, so this merge can't be undone "
                         "safely. Nothing was changed.")
    cols = [c for c in row if c in {r[1] for r in conn.execute("PRAGMA table_info(collections)")}]
    conn.execute(f"INSERT OR IGNORE INTO collections ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 [row[c] for c in cols])
    for pid, at in s.get("taken_out") or []:
        conn.execute("INSERT OR IGNORE INTO hidden_memberships (post_id, collection_id, hidden_at) VALUES (?, ?, ?)",
                     (pid, s["box"], at))
    for key in s.get("aliases") or []:
        conn.execute("UPDATE box_aliases SET box_id = ? WHERE key = ?", (s["box"], key))
    if s.get("new_alias"):
        conn.execute("DELETE FROM box_aliases WHERE key = ?", (s["new_alias"],))
    for a, b in s.get("not_same") or []:
        conn.execute("INSERT OR IGNORE INTO box_not_same (a, b) VALUES (?, ?)", (a, b))
    return 1
