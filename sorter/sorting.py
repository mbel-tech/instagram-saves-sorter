"""The easier To sort page: Ignore, Big wins, a page of 12 posts for one box, and a focus card for the hard ones.

Everything here works on the To sort pile as `bulk.inbox_groups` sees it, so Leave alone and hidden boxes are never
offered (inbox_groups and `target_boxes` leave them out) and posts inside boxes are never queued.

Ignore is the app's existing "let go" mark: the post leaves To sort without a box and nothing is deleted. It is one
batch, so Recent changes can undo it ({"op": "mark", "post", "mark": "let_go", "before"?} -> mark removed, or an earlier "kept" mark put back).

A skipped or left-out post stays out of the pages until the person presses "Show the skipped ones again" (or
ignores them): it never loops back by itself, and it never leaves To sort.
"""
from __future__ import annotations

import json
import sqlite3
import time

from . import bulk as BK
from . import db as D
from . import learning as LR
from . import names as N

SIZE = 12  # posts at a time until the person picks their own number
MAX_SIZE = 100
HARD_KINDS = ("type", "new", "none")


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS sort_skips (post_id INTEGER PRIMARY KEY, at INTEGER NOT NULL)")


# -- how many posts at a time --------------------------------------------------------------------------------
def get_size(conn: sqlite3.Connection) -> int:
    row = D.get_state(conn, "sort_size")
    try:
        return min(MAX_SIZE, max(1, int(row["value"]))) if row else SIZE
    except ValueError:
        return SIZE


def set_size(conn: sqlite3.Connection, value) -> int:
    """Remember the person's number (1 to 100). Anything that is not a number keeps the old one."""
    try:
        n = min(MAX_SIZE, max(1, int(str(value).strip())))
    except ValueError:
        return get_size(conn)
    D.set_state(conn, "sort_size", str(n))
    return n


# -- Ignore --------------------------------------------------------------------------------------------------
def ignore_posts(conn: sqlite3.Connection, ids: list[int]) -> int | None:
    """Ignore the posts that are still in To sort. Returns the batch id, or None when nothing changed."""
    inbox = {p["id"] for p in D.list_posts(conn, None)}
    steps = []
    with conn:
        for pid in dict.fromkeys(ids):
            if pid not in inbox:
                continue
            before = conn.execute("SELECT mark, at FROM post_marks WHERE post_id = ?", (pid,)).fetchone()
            conn.execute("INSERT OR REPLACE INTO post_marks (post_id, mark, at) VALUES (?, 'let_go', ?)",
                         (pid, int(time.time())))
            step = {"op": "mark", "post": pid, "mark": "let_go"}
            if before is not None:
                step["before"], step["before_at"] = before[0], before[1]
            steps.append(step)
    return BK.new_batch(conn, "ignore", f"Ignored {len(steps)}", steps)


# -- changes queued on the To sort page ---------------------------------------------------------------------
TO_SORT = ("file", "ignore", "new", "same", "skip")  # queued changes to posts in To sort


def _apply_one(conn: sqlite3.Connection, item: dict, inbox: "set[int] | None") -> str:
    """One queued change, as its own batch. inbox: the posts in To sort now (None when the change isn't about To
    sort). Returns what it did; raises ValueError when it can't be done."""
    do = item.get("do")
    if do == "undo_one":
        pid, box = int(item["post_id"]), int(item["box_id"])
        if conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ? AND how = 'auto'",
                        (pid, box)).fetchone() is None:
            raise ValueError("That post was already taken back.")
        BK.undo_one(conn, pid, box)
        return "Took back 1 auto-filed post"
    if do == "undo_run":
        row = conn.execute("SELECT id, label FROM batches WHERE id = ? AND kind = 'auto'",
                           (int(item["batch_id"]),)).fetchone()
        if row is None:
            raise ValueError("No such auto-filing run.")
        BK.undo(conn, row["id"])
        return f"Undid {row['label']}"
    if do in ("flag", "flags_ignore"):
        from . import checks as CK
        return CK.apply_queued(conn, item)
    if do in ("name_use", "name_decline"):
        from . import tidy as TD
        return TD.apply_queued(conn, item)
    if do not in TO_SORT:
        raise ValueError("Unknown change.")
    # Only the posts the person saw when they pressed, and only those still in To sort: never a post that joined
    # the group since, and never one that is in a box by now (a Leave alone or hidden one included).
    ids = [i for i in dict.fromkeys(int(x) for x in item["ids"]) if i in inbox]
    rest = [i for i in dict.fromkeys(int(x) for x in item.get("rest") or []) if i in inbox and i not in ids]
    if not ids and not rest:
        raise ValueError("None of these posts are in To sort any more.")
    said = _apply_ids(conn, do, item, ids) if ids else ""
    if rest:  # the posts clicked out on a Sort page
        said = ", ".join(x for x in (said, _apply_ids(conn, "ignore" if item.get("rest_do") == "ignore" else "skip",
                                                      item, rest).lower()) if x)
    return said


