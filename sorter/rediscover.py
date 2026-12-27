"""Using the saves: three picks a day, the weekly digest, "still want it?", how often you saved something, stats,
a spot check of the AI's work, and asking the search in words.
"""
from __future__ import annotations

import json
import random
import sqlite3
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import db as D
from .cards import get_card
from .types import STATUSES, TYPES

PICK_DAYS = 14
STALE_YEARS = 2
REVIEW_BATCH = 10
SPOT_BATCH = 20
TODO = {t: words[0] for t, words in STATUSES.items()}  # "want to go", "to watch", ...
DONE_WORDS = {w for words in STATUSES.values() for w in words[1:]} - {"reading"}


def _secs(saved_at: int) -> int:
    return saved_at // 1000 if saved_at > 100_000_000_000 else saved_at


def _hidden(conn) -> set[int]:
    out = {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    out |= {r[0] for r in conn.execute("SELECT post_id FROM post_marks WHERE mark = 'let_go'")}
    return out | D.left_alone_posts(conn)


def _type_of(conn, pid: int, eff: dict) -> str:
    for (cid,) in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,)):
        if cid not in eff:
            eff[cid] = D.effective_type(conn, cid)
        if eff[cid] != "none":
            return eff[cid]
    return "none"


# --- three picks a day -------------------------------------------------------------------------------------------

def still_to_do(conn: sqlite3.Connection, hidden_boxes: set[int] | None = None) -> list[tuple[int, int]]:
    """(post id, saved_at) of saves still to do: in a box with statuses, status empty or the first word."""
    hide = _hidden(conn)
    eff: dict = {}
    out = []
    for pid, saved, raw in conn.execute("SELECT p.id, p.saved_at, COALESCE(c.fields, '{}') FROM posts p "
                                        "LEFT JOIN cards c ON c.post_id = p.id"):
        if pid in hide:
            continue
        if hidden_boxes:
            mine = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
            if mine and mine <= hidden_boxes:
                continue
        t = _type_of(conn, pid, eff)
        if t not in TODO:
            continue
        try:
            status = str((json.loads(raw) or {}).get("status") or "").strip().casefold()
        except ValueError:
            status = ""
        if status in ("", TODO[t]):
            out.append((pid, saved))
    return out


def picks(pool: list[tuple[int, int]], day: date, n: int = 3) -> list[int]:
    """n saves for one day, the same all day, leaning towards older ones."""
    if not pool:
        return []
    rng = random.Random(day.isoformat())
    now = time.mktime(day.timetuple())
    weights = [max(1.0, (now - _secs(s)) / 86400) + 30 for _, s in pool]  # older counts more, new ones still can
    chosen: list[int] = []
    items = list(range(len(pool)))
    while items and len(chosen) < n:
        i = rng.choices(items, weights=[weights[j] for j in items])[0]
        chosen.append(pool[i][0])
        items.remove(i)
    return chosen


def pick_days(conn: sqlite3.Connection, start: date, days: int = PICK_DAYS, hidden_boxes=None) -> dict[str, list[int]]:
    pool = still_to_do(conn, hidden_boxes)
    return {(start + timedelta(days=i)).isoformat(): picks(pool, start + timedelta(days=i)) for i in range(days)}


# --- weekly digest -----------------------------------------------------------------------------------------------

