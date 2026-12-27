"""Spot the same place, artist, product or link saved from different posts, and merge them on request."""
import re
import sqlite3
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import db as D
from .cards import get_card, save_card

TRACKING = re.compile(r"^(utm_.*|igsh|igshid|fbclid|gclid|si|ref|ref_src|mc_.*)$", re.I)


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    return re.sub(r"\W+", "", s)


def norm_link(url: str) -> str:
    try:
        u = urlsplit((url or "").strip())
    except ValueError:
        return ""
    host = (u.hostname or "").lower().removeprefix("www.")
    if not host:
        return ""
    q = urlencode([(k, v) for k, v in parse_qsl(u.query) if not TRACKING.match(k)])
    return host + (u.path.rstrip("/") or "") + (f"?{q}" if q else "")


def keys_for(fields: dict, types: set[str]) -> set[str]:
    """Identity keys of one card. Two posts sharing any key are probably the same thing."""
    f = {k: norm(v) for k, v in fields.items()}
    keys = set()
    # Loose on purpose: a false match costs one "Not the same" click, a missed one stays doubled.
    if "places" in types and f.get("name"):
        keys.add(f"place:{f['name']}")
    if "tattoo_artists" in types and f.get("artist"):
        keys.add(f"artist:{f['artist']}")
    if "shopping" in types and f.get("product") and (f.get("brand") or f.get("shop")):
        keys.add(f"product:{f.get('brand') or f.get('shop')}|{f['product']}")
    if "furniture" in types and f.get("item") and (f.get("brand") or f.get("shop")):
        keys.add(f"item:{f.get('brand') or f.get('shop')}|{f['item']}")
    for t in ("films_tv", "books", "games", "podcasts"):
        if t in types and f.get("title"):
            keys.add(f"title:{t}:{f['title']}")
    for k in ("url", "link", "website"):
        link = norm_link(fields.get(k, ""))
        if link:
            keys.add(f"link:{link}")
    return keys


REASONS = {"osm": "Same place on the map", "openlibrary": "Same book", "wikidata": "Same film or series", "place": "Same place", "artist": "Same artist", "product": "Same product", "item": "Same item",
           "title": "Same title", "link": "Same link"}


def merged_into(conn: sqlite3.Connection, post_id: int) -> int | None:
    r = conn.execute("SELECT into_id FROM merges WHERE post_id = ?", (post_id,)).fetchone()
    return r[0] if r else None


def _types(conn, post_id: int) -> set[str]:
    from .db import boxes_for_post, effective_type
    out = {effective_type(conn, b["id"]) for b in boxes_for_post(conn, post_id)}
    r = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ?", (post_id,)).fetchone()
    if r and r[0]:
        out.add(r[0])
    out.discard("none")
    return out


