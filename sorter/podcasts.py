"""The Podcasts box: posts that share a podcast show or episode (shown under Media on the phone).

backfill() files posts that were read before the Podcasts box existed, and file_one() files a post just after
it is read. Both use only what the app already saved (Claude's summary, tags and card fields, and podcast
links in the caption, transcript or on-screen text), so they make no Claude call and no Instagram request:
- a post already in Podcasts or one of its sub-boxes stays where it is;
- a post you took out of Podcasts is never put back;
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- a post stays in the boxes it is already in; Podcasts is added next to them.
Each post it files goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import json
import re
import sqlite3

from . import db as D

BOX_NAME = "Podcasts"

# A link to a show or an episode on a podcast app. Safe in any text, also a stranger's caption.
PODCAST_LINK = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:show|episode)/|podcasts\.apple\.com/|overcast\.fm/\+|"
    r"pca\.st/|pocketcasts\.com/podcast|castbox\.fm/(?:channel|episode)|podcasts\.google\.com/|"
    r"music\.amazon\.[a-z.]+/podcasts/|music\.youtube\.com/podcast)", re.IGNORECASE)
# "podcast" in Claude's own words (summary, tags, the card's kind). Not in strangers' captions, where
# "listen to my podcast" can sit under any reel.
PODCAST_WORD = re.compile(r"\bpodcasts?\b", re.IGNORECASE)


def _texts(conn: sqlite3.Connection, pid: int) -> tuple[list[str], list[str]]:
    """(Claude's own words: summary, tags, kind), (every saved text, for links)."""
    own, every = [], []
    row = conn.execute("SELECT summary, tags, fields, transcript, screen_text FROM cards WHERE post_id = ?",
                       (pid,)).fetchone()
    if row:
        try:
            fields = json.loads(row["fields"] or "{}")
        except ValueError:
            fields = {}
        own += [row["summary"] or "", row["tags"] or "", str(fields.get("kind") or "")]
        every += [str(v) for v in fields.values()] + [row["transcript"] or "", row["screen_text"] or ""]
    try:
        raw = conn.execute("SELECT caption FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    except sqlite3.OperationalError:  # no post has been read with a caption yet
        raw = None
    if raw:
        every.append(raw[0] or "")
    return own, every + own


def is_podcast_post(conn: sqlite3.Connection, pid: int) -> bool:
    """True when what the app saved says the post shares a podcast."""
    own, every = _texts(conn, pid)
    return any(PODCAST_WORD.search(t) for t in own) or any(PODCAST_LINK.search(t) for t in every)


def podcasts_box(conn: sqlite3.Connection) -> int | None:
    """The top box called Podcasts, if it exists and is not left alone or hidden."""
    row = conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND name = ? COLLATE NOCASE "
                       "ORDER BY id LIMIT 1", (BOX_NAME,)).fetchone()
    if row is None or row[0] in D.left_alone_boxes(conn):  # hidden boxes are left alone too
        return None
    return row[0]


def _skip_sets(conn: sqlite3.Connection, box: int) -> tuple[set, set]:
    """(posts never looked at: in a Leave alone or hidden box), (posts already in Podcasts or its sub-boxes)."""
    alone_boxes = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    pcs = conn.execute("SELECT post_id, collection_id FROM post_collections").fetchall()
    skip = {r[0] for r in pcs if r[1] in alone_boxes}
    tree = set(D.descendant_ids(conn, box))
    inside = {r[0] for r in pcs if r[1] in tree}
    return skip, inside


def _file(conn: sqlite3.Connection, pid: int, box: int) -> bool:
    from .bulk import record_auto, was_taken_out
    if was_taken_out(conn, pid, box) or not is_podcast_post(conn, pid):
        return False
    if D.add_to_box(conn, pid, box, how="auto"):
        record_auto(conn, pid, box)
        return True
    return False


def file_one(conn: sqlite3.Connection, pid: int) -> bool:
    """Just read: put the post in Podcasts too when it shares a podcast. Returns True when it was added."""
    box = podcasts_box(conn)
    if box is None:
        return False
    skip, inside = _skip_sets(conn, box)
    if pid in skip or pid in inside:
        return False
    return _file(conn, pid, box)


def backfill(conn: sqlite3.Connection) -> int:
    """File every already-read podcast post into Podcasts. Returns how many posts it added."""
    box = podcasts_box(conn)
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
