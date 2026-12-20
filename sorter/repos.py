"""The Repos box: posts about a code repository.

backfill() files posts that were read before the Repos box existed. It uses only what the app already
saved (the card's fields, on-screen text and transcript, and the caption kept from the read), so it makes
no Claude call and no Instagram request. It runs when the app starts and is cheap to run again:
- a post you took out of Repos is never put back;
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- a post stays in the boxes it is already in; Repos is added next to them.
Each post it files goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import json
import re
import sqlite3

from . import db as D

BOX_NAME = "Repos"

# owner/name on a code host. "github.com/features" or "github.com/login" alone are not repos.
_HOSTS = r"(?:github\.com|gitlab\.com|codeberg\.org|bitbucket\.org|huggingface\.co|sr\.ht|git\.sr\.ht)"
_NOT_OWNERS = {"features", "login", "signup", "about", "pricing", "topics", "explore", "marketplace",
               "sponsors", "settings", "orgs", "search", "collections", "trending", "blog", "docs", "join"}
REPO_URL = re.compile(r"(?:https?://)?(?:www\.)?" + _HOSTS + r"/([A-Za-z0-9_.~-]+)/([A-Za-z0-9_.-]+)",
                      re.IGNORECASE)


def repo_links(text: str) -> list[str]:
    """Repository links in a piece of text, as host/owner/name."""
    out = []
    for m in REPO_URL.finditer(text or ""):
        owner, name = m.group(1), m.group(2).rstrip(".")
        if owner.casefold() in _NOT_OWNERS or not name:
            continue
        host = m.group(0).split("/", 3)[2] if "://" in m.group(0) else m.group(0).split("/", 1)[0]
        link = f"{host.lower().removeprefix('www.')}/{owner}/{name}"
        if link not in out:
            out.append(link)
    return out


def is_repo_post(conn: sqlite3.Connection, pid: int) -> bool:
    """True when what the app saved about the post says it is about a code repository."""
    row = conn.execute("SELECT fields, transcript, screen_text FROM cards WHERE post_id = ?", (pid,)).fetchone()
    texts = []
    if row:
        try:
            fields = json.loads(row["fields"] or "{}")
        except ValueError:
            fields = {}
        if str(fields.get("kind", "")).strip().casefold() in ("repo", "repository", "code repository"):
            return True
        texts += [str(v) for v in fields.values()] + [row["transcript"] or "", row["screen_text"] or ""]
    try:
        raw = conn.execute("SELECT caption FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    except sqlite3.OperationalError:  # no post has been read with a caption yet
        raw = None
    if raw:
        texts.append(raw[0] or "")
    return any(repo_links(t) for t in texts)


def repos_box(conn: sqlite3.Connection) -> int | None:
    """The top box called Repos, if it exists and is not left alone or hidden."""
    row = conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND name = ? COLLATE NOCASE "
                       "ORDER BY id LIMIT 1", (BOX_NAME,)).fetchone()
    if row is None or row[0] in D.left_alone_boxes(conn):  # hidden boxes are left alone too
        return None
    return row[0]


def backfill(conn: sqlite3.Connection) -> int:
    """File every already-read repo post into Repos. Returns how many posts it added."""
    box = repos_box(conn)
    if box is None:
        return 0
    from .bulk import record_auto, was_taken_out
    # Stricter than the AI reader: a post in any Leave alone or hidden box is skipped, even if it is
    # also in another box, so nothing here ever touches those boards.
    alone_boxes = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    alone = {r[0] for r in conn.execute("SELECT post_id, collection_id FROM post_collections") if r[1] in alone_boxes}
    inside = {r[0] for r in conn.execute("SELECT post_id FROM post_collections WHERE collection_id = ?", (box,))}
    candidates = [r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'done' ORDER BY post_id")]
    n = 0
    for pid in candidates:
        if pid in alone or pid in inside or was_taken_out(conn, pid, box):
            continue
        if not is_repo_post(conn, pid):
            continue
        if D.add_to_box(conn, pid, box, how="auto"):
            record_auto(conn, pid, box)
            n += 1
    return n
