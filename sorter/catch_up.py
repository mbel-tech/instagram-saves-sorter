"""Catch up old posts: re-read food and shopping posts that were read before recipes and product lists existed.

Posts read before the Food and recipes box (recipe type, ingredients, steps) or before shopping posts got one
entry per product never got those. This re-reads only the likely ones, from what the app already saved about
them (caption, hashtags, speech transcript, on-screen text): one text-only Claude request each, no Instagram
request and no download. It runs only when you press the button, which shows the count and cost first.

Posts in any Leave alone or hidden box are never touched, fields you typed are never overwritten, and each
post is caught up at most once (table catch_up_reads, made with ensure_table).
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
import time

from . import db as D
from . import extract as X
from . import tags as TG

FALLBACK_COST = 0.001  # dollars per request when the library has no Claude usage recorded yet

# Words that say a post is a recipe (not just food, so restaurant posts are not re-read): English, Italian,
# Norwegian, as the person saves in all three.
RECIPE_WORDS = re.compile(
    r"\b(recipes?|ingredients?|tbsp|tsp|tablespoons?|teaspoons?|preheat|ricett[ae]|ingredienti|cucchia(?:io|i|ino|ini)"
    r"|forno|impast[oa]|soffritto|oppskrift(?:er)?|ingredienser|spiseskje|teskje|stekeovn(?:en)?|ovnen)\b",
    re.IGNORECASE)


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS catch_up_reads (post_id INTEGER PRIMARY KEY, result TEXT NOT NULL, "
                 "at INTEGER NOT NULL)")


def _off_posts(conn) -> set[int]:
    """Posts in any Leave alone or hidden box, even if they are in another box too: never caught up."""
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    if not off:
        return set()
    return {pid for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections") if cid in off}


def _texts(conn, pid: int) -> dict:
    """What the app already saved about a post. Nothing here comes from a new download."""
    from .importer import export_meta
    card = conn.execute("SELECT fields, summary, transcript, screen_text FROM cards WHERE post_id = ?",
                        (pid,)).fetchone()
    try:
        raw = conn.execute("SELECT caption FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    except sqlite3.OperationalError:  # no post has been read with a caption yet
        raw = None
    meta = export_meta(conn, pid)
    fields = {}
    if card:
        try:
            fields = json.loads(card["fields"] or "{}")
        except ValueError:
            fields = {}
    return {"caption": (raw[0] if raw and raw[0] else "") or meta["caption"], "hashtags": meta["hashtags"],
            "partners": meta["partners"], "transcript": card["transcript"] if card else "",
            "screen_text": card["screen_text"] if card else "", "summary": card["summary"] if card else "",
            "fields": fields}


def looks_like_recipe(t: dict) -> bool:
    blob = " ".join([t["caption"], t["hashtags"], t["transcript"], t["screen_text"], t["summary"],
                     *(str(v) for v in t["fields"].values())])
    return bool(RECIPE_WORDS.search(blob))


def candidates(conn: sqlite3.Connection) -> list[int]:
    """Read posts that would gain from a second, text-only read: shopping posts with no product list, and posts
    that talk like a recipe but were not read as one."""
    from . import products as PR
    ensure_table(conn)
    done = {r[0] for r in conn.execute("SELECT post_id FROM catch_up_reads")}
    skip = done | _off_posts(conn) | {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    skip |= {r[0] for r in conn.execute("SELECT id FROM posts WHERE gone = 1")}
    rows = conn.execute("SELECT post_id, suggested_type FROM analysis WHERE status = 'done' "
                        "ORDER BY post_id").fetchall()
    with_products = set(PR.for_posts(conn, [r[0] for r in rows if r[1] in PR.PRODUCT_TYPES]))
    out = []
    for pid, stype in rows:
        if pid in skip:
            continue
        if stype in PR.PRODUCT_TYPES:
            if pid not in with_products:
                out.append(pid)
        elif stype != "recipes" and looks_like_recipe(_texts(conn, pid)):
            out.append(pid)
    return out


def cost_per_request(conn: sqlite3.Connection, prices: dict) -> float:
    """The library's own average Claude request so far (photo reads included, so it errs high)."""
    row = conn.execute("SELECT SUM(input_tokens), SUM(output_tokens), SUM(searches), SUM(requests) "
                       "FROM claude_usage").fetchone()
    inp, out, searches, n = (v or 0 for v in row)
    if not n:
        return FALLBACK_COST
    cost = inp / 1e6 * prices["price_input"] + out / 1e6 * prices["price_output"] + searches * prices["price_search"]
    return cost / n