def _identity_keys(conn, post_id: int | None = None) -> dict[int, set[str]]:
    """Map identities (the OpenStreetMap object the address check matched) as keys: "osm:node/123"."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'identities'").fetchone():
        return {}
    q = ("SELECT post_id, source, ref FROM identities WHERE source IN ('osm', 'wikidata', 'openlibrary')"
         + (" AND post_id = ?" if post_id is not None else ""))
    out: dict[int, set[str]] = {}
    for r in conn.execute(q, (post_id,) if post_id is not None else ()):
        out.setdefault(r[0], set()).add(f"{r[1]}:{r[2]}")
    return out


def _keys(conn, post_id: int, ids: dict[int, set[str]] | None = None) -> set[str]:
    ids = _identity_keys(conn, post_id) if ids is None else ids
    return keys_for(get_card(conn, post_id)["fields"], _types(conn, post_id)) | ids.get(post_id, set())


def _all_keys(conn) -> dict[int, set[str]]:
    rows = conn.execute("SELECT post_id FROM cards WHERE post_id NOT IN (SELECT post_id FROM merges)").fetchall()
    alone = D.left_alone_posts(conn)
    ids = _identity_keys(conn)
    return {r[0]: _keys(conn, r[0], ids) for r in rows if r[0] not in alone}


def _dismissed(conn) -> set[tuple[int, int]]:
    return {(r[0], r[1]) for r in conn.execute("SELECT a, b FROM dismissed_pairs")}


def _label(conn, key: str, post_id: int) -> str:
    kind = key.split(":", 1)[0]
    f = get_card(conn, post_id)["fields"]
    shown = {"place": [f.get("name"), f.get("city")], "osm": [f.get("name"), f.get("city")],
             "wikidata": [f.get("title"), f.get("year")], "openlibrary": [f.get("title"), f.get("writer")], "artist": [f.get("artist")],
             "product": [f.get("brand"), f.get("product")], "item": [f.get("brand"), f.get("item")],
             "title": [f.get("title"), f.get("year")],
             "link": [f.get("url") or f.get("link") or f.get("website")]}.get(kind, [])
    return f"{REASONS.get(kind, 'Same')}: " + ", ".join(str(x) for x in shown if x)


_cache: dict[int, tuple[sqlite3.Connection, tuple, list[dict]]] = {}  # holds conn so its id is not reused


def find_duplicates(conn: sqlite3.Connection) -> list[dict]:
    """Groups of posts that look like the same thing: [{"ids": [...], "reason": "Same place: Lulu, Lisbon"}].
    Cached until anything writes to the library (this connection or another one)."""
    stamp = (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0])
    hit = _cache.get(id(conn))
    if hit and hit[0] is conn and hit[1] == stamp:
        return [dict(g, ids=list(g["ids"])) for g in hit[2]]
    out = _find_duplicates(conn)
    _cache[id(conn)] = (conn, stamp, out)
    return [dict(g, ids=list(g["ids"])) for g in out]


def _find_duplicates(conn: sqlite3.Connection) -> list[dict]:
    keys = _all_keys(conn)
    dismissed = _dismissed(conn)
    by_key: dict[str, list[int]] = {}
    for pid, ks in keys.items():
        for k in ks:
            by_key.setdefault(k, []).append(pid)
    parent = {pid: pid for pid in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_key: dict[int, str] = {}
    for k, pids in sorted(by_key.items()):
        pids = sorted(pids)
        for i, x in enumerate(pids):
            for y in pids[i + 1:]:
                if (x, y) in dismissed:
                    continue
                rx, ry = find(x), find(y)
                if rx != ry:
                    parent[ry] = rx
                first_key.setdefault(x, k)
                first_key.setdefault(y, k)
    groups: dict[int, list[int]] = {}
    for pid in keys:
        if pid in first_key:
            groups.setdefault(find(pid), []).append(pid)
    out = []
    for ids in groups.values():
        ids.sort()
        out.append({"ids": ids, "reason": _label(conn, first_key[ids[0]], ids[0])})
    return sorted(out, key=lambda g: g["ids"])


def matches_for(conn: sqlite3.Connection, post_id: int) -> list[int]:
    """Other posts that look like the same thing as this one."""
    for g in find_duplicates(conn):
        if post_id in g["ids"]:
            mine = _keys(conn, post_id)
            dismissed = _dismissed(conn)
            return [p for p in g["ids"] if p != post_id
                    and (min(p, post_id), max(p, post_id)) not in dismissed
                    and mine & _keys(conn, p)]
    return []


def merge(conn: sqlite3.Connection, keep: int, other: int) -> None:
    """Fold `other` into `keep`: its boxes, missing card details, tags and dates move over; `other` is hidden."""
    if keep == other:
        raise ValueError("A post cannot be merged into itself.")
    for pid in (keep, other):
        if conn.execute("SELECT 1 FROM posts WHERE id = ?", (pid,)).fetchone() is None:
            raise ValueError("That post does not exist.")
        if merged_into(conn, pid) is not None:
            raise ValueError("That post was already merged into another one.")
    k, o = get_card(conn, keep), get_card(conn, other)
    fields = {**o["fields"], **{a: v for a, v in k["fields"].items() if v not in (None, "")}}
    tags = [t.strip() for t in (k["tags"] + "," + o["tags"]).split(",") if t.strip()]
    tags = ", ".join(dict.fromkeys(tags, None))
    notes = k["notes"] if not o["notes"] or o["notes"] in k["notes"] else (k["notes"] + "\n" + o["notes"]).strip()
    save_card(conn, keep, fields=fields, tags=tags, notes=notes, summary=k["summary"] or o["summary"])
    with conn:
        conn.execute("INSERT OR IGNORE INTO post_collections (post_id, collection_id, added_at) "
                     "SELECT ?, collection_id, added_at FROM post_collections WHERE post_id = ?", (keep, other))
        conn.execute("UPDATE merges SET into_id = ? WHERE into_id = ?", (keep, other))
        conn.execute("INSERT INTO merges (post_id, into_id) VALUES (?, ?)", (other, keep))
        mine = {(r[0], r[1], norm(r[2])) for r in conn.execute(
            "SELECT kind, start_date, title FROM events WHERE post_id = ?", (keep,))}
        for ev in conn.execute("SELECT id, kind, start_date, title FROM events WHERE post_id = ?", (other,)).fetchall():
            if (ev[1], ev[2], norm(ev[3])) in mine:
                conn.execute("DELETE FROM events WHERE id = ?", (ev[0],))
            else:
                conn.execute("UPDATE events SET post_id = ? WHERE id = ?", (keep, ev[0]))


def unmerge(conn: sqlite3.Connection, post_id: int) -> None:
    """Show a merged post again. What was copied onto the kept card stays there."""
    with conn:
        conn.execute("DELETE FROM merges WHERE post_id = ?", (post_id,))


def dismiss(conn: sqlite3.Connection, a: int, b: int) -> bool:
    """These two are not the same thing: stop suggesting it. False if you had said so before."""
    with conn:
        return bool(conn.execute("INSERT OR IGNORE INTO dismissed_pairs (a, b) VALUES (?, ?)",
                                 (min(a, b), max(a, b))).rowcount)


def undismiss(conn: sqlite3.Connection, pairs: list[tuple[int, int]]) -> None:
    """Undo of "They are not the same": these pairs can be suggested again."""
    with conn:
        for a, b in pairs:
            conn.execute("DELETE FROM dismissed_pairs WHERE a = ? AND b = ?", (min(a, b), max(a, b)))