def _apply_ids(conn: sqlite3.Connection, do: str, item: dict, ids: list[int]) -> str:
    if do == "skip":
        skip(conn, ids)
        return f"Skipped {len(ids)}"
    if do == "ignore":
        ignore_posts(conn, ids)
        return f"Ignored {len(ids)}"
    if do == "new":
        batch = BK.make_box_and_file(conn, ids, str(item.get("name") or ""), str(item.get("type") or "none"))
    else:
        box = next((b for b in target_boxes(conn) if b["id"] == int(item["box_id"])), None)
        if box is None:
            raise ValueError("That box is gone, or marked Leave alone or hidden.")
        label = ""
        if do == "same":
            name = str(item.get("name") or "")
            N.remember(conn, name, box["id"])
            label = f'"{name}" is the same as "{box["path"].split(" > ")[-1]}": filed {len(ids)}'
        by_hand = item.get("how") == "hand"  # one card, looked at: counts as filed by hand, as it does without a queue
        batch = BK.file_posts(conn, ids, box["id"], how="hand" if by_hand else "bulk",
                              label=label or (f'Filed into "{box["path"].split(" > ")[-1]}"' if by_hand else ""))
    return conn.execute("SELECT label FROM batches WHERE id = ?", (batch,)).fetchone()[0]


def apply_queue(conn: sqlite3.Connection, items: list[dict]) -> dict:
    """Do the queued changes in the order they were pressed. One that can't be done never stops the others."""
    done, problems = [], []
    inbox: set[int] | None = None
    for item in items:
        if inbox is None and item.get("do") in TO_SORT:
            inbox = {p["id"] for p in D.list_posts(conn, None)}
        try:
            done.append(_apply_one(conn, item, inbox))
            if item["do"] in ("file", "ignore", "new", "same"):
                inbox -= {int(x) for x in item["ids"]}
                if item.get("rest_do") == "ignore":
                    inbox -= {int(x) for x in item.get("rest") or []}
            elif item["do"] != "skip":
                inbox = None  # an undo or an answer on Needs a look can change what is in To sort
        except KeyError:
            problems.append(f"{item.get('label') or 'A change'}: something was missing from it.")
        except (ValueError, TypeError) as e:
            problems.append(f"{item.get('label') or 'A change'}: {e}")
    return {"done": done, "problems": problems}


# -- skips and queues ----------------------------------------------------------------------------------------
def skip(conn: sqlite3.Connection, ids: list[int]) -> None:
    ensure_table(conn)
    now = time.time_ns()
    with conn:
        for i, pid in enumerate(ids):
            conn.execute("INSERT OR REPLACE INTO sort_skips (post_id, at) VALUES (?, ?)", (pid, now + i))


def _skipped_at(conn) -> dict[int, int]:
    ensure_table(conn)
    return dict(conn.execute("SELECT post_id, at FROM sort_skips").fetchall())


def _box_groups(conn) -> list[dict]:
    return [g for g in BK.inbox_groups(conn) if g["kind"] == "box"]


def _ids_of(conn, what: str) -> list[int]:
    """what: "box" (posts the AI put in an existing box), "hard" (no existing box), "all" (both, in To sort order)."""
    kinds = {"box": ("box",), "all": ("box",) + HARD_KINDS}.get(what, HARD_KINDS)
    return [i for g in BK.inbox_groups(conn) if g["kind"] in kinds for i in g["ids"]]


def big_wins(conn: sqlite3.Connection, n: int = 3) -> list[dict]:
    """The n biggest groups the AI put in an existing box."""
    return _box_groups(conn)[:n]