def estimate(conn: sqlite3.Connection, prices: dict) -> dict:
    ids = candidates(conn)
    each = cost_per_request(conn, prices)
    return {"count": len(ids), "each": each, "cost": len(ids) * each}


def read_one(conn: sqlite3.Connection, pid: int, stages, lock=None, sleep=None) -> dict:
    """One text-only Claude request for one post, then filed like any read. {"ok", "error", "fatal"}."""
    from . import about as AB
    from . import pipeline as PL
    lock = lock or contextlib.nullcontext()
    with lock:
        post = D.get_post(conn, pid)
        if post is None or pid in _off_posts(conn):
            return {"ok": False, "error": "skipped", "fatal": False}
        t = _texts(conn, pid)
        boxes = [(b["path"], D.effective_type(conn, b["id"]), AB.label(AB.get_about(conn, b["id"])))
                 for b in D.flat_boxes(conn)]
        in_boxes, known = AB.paths_with_about(conn, pid), TG.vocabulary(conn)
    try:
        ex = X.extract_retrying(stages.extract, X.build_request(
            author=post["author"], caption=t["caption"], transcript=t["transcript"], screen_text=t["screen_text"],
            boxes=boxes, today=PL._post_date(post["saved_at"]), in_boxes=in_boxes, known_tags=known,
            hashtags=t["hashtags"], partners=t["partners"]), sleep=sleep)
    except X.ExtractError as e:
        fatal = isinstance(e, (X.SignInError, X.ClaudeUnavailable))
        if not fatal and not isinstance(e, X.RateLimited):
            _mark(conn, pid, "failed", lock)  # this post's own problem: don't pay for it again
        return {"ok": False, "error": str(e), "fatal": fatal}
    PL._apply(conn, pid, post, ex, comments=[], transcript=t["transcript"], screen=t["screen_text"], colours="",
              caption=t["caption"], lock=lock)
    _mark(conn, pid, ex.suggested_type, lock)
    return {"ok": True, "error": "", "fatal": False}


def _mark(conn, pid: int, result: str, lock) -> None:
    with lock:
        ensure_table(conn)
        with conn:
            conn.execute("INSERT OR REPLACE INTO catch_up_reads (post_id, result, at) VALUES (?, ?, ?)",
                         (pid, result, int(time.time())))


def run(conn: sqlite3.Connection, stages, *, workers: int = 4, should_stop=lambda: False, on_post=None,
        lock=None, sleep=None, ids: list[int] | None = None) -> dict:
    """Catch up every candidate, a few at a time. Stops on a Claude problem that would fail every post.
    Returns {"read", "recipes", "shopping", "failed", "stopped", "error"}."""
    from concurrent.futures import ThreadPoolExecutor
    lock = lock or threading.RLock()
    if ids is None:
        with lock:
            ids = candidates(conn)
    out = {"read": 0, "recipes": 0, "shopping": 0, "failed": 0, "stopped": "", "error": ""}
    halt = threading.Event()

    def one(pid):
        if halt.is_set() or should_stop():
            return
        r = read_one(conn, pid, stages, lock, sleep=sleep)
        with lock:
            if r["ok"]:
                out["read"] += 1
                stype = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ?", (pid,)).fetchone()
                if stype and stype[0] in ("recipes", "shopping"):
                    out[stype[0]] += 1
            elif r["error"] != "skipped":
                out["failed"] += 1
                out["error"] = r["error"]
                if r["fatal"]:
                    out["stopped"] = "fatal"
                    halt.set()
        if on_post:
            on_post(pid, out)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(one, ids))
    if should_stop() and not out["stopped"]:
        out["stopped"] = "stopped"
    return out
