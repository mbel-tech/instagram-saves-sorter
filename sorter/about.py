"""What a box is about (a city or a country), where known cities are, and how far apart two points are.

A box's "about" is stored on the box as JSON: {"city": "Milan", "country": "Italy", "lat": 45.46, "lon": 9.19}
for a city, or {"country": "Japan"} for a country. The checks only read what is stored here; looking a city up on
OpenStreetMap happens when you set a box's city, or while the address check runs (it is online anyway).
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import unicodedata

from . import db as D

NEAR_KM = 60
RETRY_AFTER_S = 30 * 86400  # a city OpenStreetMap didn't know is asked again after a month

# Names a country goes by, so "Giappone", "日本" and "Japan" count as the same.
COUNTRY_NAMES = {
    "italy": {"italia", "it"},
    "denmark": {"danmark", "danimarca", "dk"},
    "norway": {"norge", "noreg", "norvegia", "no"},
    "spain": {"espana", "spagna", "es", "catalonia", "catalunya"},
    "canada": {"ca"},
    "germany": {"deutschland", "germania", "de"},
    "poland": {"polska", "polonia", "pl"},
    "japan": {"giappone", "nippon", "nihon", "日本", "jp"},
    "south korea": {"korea", "republic of korea", "corea del sud", "corea", "대한민국", "한국", "kr"},
    "france": {"francia", "fr"},
    "united kingdom": {"uk", "great britain", "england", "scotland", "wales", "regno unito", "gb"},
    "ireland": {"irlanda", "eire", "ie"},
    "united states": {"usa", "us", "united states of america", "stati uniti"},
    "portugal": {"portogallo", "pt"},
    "netherlands": {"the netherlands", "holland", "nederland", "paesi bassi", "nl"},
    "sweden": {"sverige", "svezia", "se"},
    "switzerland": {"schweiz", "suisse", "svizzera", "ch"},
    "austria": {"osterreich", "at"},
    "greece": {"grecia", "ellada", "gr"},
}


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def country_key(name) -> str:
    n = norm(name)
    if not n:
        return ""
    for key, other in COUNTRY_NAMES.items():
        if n == key or n in other:
            return key
    return n


def same_country(a, b) -> bool:
    return bool(country_key(a)) and country_key(a) == country_key(b)


def km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp, dl = p2 - p1, math.radians(float(lon2) - float(lon1))
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def num(v) -> float | None:
    try:
        f = float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# --- the box's about ---------------------------------------------------------------------------------------------

def get_about(conn: sqlite3.Connection, cid: int) -> dict:
    r = conn.execute("SELECT about FROM collections WHERE id = ?", (cid,)).fetchone()
    try:
        d = json.loads(r[0]) if r and r[0] else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def label(about: dict) -> str:
    return ", ".join(x for x in (about.get("city"), about.get("country")) if x)


def set_about(conn: sqlite3.Connection, cid: int, city: str = "", country: str = "", *, lat=None, lon=None,
              lookup=None) -> dict:
    """Say what a box is about. A city is looked up once to know where it is (unless lat/lon are given)."""
    city, country = " ".join((city or "").split())[:80], " ".join((country or "").split())[:80]
    about: dict = {}
    if city:
        about = {"city": city, "country": country}
        lat, lon = num(lat), num(lon)
        if lat is None or lon is None:
            got = city_coords(conn, city, country) or remember_city(conn, city, country, lookup=lookup)
            if got:
                lat, lon = got[0], got[1]
        if lat is not None and lon is not None:
            about.update(lat=lat, lon=lon)
            with conn:
                conn.execute("INSERT OR REPLACE INTO known_places (key, lat, lon, country, looked_at) "
                             "VALUES (?, ?, ?, ?, ?)", (_key(city, country), lat, lon, country, int(time.time())))
    elif country:
        about = {"country": country}
    with conn:
        conn.execute("UPDATE collections SET about = ? WHERE id = ?",
                     (json.dumps(about, ensure_ascii=False) if about else "", cid))
    return about


def abouts_for_post(conn: sqlite3.Connection, pid: int) -> list[dict]:
    """For each box the post is in, what it (or the nearest box around it) is about. [{box, about}]"""
    out = []
    for b in D.boxes_for_post(conn, pid):
        for a in reversed(D.ancestors(conn, b["id"])):
            ab = get_about(conn, a["id"])
            if ab:
                out.append({"box": b, "about": ab})
                break
    return out


def paths_with_about(conn: sqlite3.Connection, pid: int) -> list[str]:
    """The post's box paths for the reading step, each with what it is about when known."""
    near = {x["box"]["id"]: label(x["about"]) for x in abouts_for_post(conn, pid)}
    mine = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
    return [b["path"] + (f" (about: {near[b['id']]})" if near.get(b["id"]) else "")
            for b in D.flat_boxes(conn) if b["id"] in mine]


