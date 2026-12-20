"""The Videogames box: posts about a videogame (shown under Media on the phone).

backfill() files posts that were read before the Videogames box existed, and file_one() files a post just after
it is read. Both use only what the app already saved (Claude's suggested kind, summary, tags and card kind, and game store links
in the caption, transcript or on-screen text), so they make no Claude call and no Instagram request. The rules
are the same as for Podcasts (sorter/podcasts.py):
- a post already in Videogames or one of its sub-boxes stays where it is;
- a post you took out of Videogames is never put back;
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- a post stays in the boxes it is already in; Videogames is added next to them.
Each post it files goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import re
import sqlite3

from . import db as D
from .podcasts import _skip_sets, _texts

BOX_NAME = "Videogames"

# A store page of one game. Safe in any text, also a stranger's caption.
GAME_LINK = re.compile(
    r"(?:store\.steampowered\.com/app/|steamcommunity\.com/app/|store\.playstation\.com/[a-z-]+/(?:product|concept)/|"
    r"xbox\.com/[a-z-]+/games/store/|nintendo\.com/(?:[a-z-]+/)?store/products/|store\.epicgames\.com/[a-z-]+/p/|"
    r"gog\.com/(?:[a-z]{2}/)?game/|[a-z0-9-]+\.itch\.io/[a-z0-9-]+)", re.IGNORECASE)
# Only in Claude's own English words (summary, tags, the card's kind). "game" alone is left out: a football game,
# a board game or a game night is not a videogame.
GAME_WORD = re.compile(r"\b(?:video ?games?|videogioch\w*|videogiochi|indie games?|gaming|"
                       r"(?:pc|console|switch|playstation|xbox|steam|nintendo|mobile) games?)\b", re.IGNORECASE)
NOT_VIDEO = re.compile(r"\bboard ?games?\b|\bgioc\w* da tavolo\b|\bbrettspill\w*\b|\btabletop\b", re.IGNORECASE)


def is_game_post(conn: sqlite3.Connection, pid: int) -> bool:
    """True when what the app saved says the post is about a videogame."""
    row = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ?", (pid,)).fetchone()
    if row and row[0] == "games":  # read after the Videogames kind existed: Claude already said so
        return True
    own, every = _texts(conn, pid)
    if any(GAME_LINK.search(t) for t in every):
        return True
    if any(NOT_VIDEO.search(t) for t in own):
        return False
    return any(GAME_WORD.search(t) for t in own)


def games_box(conn: sqlite3.Connection) -> int | None:
    """The top box called Videogames, if it exists and is not left alone or hidden."""
    row = conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND name = ? COLLATE NOCASE "
                       "ORDER BY id LIMIT 1", (BOX_NAME,)).fetchone()
    if row is None or row[0] in D.left_alone_boxes(conn):  # hidden boxes are left alone too
        return None
    return row[0]


def _file(conn: sqlite3.Connection, pid: int, box: int) -> bool:
    from .bulk import record_auto, was_taken_out
    if was_taken_out(conn, pid, box) or not is_game_post(conn, pid):
        return False
    if D.add_to_box(conn, pid, box, how="auto"):
        record_auto(conn, pid, box)
        return True
    return False


def file_one(conn: sqlite3.Connection, pid: int) -> bool:
    """Just read: put the post in Videogames too when it is about a videogame. Returns True when it was added."""
    box = games_box(conn)
    if box is None:
        return False
    skip, inside = _skip_sets(conn, box)
    if pid in skip or pid in inside:
        return False
    return _file(conn, pid, box)


def backfill(conn: sqlite3.Connection) -> int:
    """File every already-read game post into Videogames. Returns how many posts it added."""
    box = games_box(conn)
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
