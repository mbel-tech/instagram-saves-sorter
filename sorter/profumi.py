"""The Profumi box: perfume posts, inside your Shopping box.

ensure_box() makes "Profumi" once, inside the top box whose type is Shopping (the one with the most posts, if
there are several). If there is no Shopping box yet it makes nothing. A Profumi box you later rename, move or
delete is not made again.

file_one() files a post just after it is read, and backfill() files posts that were already read. Both use
only what the app already saved (Claude's summary, tags and card fields, the products it listed, and the
caption, transcript and on-screen text kept from the read), so they make no Claude call and no Instagram request:
- only posts read as Shopping, or already in a Shopping box, are looked at (perfume DIY or a perfume museum
  stays where it is);
- a post you took out of Profumi is never put back;
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- a post stays in the boxes it is already in; Profumi is added next to them.
Each post it files goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import json
import re
import sqlite3

from . import db as D

BOX_NAME = "Profumi"
MADE_MARK = "profumi:made"

# Words that mean perfume in English, Italian, French and Norwegian. Candles and room scents are not perfume.
PERFUME = re.compile(
    r"\b(?:perfumes?|perfumery|parfums?|parfym(?:er)?|profum(?:o|i|eria|erie)|fragrances?|fragranz[ae]|"
    r"colognes?|eau de (?:parfum|toilette|cologne)|edp|edt|extrait de parfum|niche (?:scents?|fragrances?)|"
    r"scent of the day|signature scents?)\b", re.IGNORECASE)
NOT_PERFUME = re.compile(r"\b(?:candles?|candele|diffusers?|room (?:spray|scent)|incense|home fragrances?|"
                         r"profumatori?|car (?:scent|fragrance))\b", re.IGNORECASE)


def _shopping_parent(conn: sqlite3.Connection) -> int | None:
    alone = D.left_alone_boxes(conn)
    tops = [r[0] for r in conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND type = 'shopping' "
                                       "ORDER BY id") if r[0] not in alone]
    if not tops:
        return None
    size = lambda cid: len(D.posts_in_boxes(conn, D.descendant_ids(conn, cid)))
    return max(tops, key=lambda cid: (size(cid), -cid))


def profumi_box(conn: sqlite3.Connection) -> int | None:
    """The Profumi box inside a Shopping box, if it exists and is not left alone or hidden."""
    for r in conn.execute("SELECT id, parent_id FROM collections WHERE name = ? COLLATE NOCASE ORDER BY id",
                          (BOX_NAME,)).fetchall():
        if r[0] in D.left_alone_boxes(conn):  # hidden boxes are left alone too
            continue
        if r[1] is not None and D.effective_type(conn, r[0]) == "shopping":
            return r[0]
    return None


def ensure_box(conn: sqlite3.Connection) -> int | None:
    """Make Profumi inside the Shopping box, once. Returns its id, or None."""
    conn.execute("CREATE TABLE IF NOT EXISTS setup_made (name TEXT PRIMARY KEY)")
    have = profumi_box(conn)
    if have is not None:
        return have
    if conn.execute("SELECT 1 FROM setup_made WHERE name = ?", (MADE_MARK,)).fetchone():
        return None  # made before, then renamed, moved or deleted by you: not made again
    parent = _shopping_parent(conn)
    if parent is None:
        return None  # no Shopping box yet: try again next start
    cid = D.create_subbox(conn, parent, BOX_NAME)
    D.set_collection_type(conn, cid, "shopping")
    with conn:
        conn.execute("INSERT OR IGNORE INTO setup_made (name) VALUES (?)", (MADE_MARK,))
    return cid


def _texts(conn: sqlite3.Connection, pid: int) -> tuple[list[str], list[str], list[str]]:
    """(Claude's own words), (its product names and looks), (strangers' words: caption, transcript, screen)."""
    own, prods, other = [], [], []
    row = conn.execute("SELECT summary, tags, fields, transcript, screen_text FROM cards WHERE post_id = ?",
                       (pid,)).fetchone()
    if row:
        try:
            fields = json.loads(row["fields"] or "{}")
        except ValueError:
            fields = {}
        own += [row["summary"] or "", row["tags"] or ""] + [str(v) for k, v in fields.items() if k != "status"]
        other += [row["transcript"] or "", row["screen_text"] or ""]
    from . import products as PR
    prods = [f"{p['name']} {p['looks_like']}" for p in PR.for_post(conn, pid)]
    try:
        raw = conn.execute("SELECT caption FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    except sqlite3.OperationalError:  # no post has been read with a caption yet
        raw = None
    if raw:
        other.append(raw[0] or "")
    return own, prods, other


def _is_perfume_text(t: str) -> bool:
    return bool(PERFUME.search(t or "")) and not NOT_PERFUME.search(t or "")


def is_perfume_post(conn: sqlite3.Connection, pid: int) -> bool:
    """True when what the app saved says the post is about perfume."""
    own, prods, other = _texts(conn, pid)
    if prods:  # a gift guide with one perfume among ten things is not a perfume post
        return sum(_is_perfume_text(p) for p in prods) * 2 >= len(prods)
    if any(_is_perfume_text(t) for t in own):
        return True
    # Strangers' words count only when Claude's own words don't say what it is (no summary yet).
    return not (own and own[0].strip()) and any(_is_perfume_text(t) for t in other)


def _is_shopping(conn: sqlite3.Connection, pid: int) -> bool:
    a = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
    if a and a[0] == "shopping":
        return True
    return any(D.effective_type(conn, cid) == "shopping" for (cid,) in
               conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,)).fetchall())


def _skip_sets(conn: sqlite3.Connection, box: int) -> tuple[set, set]:
    """(posts never looked at: in a Leave alone or hidden box), (posts already in Profumi or its sub-boxes)."""
    alone_boxes = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    pcs = conn.execute("SELECT post_id, collection_id FROM post_collections").fetchall()
    skip = {r[0] for r in pcs if r[1] in alone_boxes}
    tree = set(D.descendant_ids(conn, box))
    inside = {r[0] for r in pcs if r[1] in tree}
    return skip, inside


def _file(conn: sqlite3.Connection, pid: int, box: int) -> bool:
    from .bulk import record_auto, was_taken_out
    if was_taken_out(conn, pid, box) or not _is_shopping(conn, pid) or not is_perfume_post(conn, pid):
        return False
    if D.add_to_box(conn, pid, box, how="auto"):
        record_auto(conn, pid, box)
        return True
    return False


def file_one(conn: sqlite3.Connection, pid: int) -> bool:
    """Just read: put the post in Profumi too when it is about perfume. Returns True when it was added."""
    box = profumi_box(conn)
    if box is None:
        return False
    skip, inside = _skip_sets(conn, box)
    if pid in skip or pid in inside:
        return False
    return _file(conn, pid, box)


def backfill(conn: sqlite3.Connection) -> int:
    """File every already-read perfume post into Profumi. Returns how many posts it added."""
    box = profumi_box(conn)
    if box is None:
        return 0
    skip, inside = _skip_sets(conn, box)
    merged = {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    n = 0
    for (pid,) in conn.execute("SELECT post_id FROM analysis WHERE status = 'done' ORDER BY post_id").fetchall():
        if pid in skip or pid in inside or pid in merged:
            continue
        if _file(conn, pid, box):
            n += 1
    return n