def fits(about: dict, lat, lon, country: str) -> bool | None:
    """Does a place at lat/lon (in country) fit a box about this? None when it can't be told."""
    if about.get("city"):
        if about.get("lat") is None or lat is None:
            return None
        return km(lat, lon, about["lat"], about["lon"]) <= NEAR_KM
    if about.get("country"):
        if not country:
            return None
        return same_country(about["country"], country)
    return None


def box_about_here(conn: sqlite3.Connection, lat, lon, country: str, skip: set[int] = frozenset()) -> dict | None:
    """The box that is about where this place is: the nearest city box within 60 km, else a country box."""
    alone = D.left_alone_boxes(conn)
    best, best_km, by_country = None, None, None
    for r in conn.execute("SELECT id FROM collections WHERE about != ''"):
        cid = r[0]
        if cid in skip or cid in alone:
            continue
        ab = get_about(conn, cid)
        if ab.get("city") and ab.get("lat") is not None and lat is not None:
            d = km(lat, lon, ab["lat"], ab["lon"])
            if d <= NEAR_KM and (best_km is None or d < best_km):
                best, best_km = cid, d
        elif not ab.get("city") and ab.get("country") and country and same_country(ab["country"], country):
            by_country = by_country or cid
    cid = best or by_country
    if cid is None:
        return None
    path = " > ".join(a["name"] for a in D.ancestors(conn, cid))
    return {"id": cid, "path": path}


# --- known cities ------------------------------------------------------------------------------------------------

def _key(city: str, country: str) -> str:
    return "city:" + norm(city) + "|" + country_key(country)


def city_coords(conn: sqlite3.Connection, city: str, country: str = "") -> tuple[float, float, str] | None:
    """Where a city is, if it was looked up before: (lat, lon, country)."""
    if not norm(city):
        return None
    for k in (_key(city, country), _key(city, "")):
        r = conn.execute("SELECT lat, lon, country FROM known_places WHERE key = ?", (k,)).fetchone()
        if r and r[0] is not None:
            return float(r[0]), float(r[1]), r[2] or ""
    if not country:  # the card names no country: one known city of that name is enough
        rows = conn.execute("SELECT lat, lon, country FROM known_places WHERE key LIKE ? ESCAPE '\\' "
                            "AND lat IS NOT NULL", (_key(city, "").replace("%", "\\%").replace("_", "\\_") + "%",)
                            ).fetchall()
        if len(rows) == 1:
            return float(rows[0][0]), float(rows[0][1]), rows[0][2] or ""
    return None


def city_unknown(conn: sqlite3.Connection, city: str, country: str = "", now: float | None = None) -> bool:
    """True when the city was never looked up (or a failed look-up is a month old)."""
    if not norm(city):
        return False
    now = int(now if now is not None else time.time())
    r = conn.execute("SELECT lat, looked_at FROM known_places WHERE key = ?", (_key(city, country),)).fetchone()
    return r is None or (r[0] is None and now - r[1] >= RETRY_AFTER_S)


def remember_city(conn: sqlite3.Connection, city: str, country: str = "", *, lookup=None,
                  now: float | None = None) -> tuple[float, float, str] | None:
    """Look a city up on OpenStreetMap once and keep it. Never raises."""
    if not norm(city):
        return None
    now = int(now if now is not None else time.time())
    k = _key(city, country)
    r = conn.execute("SELECT lat, lon, country, looked_at FROM known_places WHERE key = ?", (k,)).fetchone()
    if r is not None and (r[0] is not None or now - r[3] < RETRY_AFTER_S):
        return (float(r[0]), float(r[1]), r[2] or "") if r[0] is not None else None
    if lookup is None:
        from .geocode import search as lookup
    try:
        hit = lookup(", ".join(x for x in (city.strip(), (country or "").strip()) if x))
    except Exception:  # noqa: BLE001 - offline: try again next time
        return None
    lat = num(hit.get("lat")) if hit else None
    lon = num(hit.get("lon")) if hit else None
    found_country = str(((hit or {}).get("address") or {}).get("country") or "")
    with conn:
        conn.execute("INSERT OR REPLACE INTO known_places (key, lat, lon, country, looked_at) VALUES (?, ?, ?, ?, ?)",
                     (k, lat, lon, found_country, now))
    return (lat, lon, found_country) if lat is not None and lon is not None else None


