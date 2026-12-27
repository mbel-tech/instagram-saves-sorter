"""Sorting the pile in bulk: To sort in groups, filing many posts at once, auto-filing, and undo.

Every change made here is recorded as one batch (`batches`), which can be undone as a whole from Recent changes.
A batch's detail is the list of steps it took, so undo walks them backwards:

  {"op": "add", "post", "box"}                  filed into a box          -> taken out again
  {"op": "remove", "post", "box", "how"}        taken out of a box        -> put back, as it was
  {"op": "hide", "post", "box"}                 hidden from an Instagram collection -> shown again
  {"op": "tags", "post", "before"}              tags changed              -> old tags back
  {"op": "create_box", "box"}                   box made                  -> removed if still empty
  {"op": "mark", "post", "mark"}                post ignored (let go)     -> mark removed
  {"op": "unsplit", "post"}                     post split into its things -> the things wait to be split again
  {"op": "move_box", "box", "before"}           box moved inside another -> back under its old parent
  {"op": "rename_box", "box", "before"}         box renamed               -> old name back
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter

from . import db as D
from . import names as N
from . import settings as ST
from .cards import get_card, save_card
from .types import TYPES

KEEP_BATCHES = 30
NEW_BOX_MIN = 5  # a new box is offered in To sort only when Claude proposed it for this many posts
PREVIEW = 12


# -- batches -----------------------------------------------------------------------------------------------
def new_batch(conn: sqlite3.Connection, kind: str, label: str, steps: list[dict]) -> int | None:
    if not steps:
        return None
    with conn:
        return conn.execute("INSERT INTO batches (kind, label, at, detail) VALUES (?, ?, ?, ?)",
                            (kind, label, int(time.time()), json.dumps(steps))).lastrowid


def _append(conn, batch_id: int, steps: list[dict]) -> None:
    row = conn.execute("SELECT detail FROM batches WHERE id = ?", (batch_id,)).fetchone()
    with conn:
        conn.execute("UPDATE batches SET detail = ?, at = ? WHERE id = ?",
                     (json.dumps(json.loads(row[0]) + steps), int(time.time()), batch_id))


def recent(conn: sqlite3.Connection, n: int = KEEP_BATCHES) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM batches ORDER BY at DESC, id DESC LIMIT ?", (n,)):
        d = dict(r)
        steps = json.loads(d["detail"] or "[]")
        d["posts"] = len({s.get("post") for s in steps if s.get("post")})
        d["steps"] = len(steps)
        out.append(d)
    return out


def is_small(conn: sqlite3.Connection, batch_id: int, most: int = 50) -> bool:
    """Only moves, tags or marks on a few posts: its own steps are all that is needed to take it back."""
    row = conn.execute("SELECT detail FROM batches WHERE id = ?", (batch_id,)).fetchone()
    steps = json.loads(row[0] or "[]") if row else []
    return len({s.get("post") for s in steps}) <= most and all(
        s.get("op") in ("add", "remove", "hide", "tags", "mark") for s in steps)


def undo(conn: sqlite3.Connection, batch_id: int, *, backup: bool = True) -> int:
    """Undo one batch. Returns how many steps were undone. A backup is made first."""
    row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise ValueError("No such change.")
    if row["undone_at"]:
        raise ValueError("That change was already undone.")
    if backup:
        from .backup import backup_conn
        backup_conn(conn, "before-undo")
    steps = json.loads(row["detail"] or "[]")
    n = 0
    with conn:
        for s in reversed(steps):
            n += _undo_step(conn, s)
        conn.execute("UPDATE batches SET undone_at = ? WHERE id = ?", (int(time.time()), batch_id))
    _recheck({s.get("post") for s in steps if s.get("post")}, conn)
    return n


def _undo_step(conn, s: dict) -> int:
    op = s.get("op")
    if op == "add":
        return conn.execute("DELETE FROM post_collections WHERE post_id = ? AND collection_id = ?",
                            (s["post"], s["box"])).rowcount
    if op == "remove":
        conn.execute("DELETE FROM hidden_memberships WHERE post_id = ? AND collection_id = ?", (s["post"], s["box"]))
        return conn.execute("INSERT OR IGNORE INTO post_collections (post_id, collection_id, added_at, how) "
                            "VALUES (?, ?, COALESCE(?, strftime('%s','now')), ?)",
                            (s["post"], s["box"], s.get("at"), s.get("how") or "hand")).rowcount
    if op == "hide":
        conn.execute("DELETE FROM hidden_memberships WHERE post_id = ? AND collection_id = ?", (s["post"], s["box"]))
        return conn.execute("INSERT OR IGNORE INTO post_collections (post_id, collection_id, added_at, how) "
                            "VALUES (?, ?, strftime('%s','now'), 'instagram')", (s["post"], s["box"])).rowcount
    if op == "tags":
        card = get_card(conn, s["post"])
        save_card(conn, s["post"], tags=s.get("before", ""), fields=card["fields"])
        return 1
    if op == "field":
        card = get_card(conn, s["post"])
        save_card(conn, s["post"], fields={**card["fields"], s["field"]: s.get("before", "")},
                  sources={s["field"]: s.get("source") or "you"})
        return 1
    if op == "alias":
        return conn.execute("DELETE FROM aliases WHERE field = ? AND variant = ?", (s["field"], s["variant"])).rowcount
    if op == "unsplit":
        from .split import undo_step as unsplit
        return unsplit(conn, s)
    if op == "delete_box":
        from .box_merge import undo_step
        return undo_step(conn, s)
    if op == "set_about":
        return conn.execute("UPDATE collections SET about = ? WHERE id = ?", (s.get("before") or "", s["box"])).rowcount
    if op == "things_box":
        return sum(conn.execute("UPDATE post_things SET box_id = ? WHERE post_id = ? AND idx = ?",
                                (s["box"], pid, idx)).rowcount for pid, idx in s.get("rows") or [])
    if op == "move_box":  # a box moved inside another goes back where it was
        return conn.execute("UPDATE collections SET parent_id = ? WHERE id = ?", (s.get("before"), s["box"])).rowcount
    if op == "rename_box":
        return conn.execute("UPDATE collections SET name = ? WHERE id = ?", (s["before"], s["box"])).rowcount
    if op == "set_type":
        return conn.execute("UPDATE collections SET type = ? WHERE id = ?", (s.get("before") or "none", s["box"])).rowcount
    if op == "mark":
        n = conn.execute("DELETE FROM post_marks WHERE post_id = ? AND mark = ?", (s["post"], s["mark"])).rowcount
        if n and s.get("before"):
            conn.execute("INSERT OR REPLACE INTO post_marks (post_id, mark, at) VALUES (?, ?, ?)",
                         (s["post"], s["before"], s.get("before_at") or int(time.time())))
        return n
    if op == "create_box":
        used = conn.execute("SELECT 1 FROM post_collections WHERE collection_id = ? UNION ALL "
                            "SELECT 1 FROM collections WHERE parent_id = ? LIMIT 1", (s["box"], s["box"])).fetchone()
        if used is None:
            return conn.execute("DELETE FROM collections WHERE id = ? AND source = 'user'", (s["box"],)).rowcount
    return 0


def _recheck(pids, conn) -> None:
    from . import checks
    for pid in pids:
        checks.run_checks(conn, pid)


# -- the steps ---------------------------------------------------------------------------------------------
def _check_target(conn, box_id: int) -> dict:
    box = D.get_collection(conn, box_id)
    if box is None:
        raise ValueError("That box doesn't exist any more.")
    if box_id in D.left_alone_boxes(conn):
        raise ValueError(f'"{box["name"]}" is marked Leave alone, so nothing is filed into it.')
    if box_id in D.hidden_boxes(conn):
        raise ValueError(f'"{box["name"]}" is hidden, so nothing is filed into it.')
    return box


def private_boxes(conn) -> set[int]:
    """Leave alone and hidden boxes: the Move picker never offers them and never takes a post out of one."""
    return D.left_alone_boxes(conn) | D.hidden_boxes(conn)


def only_private(conn, ids: list[int]) -> set[int]:
    """The posts of `ids` that sit in Leave alone or hidden boxes and nowhere else."""
    off = private_boxes(conn)
    out: set[int] = set()
    for pid in ids:
        mine = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
        if off and mine and mine <= off:
            out.add(pid)
    return out


def pick_list(conn) -> list[dict]:
    """The boxes a post can be moved to: every box but Leave alone and hidden ones."""
    off = private_boxes(conn)
    return [{"id": b["id"], "path": b["path"], "count": b["count"]} for b in D.flat_boxes(conn) if b["id"] not in off]


def file_steps(conn, ids: list[int], box_id: int, how: str) -> list[dict]:
    steps = []
    for pid in ids:
        if D.add_to_box(conn, pid, box_id, how=how):
            steps.append({"op": "add", "post": pid, "box": box_id})
    return steps


def out_steps(conn, ids: list[int], box_id: int) -> list[dict]:
    steps = []
    for pid in ids:
        row = conn.execute("SELECT how FROM post_collections WHERE post_id = ? AND collection_id = ?",
                           (pid, box_id)).fetchone()
        if row is None:
            continue
        done = D.remove_from_box(conn, pid, box_id)
        steps.append({"op": "hide", "post": pid, "box": box_id} if done == "hidden" else
                     {"op": "remove", "post": pid, "box": box_id, "how": row[0]})
    return steps


def file_posts(conn, ids: list[int], box_id: int, *, label: str = "", how: str = "bulk") -> int | None:
    box = _check_target(conn, box_id)
    steps = file_steps(conn, ids, box_id, how)
    _recheck(ids, conn)
    return new_batch(conn, "file", label or f'Filed {len(steps)} into "{box["name"]}"', steps)


def make_box_and_file(conn, ids: list[int], name: str, type_: str) -> int | None:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("The new box needs a name.")
    if type_ not in TYPES:
        type_ = "none"
    found = N.same_box(conn, name)  # a box with this name is already there: file into it, make no second one
    if found:
        _check_target(conn, found["id"])
        steps = file_steps(conn, ids, found["id"], "bulk")
        _recheck(ids, conn)
        return new_batch(conn, "file", f'Filed {len(steps)} into "{found["path"]}" (that box was already there)', steps)
    box_id = D.create_box(conn, name, type_)
    steps = [{"op": "create_box", "box": box_id}]
    steps += file_steps(conn, ids, box_id, "bulk")
    _recheck(ids, conn)
    return new_batch(conn, "file", f'Made "{name}" and filed {len(steps) - 1}', steps)


def _source_boxes(conn, here: int, but: int = 0) -> list[int]:
    """`here` and the boxes inside it: a box page shows the posts of all of them. Leave alone and hidden boxes
    inside it keep their posts."""
    off = private_boxes(conn)
    return [here] + [b for b in D.descendant_ids(conn, here) if b not in (here, but) and b not in off]


def what_text(conn, ids: list[int]) -> str:
    if len(ids) == 1:
        post = D.get_post(conn, ids[0])
        return f"@{post['author']}" if post and post["author"] else "1 post"
    return f"{len(ids):,} posts"


def move_posts(conn, ids: list[int], from_box: int, to_box: int) -> int | None:
    """Out of `from_box` (and the boxes inside it) and into `to_box`, as one change. Posts that are only in a
    Leave alone or hidden box inside `from_box` stay where they are."""
    box = _check_target(conn, to_box)
    source = D.get_collection(conn, from_box)
    if source is None:
        raise ValueError("That box doesn't exist any more.")
    if from_box not in private_boxes(conn):
        off = only_private(conn, ids)
        ids = [i for i in ids if i not in off]
    steps = file_steps(conn, ids, to_box, "bulk")
    if from_box != to_box:
        for b in _source_boxes(conn, from_box, but=to_box):
            steps += out_steps(conn, ids, b)
    _recheck(ids, conn)
    return new_batch(conn, "move", f'Moved {what_text(conn, ids)} from "{source["name"]}" to "{box["name"]}"', steps)


def add_posts(conn, ids: list[int], to_box: int) -> int | None:
    """Into `to_box`, and still in the boxes they were in. Posts that are only in Leave alone or hidden boxes are
    left out."""
    box = _check_target(conn, to_box)
    off = only_private(conn, ids)
    ids = [i for i in ids if i not in off]
    steps = file_steps(conn, ids, to_box, "bulk")
    _recheck(ids, conn)
    return new_batch(conn, "file", f'Put {what_text(conn, [s["post"] for s in steps])} in "{box["name"]}"', steps)


def take_out_posts(conn, ids: list[int], box_id: int) -> int | None:
    """Out of the box and the boxes inside it."""
    box = D.get_collection(conn, box_id)
    if box is None:
        raise ValueError("That box doesn't exist any more.")
    steps = [s for b in _source_boxes(conn, box_id) for s in out_steps(conn, ids, b)]
    _recheck(ids, conn)
    return new_batch(conn, "take_out", f'Took {what_text(conn, sorted({s["post"] for s in steps}))} out of "{box["name"]}"',
                     steps)


def tag_posts(conn, ids: list[int], tag: str) -> int | None:
    tag = " ".join((tag or "").split()).strip(",# ")
    if not tag:
        raise ValueError("Type a tag first.")
    steps = []
    for pid in ids:
        card = get_card(conn, pid)
        have = [t.strip() for t in card["tags"].split(",") if t.strip()]
        if tag.casefold() in {t.casefold() for t in have}:
            continue
        save_card(conn, pid, tags=", ".join(have + [tag]))
        steps.append({"op": "tags", "post": pid, "before": card["tags"]})
    return new_batch(conn, "tag", f'Tagged {len(steps)} "{tag}"', steps)


# -- auto-filing -------------------------------------------------------------------------------------------
def auto_on(data_dir) -> bool:
    return bool(ST.load(data_dir).get("auto_file", True))


def _auto_batch(conn) -> int:
    """All auto-filing of one day goes into one batch ("Undo all from the last run")."""
    day = time.strftime("%Y-%m-%d")
    row = conn.execute("SELECT id FROM batches WHERE kind = 'auto' AND label = ? AND undone_at IS NULL",
                       (f"Auto-filed {day}",)).fetchone()
    if row:
        return row[0]
    with conn:
        return conn.execute("INSERT INTO batches (kind, label, at, detail) VALUES ('auto', ?, ?, '[]')",
                            (f"Auto-filed {day}", int(time.time()))).lastrowid


def record_auto(conn, pid: int, box_id: int) -> None:
    """A post filed by itself (here or by a box set to auto_file in box_setup.json): mark it and keep it undoable."""
    with conn:
        conn.execute("UPDATE post_collections SET how = 'auto' WHERE post_id = ? AND collection_id = ?", (pid, box_id))
    _append(conn, _auto_batch(conn), [{"op": "add", "post": pid, "box": box_id}])


def auto_file_after_read(conn: sqlite3.Connection, pid: int, data_dir) -> dict | None:
    """Just read, still in To sort, Claude named one of your boxes, that box is for what the post was read as, and
    nothing about the post needs a look: file it. Returns the box, or None."""
    if not auto_on(data_dir):
        return None
    if conn.execute("SELECT 1 FROM post_collections WHERE post_id = ?", (pid,)).fetchone():
        return None
    if conn.execute("SELECT 1 FROM merges WHERE post_id = ?", (pid,)).fetchone():
        return None
    a = conn.execute("SELECT suggested_type, suggested_box FROM analysis WHERE post_id = ? AND status = 'done'",
                     (pid,)).fetchone()
    if not a or not a["suggested_box"] or a["suggested_type"] in ("", "none"):
        return None
    if conn.execute("SELECT 1 FROM flags WHERE post_id = ? AND status = 'open'", (pid,)).fetchone():
        return None
    box = next((b for b in D.flat_boxes(conn) if b["path"] == a["suggested_box"]), None)
    if box is None or box["id"] in D.left_alone_boxes(conn) or D.effective_type(conn, box["id"]) != a["suggested_type"]:
        return None
    if was_taken_out(conn, pid, box["id"]):
        return None
    if _you_file_elsewhere(conn, pid, box["id"]):
        return None  # your filing says another box: it waits in To sort with your box as Yes
    if D.add_to_box(conn, pid, box["id"], how="auto"):
        _append(conn, _auto_batch(conn), [{"op": "add", "post": pid, "box": box["id"]}])
        return box
    return None


def _you_file_elsewhere(conn, pid: int, box_id: int) -> bool:
    """Most posts you filed by this post's author are in another box."""
    from . import learning as LR
    hit = LR.suggest(conn, pid)["box"]
    return hit is not None and hit != box_id


