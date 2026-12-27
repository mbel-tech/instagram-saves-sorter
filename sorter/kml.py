"""A KML file of a box's places (names, notes, pins) for Google My Maps, or to send to a friend."""
from __future__ import annotations

import math
from xml.sax.saxutils import escape


def _num(v):
    try:
        f = float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def placemark(name: str, lat, lon, description: str = "") -> str | None:
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None or abs(la) > 90 or abs(lo) > 180:
        return None
    return (f"<Placemark><name>{escape(name or 'Place')}</name>"
            f"<description>{escape(description)}</description>"
            f"<Point><coordinates>{lo:.6f},{la:.6f},0</coordinates></Point></Placemark>")


def document(title: str, marks: list[str]) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(title)}</name>" + "".join(marks) + "</Document></kml>\n")


def describe(fields: dict, notes: str, url: str) -> str:
    lines = [", ".join(x for x in (fields.get("address"), fields.get("city"), fields.get("country")) if x)]
    for k, label in (("category", "Kind"), ("status", "Status"), ("opening_hours", "Hours"), ("website", "Website")):
        if fields.get(k):
            lines.append(f"{label}: {fields[k]}")
    if notes:
        lines.append(notes)
    if url:
        lines.append(f"Saved from {url}")
    return "\n".join(x for x in lines if x)


# -- a whole places box, ready for Google My Maps ------------------------------------------------------------------

MAX_ROWS = 2000              # Google My Maps refuses a file with more than 2,000 rows
MAX_BYTES = 4_500_000        # and a KML over 5 MB; keep a margin


def _same(a, b) -> bool:
    return " ".join(str(a or "").casefold().split()) == " ".join(str(b or "").casefold().split())


def box_pins(conn, cid: int, city: str = "") -> tuple[list[dict], int]:
    """Pins of a places box and its sub-boxes, plus how many places have no pin yet.

    Leave alone and hidden boxes are never read: they are skipped as sub-boxes, and a post that is
    in any of them is left out even if it is also in this box."""
    from . import db as D
    from . import split as SP
    from .cards import get_card

    off = SP.off_boxes(conn)
    if cid in off:
        return [], 0
    off_posts = SP.off_posts(conn, off)
    paths = {b["id"]: b["path"] for b in D.flat_boxes(conn)}
    ids = [i for i in D.descendant_ids(conn, cid) if i not in off]
    where = {}                     # post -> the box (path) it sits in, inside this one
    for pid, bid in conn.execute("SELECT post_id, collection_id FROM post_collections ORDER BY collection_id"):
        if bid in ids and pid not in where:
            where[pid] = paths.get(bid, "")
    pins, no_pin = [], 0
    for p in D.posts_in_boxes(conn, ids):
        if p["id"] in off_posts:
            continue
        card = get_card(conn, p["id"])
        f = card["fields"]
        if city and not _same(f.get("city"), city):
            continue
        name = f.get("name") or card["summary"][:60] or p["author"]
        la, lo = _num(f.get("lat")), _num(f.get("lon"))
        if la is None or lo is None or abs(la) > 90 or abs(lo) > 180:
            no_pin += 1
            continue
        pins.append({"name": name, "lat": la, "lon": lo, "box": where.get(p["id"], ""),
                     "description": describe(f, card["notes"], p["url"])})
    for t in SP.map_pins(conn, ids):   # each place of a split post: its own pin
        if t["post_id"] in off_posts or (city and not _same(t["city"], city)):
            continue
        desc = ", ".join(x for x in (t["city"], t["country"]) if x)
        pins.append({"name": t["name"], "lat": t["lat"], "lon": t["lon"], "box": paths.get(t["box_id"], ""),
                     "description": "\n".join(x for x in (desc, f"Saved from {t['url']}") if x)})
    return pins, no_pin


def files_for(title: str, pins: list[dict]) -> list[str]:
    """One KML document, or several when My Maps would refuse one file (over 2,000 pins or 5 MB)."""
    marks = []
    for p in pins:
        desc = (f"Box: {p['box'].replace(' > ', ' › ')}\n" if p["box"] else "") + p["description"]
        m = placemark(p["name"], p["lat"], p["lon"], desc)
        if m:
            marks.append(m)
    parts, cur, size = [], [], 0
    for m in marks:
        if cur and (len(cur) >= MAX_ROWS or size + len(m.encode("utf-8")) > MAX_BYTES):
            parts.append(cur)
            cur, size = [], 0
        cur.append(m)
        size += len(m.encode("utf-8"))
    parts.append(cur)
    if len(parts) == 1:
        return [document(title, parts[0])]
    return [document(f"{title} ({i} of {len(parts)})", part) for i, part in enumerate(parts, 1)]