def remember_place(conn: sqlite3.Connection, query: str, *, lookup=None, now: float | None = None):
    """Look up any place (an event's venue) once and keep it: (lat, lon) or None. Never raises."""
    q = " ".join((query or "").split())
    if not q:
        return None
    now = int(now if now is not None else time.time())
    k = "place:" + norm(q)
    r = conn.execute("SELECT lat, lon, looked_at FROM known_places WHERE key = ?", (k,)).fetchone()
    if r is not None and (r[0] is not None or now - r[2] < RETRY_AFTER_S):
        return (float(r[0]), float(r[1])) if r[0] is not None else None
    if lookup is None:
        from .geocode import search as lookup
    try:
        hit = lookup(q)
    except Exception:  # noqa: BLE001
        return None
    lat, lon = (num(hit.get("lat")), num(hit.get("lon"))) if hit else (None, None)
    with conn:
        conn.execute("INSERT OR REPLACE INTO known_places (key, lat, lon, country, looked_at) VALUES (?, ?, ?, '', ?)",
                     (k, lat, lon, now))
    return (lat, lon) if lat is not None and lon is not None else None


def place_lookup_failed(conn: sqlite3.Connection, query: str) -> bool:
    q = " ".join((query or "").split())
    r = conn.execute("SELECT lat FROM known_places WHERE key = ?", ("place:" + norm(q),)).fetchone()
    return r is not None and r[0] is None


def look_up_all(conn: sqlite3.Connection, *, lock=None, should_stop=lambda: False, on_post=None,
                lookup=None) -> dict:
    """Free OpenStreetMap look-ups the checks need: the city of every pinned place, and the venue of every guest
    spot or market without a pin (a venue found gets its pin). Then the checks run again on those posts."""
    import contextlib
    from . import checks as CK
    lock = lock or contextlib.nullcontext()
    if lookup is None:
        from .geocode import search as lookup
    with lock:
        pinned = conn.execute("""SELECT post_id, json_extract(fields, '$.city'), json_extract(fields, '$.country')
                                 FROM cards WHERE COALESCE(json_extract(fields, '$.city'), '') != ''
                                 AND COALESCE(json_extract(fields, '$.lat'), '') != ''""").fetchall()
        venues = conn.execute("""SELECT id, post_id, place, city, country FROM events
                                 WHERE kind IN ('guest_spot', 'market') AND lat IS NULL AND place != ''""").fetchall()
    out = {"cities": 0, "venues": 0, "pinned": 0}
    touched: set[int] = set()
    for pid, city, country in pinned:
        if should_stop():
            return out
        with lock:
            unknown = city_unknown(conn, city, country or "")
        if not unknown:
            continue
        q = ", ".join(x for x in (str(city).strip(), str(country or "").strip()) if x)
        try:
            hit = lookup(q)
        except Exception:  # noqa: BLE001 - offline: the next run tries again
            continue
        with lock:
            remember_city(conn, city, country or "", lookup=lambda _q: hit)
        out["cities"] += 1
        touched.add(pid)
        if on_post:
            on_post(pid)
    for ev in venues:
        if should_stop():
            return out
        q = ", ".join(str(ev[k]).strip() for k in ("place", "city", "country") if str(ev[k] or "").strip())
        with lock:
            r = conn.execute("SELECT lat, looked_at FROM known_places WHERE key = ?", ("place:" + norm(q),)).fetchone()
        if r is not None and (r[0] is not None or time.time() - r[1] < RETRY_AFTER_S):
            got = (float(r[0]), float(conn.execute("SELECT lon FROM known_places WHERE key = ?",
                                                   ("place:" + norm(q),)).fetchone()[0])) if r[0] is not None else None
        else:
            try:
                hit = lookup(q)
            except Exception:  # noqa: BLE001
                continue
            with lock:
                got = remember_place(conn, q, lookup=lambda _q: hit)
            out["venues"] += 1
        if got:
            with lock, conn:
                conn.execute("UPDATE events SET lat = ?, lon = ? WHERE id = ?", (got[0], got[1], ev["id"]))
            out["pinned"] += 1
        touched.add(ev["post_id"])
        if on_post:
            on_post(ev["post_id"])
    with lock:
        for pid in touched:
            CK.run_checks(conn, pid)
    return out
