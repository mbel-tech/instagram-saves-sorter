"""Duplicate boxes made before "one name per thing" (names.py): find boxes that mean the same thing ("Workout"
and "Workouts", "Ristoranti" and "Restaurants") and merge one into the other when you press Merge.

Merge moves every post into the box you keep, then deletes the empty box. A backup is made first and the whole
merge is one change on Recent changes, so Undo puts the box and its posts back.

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
    if backup:
        from .backup import backup_conn
        backup_conn(conn, "before-merge")
    N.ensure_table(conn)
    row = dict(conn.execute("SELECT * FROM collections WHERE id = ?", (goes_id,)).fetchone())
    members = [dict(r) for r in conn.execute(
        "SELECT post_id, how FROM post_collections WHERE collection_id = ?", (goes_id,))]
    taken_out = [list(r) for r in conn.execute(
        "SELECT post_id, hidden_at FROM hidden_memberships WHERE collection_id = ?", (goes_id,))]
    aliases = [r[0] for r in conn.execute("SELECT key FROM box_aliases WHERE box_id = ?", (goes_id,))]
    steps, moved = [], 0
    with conn:
        for m in members:
            cur = conn.execute("INSERT INTO post_collections (post_id, collection_id, added_at, how) "
                               "VALUES (?, ?, strftime('%s','now'), ?) ON CONFLICT DO NOTHING",
                               (m["post_id"], keep_id, m["how"] or "hand"))
            if cur.rowcount:
                steps.append({"op": "add", "post": m["post_id"], "box": keep_id})
                moved += 1
        for m in members:
            steps.append({"op": "remove", "post": m["post_id"], "box": goes_id, "how": m["how"]})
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
                     "aliases": aliases, "new_alias": k if new_alias else ""})
    BK.new_batch(conn, "merge_boxes", f"Merged box {goes['name']} into {keep['name']}", steps)
    return moved


def undo_step(conn: sqlite3.Connection, s: dict) -> int:
    """Put a deleted box back (called by bulk.undo, inside its transaction)."""
    row = s["row"]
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
    return 1