def was_taken_out(conn, pid: int, box_id: int) -> bool:
    """You took this post out of this box before: nothing automatic puts it back."""
    return conn.execute("SELECT 1 FROM hidden_memberships WHERE post_id = ? AND collection_id = ?",
                        (pid, box_id)).fetchone() is not None


def auto_filed(conn: sqlite3.Connection, limit: int = 60) -> tuple[int, list[dict], dict | None]:
    """(how many posts sit where auto-filing put them, the newest ones, the newest auto batch)."""
    total = conn.execute("SELECT COUNT(*) FROM post_collections WHERE how = 'auto'").fetchone()[0]
    rows = [dict(r) for r in conn.execute(
        """SELECT p.id, p.shortcode, p.author, c.id AS box_id, c.name AS box, pc.added_at
           FROM post_collections pc JOIN posts p ON p.id = pc.post_id JOIN collections c ON c.id = pc.collection_id
           WHERE pc.how = 'auto' ORDER BY pc.added_at DESC LIMIT ?""", (limit,))]
    last = conn.execute("SELECT * FROM batches WHERE kind = 'auto' AND undone_at IS NULL AND detail != '[]' "
                        "ORDER BY at DESC LIMIT 1").fetchone()
    return total, rows, dict(last) if last else None


def undo_one(conn, pid: int, box_id: int) -> None:
    """Undo one auto-filing: back to To sort (if it is in no other box)."""
    row = conn.execute("SELECT how FROM post_collections WHERE post_id = ? AND collection_id = ?", (pid, box_id)).fetchone()
    if row and row[0] == "auto":
        D.remove_from_box(conn, pid, box_id)  # remembered: auto-filing won't put it back
    _recheck({pid}, conn)


