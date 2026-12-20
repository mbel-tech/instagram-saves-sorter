"""On request only: ask Claude's web search whether the places in a box are still open (uses Claude credits).

The box page shows how many places would be asked and roughly what it costs before anything is sent. A place
found closed gets the address check's "closed" result, which raises a "May be closed for good" flag with the
source link. Each place asked is remembered for three months, so pressing the button again doesn't pay twice.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time

from . import db as D
from .cards import get_card

RECHECK_AFTER_S = 90 * 86400
SEARCHES = 3  # at most, per place
TOKENS_IN, TOKENS_OUT = 6000, 600  # a generous guess per place, search results included
STATE = "still_open"


def candidates(conn: sqlite3.Connection, cid: int, now: float | None = None) -> list[int]:
    from . import placecheck as PC
    PC.ensure_table(conn)
    now = now if now is not None else time.time()
    alone = D.left_alone_posts(conn)
    out = []
    for p in D.posts_in_boxes(conn, D.descendant_ids(conn, cid)):
        pid = p["id"]
        if pid in alone:
            continue
        f = get_card(conn, pid)["fields"]
        if not str(f.get("name") or "").strip() or not PC.checkable(f):
            continue
        c = conn.execute("SELECT status FROM place_checks WHERE post_id = ?", (pid,)).fetchone()
        if c and c[0] == "closed":
            continue
        r = conn.execute("SELECT ref FROM identities WHERE post_id = ? AND source = 'still_open'", (pid,)).fetchone()
        if r and now - float(r[0] or 0) < RECHECK_AFTER_S:
            continue
        out.append(pid)
    return out


def cost_each(settings: dict) -> float:
    return (SEARCHES * float(settings["price_search"]) + TOKENS_IN * float(settings["price_input"]) / 1e6
            + TOKENS_OUT * float(settings["price_output"]) / 1e6)


def status(conn: sqlite3.Connection) -> dict | None:
    raw = D.get_state(conn, STATE)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def run(conn: sqlite3.Connection, cid: int, ids: list[int], *, lock=None, asker=None, should_stop=lambda: False) -> dict:
    """Ask about each place. Stops at the first sign-in or credit problem."""
    from . import checks as CK
    from . import placecheck as PC
    lock = lock or contextlib.nullcontext()
    asker = asker or PC.ask_web
    st = {"box": cid, "total": len(ids), "done": 0, "closed": 0, "error": "", "running": True,
          "started": int(time.time())}

    def save():
        with lock:
            D.set_state(conn, STATE, json.dumps(st))

    save()
    for pid in ids:
        if should_stop():
            break
        with lock:
            fields = get_card(conn, pid)["fields"]
        try:
            d = asker(fields)
        except Exception as e:  # noqa: BLE001 - credits, sign-in, network
            st["error"] = str(e)
            break
        closed = PC._true(d.get("found")) and PC._true(d.get("closed_for_good"))
        with lock:
            if closed and PC.query_of(get_card(conn, pid)["fields"]) == PC.query_of(fields):
                url = PC._safe_url(d.get("source_url"))
                if url and url not in d.get("_urls", [url]):
                    url = ""
                with conn:
                    conn.execute("""INSERT INTO place_checks (post_id, status, query, found_address, source, url,
                                    note, checked_at, osm, tries) VALUES (?, 'closed', ?, ?, 'web', ?, ?, ?, '', 0)
                                    ON CONFLICT(post_id) DO UPDATE SET status = 'closed', query = excluded.query,
                                    source = 'web', url = excluded.url, note = excluded.note,
                                    checked_at = excluded.checked_at""",
                                 (pid, PC.query_of(fields), str(d.get("address") or "")[:300], url,
                                  str(d.get("note") or "")[:300], int(time.time())))
                st["closed"] += 1
            with conn:
                conn.execute("INSERT OR REPLACE INTO identities (post_id, source, ref) VALUES (?, 'still_open', ?)",
                             (pid, str(int(time.time()))))
            CK.run_checks(conn, pid)
        st["done"] += 1
        save()
    st["running"] = False
    save()
    return st


def start(conn: sqlite3.Connection, cid: int, ids: list[int], *, lock=None, asker=None) -> threading.Thread:
    def go():
        try:
            run(conn, cid, ids, lock=lock, asker=asker)
        except Exception as e:  # noqa: BLE001 - never leave the page saying it's still running
            st = status(conn) or {"box": cid, "total": len(ids), "done": 0, "closed": 0}
            st.update(running=False, error=str(e))
            with (lock or contextlib.nullcontext()):
                D.set_state(conn, STATE, json.dumps(st))

    t = threading.Thread(target=go, name="still-open", daemon=True)
    t.start()
    return t