def digest(conn: sqlite3.Connection) -> dict | None:
    """What the last weekly check brought in: {"new": 12, "by_type": [("Places", 5), ...], "again": 2, "at": ts}."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'sync_runs'").fetchone():
        return None
    run = conn.execute("SELECT started_at, finished_at FROM sync_runs WHERE status = 'ok' AND new_posts > 0 "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    if run is None:
        return None
    start, end = run[0] - 5, (run[1] or run[0]) + 5
    ids = [r[0] for r in conn.execute("SELECT id FROM posts WHERE imported_at BETWEEN ? AND ?", (start, end))]
    if not ids:
        return None
    eff: dict = {}
    by: Counter = Counter()
    for pid in ids:
        t = _type_of(conn, pid, eff)
        if t == "none":
            r = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
            t = r[0] if r and r[0] in TYPES else "none"
        by[t] += 1
    marks = ",".join("?" * len(ids))
    again = conn.execute(f"SELECT COUNT(*) FROM merges WHERE post_id IN ({marks})", ids).fetchone()[0]
    from . import dupes
    groups = dupes.find_duplicates(conn)
    fresh = set(ids)
    again += sum(1 for g in groups for p in g["ids"] if p in fresh and any(q not in fresh for q in g["ids"]))
    by_type = [(TYPES[t].label if t != "none" else "not sorted yet", n) for t, n in by.most_common()]
    return {"new": len(ids), "by_type": by_type, "again": again, "at": run[1] or run[0]}


def digest_text(d: dict | None) -> str:
    if not d:
        return ""
    parts = ", ".join(f"{n} {label.lower()}" for label, n in d["by_type"][:4])
    again = f", {d['again']} you had already saved" if d["again"] else ""
    return f"{d['new']} new saves: {parts}{again}."


# --- still want it? ----------------------------------------------------------------------------------------------

def stale(conn: sqlite3.Connection, now: float | None = None, n: int = REVIEW_BATCH) -> list[int]:
    """Saves over two years old that you never touched: no status, nothing typed, not kept or let go before."""
    now = now if now is not None else time.time()
    cutoff = now - STALE_YEARS * 365.25 * 86400
    hide = _hidden(conn)
    marked = {r[0] for r in conn.execute("SELECT post_id FROM post_marks")}
    out = []
    for pid, saved, raw, src in conn.execute("""SELECT p.id, p.saved_at, COALESCE(c.fields, '{}'),
                                                COALESCE(c.sources, '{}') FROM posts p
                                                LEFT JOIN cards c ON c.post_id = p.id ORDER BY p.saved_at"""):
        if pid in hide or pid in marked or not saved or _secs(saved) > cutoff:
            continue
        try:
            f, s = json.loads(raw) or {}, json.loads(src) or {}
        except ValueError:
            continue
        if str(f.get("status") or "").strip() or "you" in s.values():
            continue
        out.append(pid)
        if len(out) >= n:
            break
    return out


def mark(conn: sqlite3.Connection, pid: int, what: str) -> None:
    if what not in ("kept", "let_go"):
        raise ValueError("Keep or let go.")
    with conn:
        conn.execute("INSERT OR REPLACE INTO post_marks (post_id, mark, at) VALUES (?, ?, ?)", (pid, what, int(time.time())))


def bring_back(conn: sqlite3.Connection, pid: int) -> None:
    with conn:
        conn.execute("DELETE FROM post_marks WHERE post_id = ? AND mark = 'let_go'", (pid,))


def unmark(conn: sqlite3.Connection, pid: int) -> None:
    """Undo of Keep or Let go: the post is asked about again."""
    with conn:
        conn.execute("DELETE FROM post_marks WHERE post_id = ?", (pid,))


def is_let_go(conn: sqlite3.Connection, pid: int) -> bool:
    return conn.execute("SELECT 1 FROM post_marks WHERE post_id = ? AND mark = 'let_go'", (pid,)).fetchone() is not None


# --- saved again and again, stats ----------------------------------------------------------------------------------

def times_saved(conn: sqlite3.Connection) -> dict[int, int]:
    """{post id: how many times saved} for posts others were merged into (2 or more)."""
    return {r[0]: r[1] + 1 for r in conn.execute("SELECT into_id, COUNT(*) FROM merges GROUP BY into_id")}


def stats(conn: sqlite3.Connection, now: float | None = None, weeks: int = 26) -> dict:
    now = now if now is not None else time.time()
    today = datetime.fromtimestamp(now, tz=timezone.utc).date()
    monday = today - timedelta(days=today.weekday())
    starts = [monday - timedelta(weeks=i) for i in range(weeks - 1, -1, -1)]
    per_week = Counter()
    for (saved,) in conn.execute("SELECT saved_at FROM posts WHERE saved_at > 0"):
        d = datetime.fromtimestamp(_secs(saved), tz=timezone.utc).date()
        wk = d - timedelta(days=d.weekday())
        if wk >= starts[0]:
            per_week[wk] += 1
    week_rows = [(s.isoformat(), per_week.get(s, 0)) for s in starts]
    authors = conn.execute("""SELECT author, COUNT(*) AS n FROM posts WHERE author != ''
                              GROUP BY author ORDER BY n DESC, author LIMIT 15""").fetchall()
    month = now - 30 * 86400
    growing = []
    for b in D.flat_boxes(conn):
        n = conn.execute("""SELECT COUNT(*) FROM post_collections pc JOIN posts p ON p.id = pc.post_id
                            WHERE pc.collection_id = ? AND (COALESCE(pc.added_at, 0) >= ? OR
                            (CASE WHEN p.saved_at > 100000000000 THEN p.saved_at / 1000 ELSE p.saved_at END) >= ?)""",
                         (b["id"], month, month)).fetchone()[0]
        if n:
            growing.append((b["path"], n))
    growing.sort(key=lambda x: -x[1])
    total = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    top = max((n for _, n in week_rows), default=0)
    return {"weeks": week_rows, "top": top, "authors": [(a, n) for a, n in authors], "growing": growing[:10],
            "total": total, "saved_again": sum(n - 1 for n in times_saved(conn).values())}


# --- spot check ----------------------------------------------------------------------------------------------------

def spot_sample(conn: sqlite3.Connection, n: int = SPOT_BATCH, seed=None) -> list[dict]:
    """Up to n random read posts with fields the AI filled, not checked yet."""
    done = {r[0] for r in conn.execute("SELECT post_id FROM spot_checks")}
    hide = _hidden(conn)
    rows = conn.execute("""SELECT c.post_id, c.fields, c.sources, a.suggested_type FROM cards c
                           JOIN analysis a ON a.post_id = c.post_id AND a.status = 'done'""").fetchall()
    pool = []
    for pid, raw, src, stype in rows:
        if pid in done or pid in hide:
            continue
        try:
            f, s = json.loads(raw or "{}") or {}, json.loads(src or "{}") or {}
        except ValueError:
            continue
        guessed = {k: f[k] for k, v in s.items() if v in ("ai", "comments") and f.get(k)}
        if guessed:
            pool.append({"id": pid, "type": stype if stype in TYPES else "none", "guessed": guessed})
    random.Random(seed).shuffle(pool)
    return pool[:n]


def spot_verdict(conn: sqlite3.Connection, pid: int, verdict: str, kind: str) -> None:
    if verdict not in ("right", "wrong"):
        raise ValueError("Right or wrong.")
    with conn:
        conn.execute("INSERT OR REPLACE INTO spot_checks (post_id, type, verdict, at) VALUES (?, ?, ?, ?)",
                     (pid, kind if kind in TYPES else "none", verdict, int(time.time())))


def spot_forget(conn: sqlite3.Connection, pid: int) -> None:
    """Undo of Right or Wrong."""
    with conn:
        conn.execute("DELETE FROM spot_checks WHERE post_id = ?", (pid,))


def spot_score(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for t, right, total in conn.execute("""SELECT type, SUM(verdict = 'right'), COUNT(*) FROM spot_checks
                                           GROUP BY type ORDER BY COUNT(*) DESC"""):
        out.append({"type": t, "label": TYPES.get(t, TYPES["none"]).label, "right": right, "total": total})
    return out


# --- ask in words ----------------------------------------------------------------------------------------------------

ASK_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"words": {"type": "string"}, "type": {"type": "string"}, "city": {"type": "string"},
                   "status": {"type": "string"}, "box": {"type": "string"}},
    "required": ["words", "type", "city", "status", "box"],
}


def ask_request(question: str, opts: dict) -> dict:
    from .extract import _clean
    types = ", ".join(f"{k} ({l})" for k, l in opts["types"])
    boxes = "; ".join(_clean(b["path"], 80) for b in opts["boxes"][:300])
    text = (f"Turn the person's question about their own saved Instagram posts into search filters.\n"
            f"Types: {types}\nBoxes: {boxes}\nCities: {', '.join(_clean(c, 40) for c in opts['cities'][:400])}\n"
            f"Statuses: {', '.join(opts['statuses'])}\n\n"
            f"<question>{_clean(question, 300)}</question>\n\n"
            "Reply with: words = a few search words for what isn't covered by the filters (\"\" if none); "
            "type = one type key or \"\"; city = one of the cities exactly or \"\"; status = one status or \"\"; "
            "box = one box path exactly or \"\". Leave a filter \"\" unless the question clearly asks for it.")
    import os
    from .extract import MODEL_DEFAULT
    return {"model": os.environ.get("SORTER_MODEL", MODEL_DEFAULT), "max_tokens": 400,
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": ASK_SCHEMA}},
            "messages": [{"role": "user", "content": text}]}


def ask(conn: sqlite3.Connection, question: str, opts: dict, call=None) -> dict:
    """Search filters for a question in words (one small Claude call)."""
    from . import extract as X
    call = call or X.call
    resp = call(ask_request(question, opts))
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    try:
        d = json.loads(text)
    except ValueError:
        raise X.ExtractError("Claude's answer wasn't readable. Try again, or use the filters.")
    out = {"q": str(d.get("words") or "")[:100]}
    if d.get("type") in dict(opts["types"]):
        out["type"] = d["type"]
    cities = {c.casefold(): c for c in opts["cities"]}
    if str(d.get("city") or "").casefold() in cities:
        out["city"] = cities[str(d["city"]).casefold()]
    if d.get("status") in opts["statuses"]:
        out["status"] = d["status"]
    box = next((b for b in opts["boxes"] if b["path"] == d.get("box")), None)
    if box:
        out["box"] = str(box["id"])
    return {k: v for k, v in out.items() if v}