# -- To sort, in groups ------------------------------------------------------------------------------------
name_key = N.name_key  # kept here: group keys use it


def inbox_groups(conn: sqlite3.Connection) -> list[dict]:
    """The To sort pile, grouped: an existing box Claude named, else a new box it proposed, else what it was read
    as; then posts not read yet and posts nothing could be said about. Biggest group first."""
    inbox = [p["id"] for p in D.list_posts(conn, None)]
    if not inbox:
        return []
    alone = D.left_alone_boxes(conn)
    boxes = {b["path"]: b for b in D.flat_boxes(conn) if b["id"] not in alone}
    same = N.matcher(conn)  # a proposed name that is already a box goes to that box
    rows = {r["post_id"]: r for r in conn.execute(
        "SELECT post_id, status, suggested_type, suggested_box, new_box_name FROM analysis")}
    gone = {r[0] for r in conn.execute("SELECT id FROM posts WHERE gone = 1")}
    groups: dict[str, dict] = {}

    def put(key, **kw):
        g = groups.setdefault(key, {"key": key, "ids": [], **kw})
        return g

    names: dict[str, Counter] = {}
    from . import learning as LR
    learned = LR.Learned(conn)
    by_id = {b["id"]: b for b in boxes.values()}
    hidden = D.hidden_boxes(conn)
    allowed = {i for i in by_id if i not in hidden}
    authors = {r[0]: r[1] for r in conn.execute("SELECT id, author FROM posts")}
    for pid in inbox:
        a = rows.get(pid)
        mine = learned.author_box(authors.get(pid, ""), allowed) if a is not None and a["status"] == "done" else None
        if pid in gone:
            put("gone", kind="gone", title="No longer on Instagram")["ids"].append(pid)
        elif a is None or a["status"] != "done":
            put("unread", kind="unread", title="Not read yet")["ids"].append(pid)
        elif mine:  # your own filing wins over the AI: most posts by this author went to this box
            b = by_id[mine[0]]
            put(f"box:{b['id']}", kind="box", title=f"Put in {b['path']}", box_id=b["id"])["ids"].append(pid)
        elif a["suggested_box"] and a["suggested_box"] in boxes:
            b = boxes[a["suggested_box"]]
            put(f"box:{b['id']}", kind="box", title=f"Put in {b['path']}", box_id=b["id"])["ids"].append(pid)
        elif a["new_box_name"].strip() and (b := same(a["new_box_name"])):
            put(f"box:{b['id']}", kind="box", title=f"Put in {b['path']}", box_id=b["id"])["ids"].append(pid)
        elif a["new_box_name"].strip():
            k = N.concept_key(a["new_box_name"])  # "Libri", "Books" and "bøker" are one group
            g = put(f"new:{k}", kind="new", types=Counter())
            g["ids"].append(pid)
            g["types"][a["suggested_type"] if a["suggested_type"] in TYPES else "none"] += 1
            names.setdefault(k, Counter())[a["new_box_name"].strip()] += 1
        elif a["suggested_type"] not in ("", "none") and a["suggested_type"] in TYPES and \
                (b := same(TYPES[a["suggested_type"]].label)):
            put(f"box:{b['id']}", kind="box", title=f"Put in {b['path']}", box_id=b["id"])["ids"].append(pid)
        elif a["suggested_type"] not in ("", "none") and a["suggested_type"] in TYPES:
            t = a["suggested_type"]
            put(f"type:{t}", kind="type", title=f"No box yet: make \"{TYPES[t].label}\"?", type=t,
                new_name=TYPES[t].label)["ids"].append(pid)
        else:
            put("none", kind="none", title="No idea")["ids"].append(pid)
    for k, c in names.items():
        g = groups[f"new:{k}"]
        if len(g["ids"]) < NEW_BOX_MIN:  # an idea for one or two posts: no box of its own, pick one by hand
            groups.pop(f"new:{k}")
            put("few", kind="none", title=f"Ideas for under {NEW_BOX_MIN} posts each: pick a box")["ids"].extend(g["ids"])
            continue
        g["new_name"] = c.most_common(1)[0][0]
        g["title"] = f'New box "{g["new_name"]}"'
        g["type"] = g.pop("types").most_common(1)[0][0]
    order = {"box": 0, "new": 1, "type": 2, "none": 3, "unread": 4, "gone": 5}
    out = sorted(groups.values(), key=lambda g: (order[g["kind"]] >= 3, -len(g["ids"]), order[g["kind"]]))
    for g in out:
        g["count"] = len(g["ids"])
    return out


def group_by_key(conn, key: str) -> dict | None:
    return next((g for g in inbox_groups(conn) if g["key"] == key), None)
