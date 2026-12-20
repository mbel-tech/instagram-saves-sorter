"""Search with filters beside it (type, box, city, status, year saved), and searches saved under a name."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from . import db as D
from . import settings as ST
from .cards import _fts_query
from .types import STATUSES, TYPES

FILTERS = ("q", "type", "box", "city", "status", "year", "letgo")
LIMIT = 300


def clean(params: dict) -> dict:
    out = {}
    for k in FILTERS:
        v = " ".join(str(params.get(k) or "").split())[:200]
        if v:
            out[k] = v
    return out


def _year(saved_at: int) -> str:
    ts = saved_at // 1000 if saved_at > 100_000_000_000 else saved_at
    try:
        return str(datetime.fromtimestamp(ts, tz=timezone.utc).year) if ts else ""
    except (ValueError, OSError, OverflowError):
        return ""


def _fold(s) -> str:
    return " ".join(str(s or "").casefold().split())


def find(conn: sqlite3.Connection, params: dict) -> tuple[list[dict], int]:
    """Posts matching the words and every filter given, newest first. Returns (first LIMIT rows, total)."""
    f = clean(params)
    if not f:
        return [], 0
    alone = D.left_alone_posts(conn)
    where, args = ["p.id NOT IN (SELECT post_id FROM merges)"], []
    let = "p.id IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')"
    where.append(let if f.get("letgo") else "NOT " + let)  # let go: only with the filter
    if f.get("q"):
        fq = _fts_query(f["q"])
        if not fq:
            return [], 0
        where.append("p.id IN (SELECT post_id FROM cards_fts WHERE cards_fts MATCH ?)")
        args.append(fq)
    if f.get("box"):
        try:
            ids = D.descendant_ids(conn, int(f["box"]))
        except ValueError:
            return [], 0
        where.append(f"p.id IN (SELECT post_id FROM post_collections WHERE collection_id IN ({','.join('?' * len(ids))}))")
        args += ids
    rows = conn.execute(f"""SELECT p.*, COALESCE(c.summary, '') AS summary, COALESCE(c.fields, '{{}}') AS card_fields,
                                   COALESCE(a.suggested_type, '') AS suggested_type
                            FROM posts p LEFT JOIN cards c ON c.post_id = p.id
                            LEFT JOIN analysis a ON a.post_id = p.id AND a.status = 'done'
                            WHERE {' AND '.join(where)} ORDER BY p.saved_at DESC""", args).fetchall()
    types_of: dict[int, set[str]] = {}
    if f.get("type"):
        eff = {}
        for r in conn.execute("SELECT post_id, collection_id FROM post_collections"):
            if r[1] not in eff:
                eff[r[1]] = D.effective_type(conn, r[1])
            types_of.setdefault(r[0], set()).add(eff[r[1]])
    out = []
    for r in rows:
        if r["id"] in alone:
            continue
        try:
            fields = json.loads(r["card_fields"] or "{}") or {}
        except ValueError:
            fields = {}
        if f.get("city") and _fold(fields.get("city")) != _fold(f["city"]):
            continue
        if f.get("status") and _fold(fields.get("status")) != _fold(f["status"]):
            continue
        if f.get("year") and _year(r["saved_at"]) != f["year"]:
            continue
        if f.get("type"):
            mine = (types_of.get(r["id"], set()) - {"none"}) or {r["suggested_type"]}
            if f["type"] not in mine:
                continue
        out.append(dict(r))
    return out[:LIMIT], len(out)


def options(conn: sqlite3.Connection) -> dict:
    """What the filter menus offer."""
    cities: dict[str, str] = {}
    for (c,) in conn.execute("SELECT json_extract(fields, '$.city') FROM cards WHERE json_extract(fields, '$.city') != ''"):
        if isinstance(c, str) and c.strip():
            cities.setdefault(_fold(c), c.strip())
    years = sorted({_year(r[0]) for r in conn.execute("SELECT DISTINCT saved_at FROM posts")} - {""}, reverse=True)
    statuses = []
    for words in STATUSES.values():
        statuses += [w for w in words if w not in statuses]
    return {"types": [(k, t.label) for k, t in TYPES.items() if k != "none"],
            "boxes": D.flat_boxes(conn), "cities": sorted(cities.values(), key=str.casefold),
            "statuses": statuses, "years": years}


# --- saved searches (settings.json, so they survive updates) ------------------------------------------------------

def saved(data_dir) -> list[dict]:
    raw = ST.load(data_dir).get("saved_searches")
    if not isinstance(raw, list):
        return []
    return [{"name": str(x["name"])[:60], "params": clean(x.get("params") or {})} for x in raw
            if isinstance(x, dict) and x.get("name") and isinstance(x.get("params"), dict)]


def save_search(data_dir, name: str, params: dict) -> list[dict]:
    name = " ".join((name or "").split())[:60]
    p = clean(params)
    if not name:
        raise ValueError("Give the search a name.")
    if not p:
        raise ValueError("Type some words or pick a filter first.")
    rest = [x for x in saved(data_dir) if x["name"].casefold() != name.casefold()]
    return ST.save(data_dir, saved_searches=rest + [{"name": name, "params": p}])["saved_searches"]


def forget_search(data_dir, name: str) -> None:
    ST.save(data_dir, saved_searches=[x for x in saved(data_dir) if x["name"] != name])