def page(conn: sqlite3.Connection, key: str = "", size: int | None = None,
         exclude: "set[int] | frozenset[int]" = frozenset()) -> dict | None:
    """The next page of posts for one box: the group named by key while it has posts left, else the biggest one.
    Skipped posts stay out until the person asks for them again, so a page never loops through the same posts.
    exclude: posts queued in the browser and not applied yet. None when nothing is left to show."""
    size = size or get_size(conn)
    skipped = _skipped_at(conn)
    groups = []
    for g in _box_groups(conn):
        left = [i for i in g["ids"] if i not in skipped and i not in exclude]
        if left:
            groups.append({**g, "ids": left, "count": len(left)})
    if not groups:
        return None
    group = next((g for g in groups if g["key"] == key), groups[0])
    ids = group["ids"]
    return {"group": group, "ids": ids[:size], "page": 1, "pages": -(-len(ids) // size), "size": size}


def hard_queue(conn: sqlite3.Connection, what: str = "hard") -> list[int]:
    """The one-at-a-time queue, minus the ones skipped. "hard": posts read by the AI but with no existing box named
    (a type with no box, a new box idea, or no idea). "all": every read post in To sort."""
    skipped = _skipped_at(conn)
    return [i for i in _ids_of(conn, what) if i not in skipped]


def skipped(conn: sqlite3.Connection, what: str) -> list[int]:
    """Skipped posts still in To sort, oldest skip first. what: "box" (Sort page), "hard" or "all" (one at a time)."""
    at = _skipped_at(conn)
    return sorted((i for i in _ids_of(conn, what) if i in at), key=lambda i: at[i])


def unskip(conn: sqlite3.Connection, what: str) -> None:
    ids = skipped(conn, what)
    with conn:
        conn.executemany("DELETE FROM sort_skips WHERE post_id = ?", [(i,) for i in ids])


# -- what a card offers --------------------------------------------------------------------------------------
def target_boxes(conn: sqlite3.Connection) -> list[dict]:
    """Every box a post can be filed into from here: never a hidden or Leave alone box."""
    alone = D.left_alone_boxes(conn)
    return [b for b in D.flat_boxes(conn) if b["id"] not in alone]


def recent_boxes(conn: sqlite3.Connection, n: int = 6) -> list[int]:
    out: list[int] = []
    for (detail,) in conn.execute("SELECT detail FROM batches WHERE kind = 'file' AND undone_at IS NULL "
                                  "ORDER BY at DESC, id DESC LIMIT 20"):
        for s in reversed(json.loads(detail or "[]")):
            if s.get("op") == "add" and s.get("box") not in out:
                out.append(s["box"])
        if len(out) >= n:
            break
    return out[:n]


def choices(conn: sqlite3.Connection, pid: int, n_chips: int = 3, learned: "LR.Learned | None" = None) -> dict:
    """The big Yes box (the AI's box, else the biggest box of its type) and up to 3 other existing boxes."""
    boxes = target_boxes(conn)
    by_id = {b["id"]: b for b in boxes}
    a = conn.execute("SELECT suggested_type, suggested_box FROM analysis WHERE post_id = ? AND status = 'done'",
                     (pid,)).fetchone()
    stype, sbox = (a["suggested_type"] or "", a["suggested_box"] or "") if a else ("", "")
    typed = []
    if stype not in ("", "none"):
        typed = sorted((b for b in boxes if D.effective_type(conn, b["id"]) == stype),
                       key=lambda b: (-b["count"], b["depth"], b["path"]))
    ai_yes = next((b for b in boxes if sbox and b["path"] == sbox), None) or (typed[0] if typed else None)
    # Your own filing wins: most posts you filed by this author went to one box.
    learned = LR.suggest(conn, pid, learned=learned, allowed=set(by_id))
    yes = by_id.get(learned["box"]) or ai_yes
    why = learned["why"] if learned["box"] in by_id else ""
    chips: list[dict] = []
    first = ([ai_yes] if ai_yes else []) + [by_id[i] for i in learned["tag_boxes"] if i in by_id]
    for b in first + typed + [by_id[i] for i in recent_boxes(conn) if i in by_id]:
        if (yes is None or b["id"] != yes["id"]) and b not in chips:
            chips.append(b)
    return {"yes": yes, "chips": chips[:n_chips], "why": why}
