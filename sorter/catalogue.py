"""Look films, series and books up in free catalogues: Wikidata (films and series), Open Library (books), and,
only with your own free TMDB key, where a film or series can be watched.

One clear match (same title, and the same year when the card has one) fills the card's empty fields as "lookup",
marks the title "confirmed" and keeps the catalogue identity (so two posts of the same film show as duplicates).
Several plausible matches raise a "Which one is it?" doubt with up to three to pick from. No match: nothing.
A field you typed is never changed. Each post is looked up once per title and year.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

from . import db as D
from .cards import get_card, save_card

UA = "personal-saved-posts-sorter/0.3"
_lock = threading.Lock()
_last = 0.0

FILM_KINDS = {"Q11424": "film", "Q506240": "film", "Q24862": "film", "Q202866": "film", "Q229390": "film",
              "Q5398426": "series", "Q581714": "series", "Q1259759": "series", "Q117467246": "series",
              "Q63952888": "series", "Q526877": "series", "Q15416": "series", "Q21191270": "series"}


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    s = re.sub(r"^(the|a|an|il|lo|la|i|gli|le|l)\s+", "", " ".join(re.sub(r"[^\w]+", " ", s).split()))
    return s


def year_of(v) -> str:
    m = re.search(r"(1[89]\d\d|20\d\d)", str(v or ""))
    return m.group(1) if m else ""


def _get(url: str, params: dict, timeout: int = 15):
    """One polite request at a time, at most one a second across all catalogues."""
    global _last
    with _lock:
        wait = 1.0 - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                     headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            _last = time.monotonic()


def _post(url: str, body: bytes, headers: dict, timeout: int = 15):
    """A POST at the same polite pace as _get (IGDB takes its query in the body)."""
    global _last
    with _lock:
        wait = 1.0 - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"User-Agent": UA, "Accept": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            _last = time.monotonic()


# --- Wikidata: films and series ------------------------------------------------------------------------------------

WD = "https://www.wikidata.org/w/api.php"


def _claim_ids(entity: dict, prop: str) -> list[str]:
    out = []
    for c in (entity.get("claims") or {}).get(prop) or []:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.append(v["id"])
    return out


def _claim_year(entity: dict, *props: str) -> str:
    for prop in props:
        for c in (entity.get("claims") or {}).get(prop) or []:
            v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(v, dict) and v.get("time"):
                y = year_of(v["time"])
                if y:
                    return y
    return ""


def _label(entity: dict) -> str:
    labels = entity.get("labels") or {}
    for lang in ("en", "it", "mul"):
        if (labels.get(lang) or {}).get("value"):
            return labels[lang]["value"]
    return next((v.get("value", "") for v in labels.values() if isinstance(v, dict)), "")


def wikidata_films(title: str, get=_get) -> list[dict]:
    """Films and series called like `title`: [{ref, title, year, kind, creator}]."""
    found = get(WD, {"action": "wbsearchentities", "search": title, "language": "en", "uselang": "en",
                     "type": "item", "limit": 10, "format": "json"}) or {}
    ids = [x["id"] for x in found.get("search") or [] if isinstance(x, dict) and x.get("id")]
    if not ids:
        return []
    ents = (get(WD, {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels",
                     "languages": "en|it|mul", "format": "json"}) or {}).get("entities") or {}
    out, people = [], set()
    for qid in ids:
        e = ents.get(qid) or {}
        kinds = [FILM_KINDS[k] for k in _claim_ids(e, "P31") if k in FILM_KINDS]
        if not kinds:
            continue
        makers = _claim_ids(e, "P57") or _claim_ids(e, "P170") or _claim_ids(e, "P58")
        people.update(makers[:2])
        out.append({"ref": qid, "title": _label(e), "year": _claim_year(e, "P577", "P580"), "kind": kinds[0],
                    "_makers": makers[:2]})
    names = {}
    if people:
        pe = (get(WD, {"action": "wbgetentities", "ids": "|".join(sorted(people)), "props": "labels",
                       "languages": "en|it|mul", "format": "json"}) or {}).get("entities") or {}
        names = {k: _label(v) for k, v in pe.items()}
    for c in out:
        c["creator"] = ", ".join(names[m] for m in c.pop("_makers") if names.get(m))
    return out


# --- Open Library: books -------------------------------------------------------------------------------------------

def openlibrary_books(title: str, writer: str = "", get=_get) -> list[dict]:
    params = {"title": title, "limit": 8, "fields": "key,title,author_name,first_publish_year"}
    if writer:
        params["author"] = writer
    docs = (get("https://openlibrary.org/search.json", params) or {}).get("docs") or []
    return [{"ref": str(d.get("key") or ""), "title": str(d.get("title") or ""),
             "writer": ", ".join((d.get("author_name") or [])[:2]), "year": str(d.get("first_publish_year") or "")}
            for d in docs if isinstance(d, dict) and d.get("key")]


# --- TMDB: where to watch (only with your own key) -----------------------------------------------------------------

def tmdb_where(title: str, year: str, kind: str, key: str, region: str = "IT", get=_get) -> str:
    """Streaming services for a film or series in your country, "" when none or not found."""
    kind = "tv" if kind == "series" else "movie"
    params = {"api_key": key, "query": title, "include_adult": "false"}
    if year:
        params["year" if kind == "movie" else "first_air_date_year"] = year
    hits = (get(f"https://api.themoviedb.org/3/search/{kind}", params) or {}).get("results") or []
    hits = [h for h in hits if norm(h.get("title") or h.get("name")) == norm(title)] or hits[:1]
    if not hits:
        return ""
    prov = (get(f"https://api.themoviedb.org/3/{kind}/{hits[0]['id']}/watch/providers", {"api_key": key}) or {})
    here = (prov.get("results") or {}).get((region or "IT").upper()) or {}
    names = []
    for group in ("flatrate", "free", "ads"):
        for p in here.get(group) or []:
            n = str(p.get("provider_name") or "").strip()
            if n and n not in names:
                names.append(n)
    return ", ".join(names[:5])


# --- matching and filling -------------------------------------------------------------------------------------------

def pick(title: str, year: str, candidates: list[dict]) -> tuple[dict | None, list[dict]]:
    """(the one clear match, or None with up to three plausible ones)."""
    same = [c for c in candidates if norm(c["title"]) == norm(title)]
    if year:
        dated = [c for c in same if c.get("year") == year]
        if len(dated) == 1:
            return dated[0], []
        if dated:
            return None, dated[:3]
        return None, []  # a year on the card that no match has: say nothing rather than guess
    if len(same) == 1:
        return same[0], []
    return None, same[:3]


def _tried(conn, pid: int, source: str, query: str) -> bool:
    r = conn.execute("SELECT 1 FROM catalogue_tries WHERE post_id = ? AND source = ? AND query = ?",
                     (pid, source, query)).fetchone()
    return r is not None


def _remember(conn, pid: int, source: str, query: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO catalogue_tries (post_id, source, query, at) VALUES (?, ?, ?, ?)",
                     (pid, source, query, int(time.time())))


def kind_of_post(conn, pid: int) -> str:
    types = {D.effective_type(conn, b["id"]) for b in D.boxes_for_post(conn, pid)}
    r = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
    for t in ("films_tv", "books"):
        if t in types:
            return t
    return r[0] if r and r[0] in ("films_tv", "books") else ""


def fill(conn: sqlite3.Connection, pid: int, cand: dict, kind: str) -> None:
    """Put a chosen catalogue match on the card: empty (or guessed) fields only, never yours."""
    card = get_card(conn, pid)
    f, src = dict(card["fields"]), dict(card["sources"])
    wanted = {"year": cand.get("year"), "creator": cand.get("creator"),
              "kind": {"film": "film", "series": "series"}.get(cand.get("kind", ""), "")} if kind == "films_tv" \
        else {"writer": cand.get("writer"), "year": cand.get("year")}
    changed, sources = {}, {}
    for k, v in wanted.items():
        if not v:
            continue
        if not str(f.get(k) or "").strip():
            changed[k], sources[k] = v, "lookup"
    if str(f.get("title") or "").strip() and src.get("title") != "you":
        sources["title"] = "confirmed"
    save_card(conn, pid, fields={**f, **changed}, sources=sources)
    with conn:
        conn.execute("INSERT OR REPLACE INTO identities (post_id, source, ref) VALUES (?, ?, ?)",
                     (pid, "wikidata" if kind == "films_tv" else "openlibrary", cand["ref"]))


def look_up_post(conn: sqlite3.Connection, pid: int, *, lock=None, films=None, books=None, where=None,
                 tmdb_key: str = "", region: str = "IT") -> str:
    """Look one post up. Returns "filled", "choose", "none" or "" (nothing to do)."""
    import contextlib
    from . import checks as CK
    lock = lock or contextlib.nullcontext()
    films = films or wikidata_films
    books = books or openlibrary_books
    where = where or tmdb_where
    with lock:
        kind = kind_of_post(conn, pid)
        if not kind or pid in D.left_alone_posts(conn):
            return ""
        card = get_card(conn, pid)
    f = card["fields"]
    title = str(f.get("title") or "").strip()
    if not title:
        return ""
    year = year_of(f.get("year"))
    source = "wikidata" if kind == "films_tv" else "openlibrary"
    query = f"{norm(title)}|{year}|{norm(f.get('writer'))}"
    out = ""
    with lock:
        done = _tried(conn, pid, source, query)
    if not done:
        cands = films(title) if kind == "films_tv" else books(title, str(f.get("writer") or ""))
        one, some = pick(title, year, cands)
        with lock:
            if get_card(conn, pid)["fields"].get("title") != f.get("title"):
                return ""  # edited meanwhile
            if one:
                fill(conn, pid, one, kind)
                out = "filled"
            elif len(some) > 1:
                CK.raise_choice(conn, pid, kind, some, query)
                out = "choose"
            else:
                out = "none"
            _remember(conn, pid, source, query)
    if kind == "films_tv" and tmdb_key:
        with lock:
            f2 = get_card(conn, pid)
            tried = _tried(conn, pid, "tmdb", query + "|" + region)
        if not tried and f2["sources"].get("where_to_watch") != "you":
            try:
                w = where(title, year_of(f2["fields"].get("year")), str(f2["fields"].get("kind") or ""), tmdb_key,
                          region)
            except Exception:  # noqa: BLE001 - TMDB down or the key wrong: try again next run
                w = None
            if w is not None:
                with lock:
                    if w:
                        cur = get_card(conn, pid)
                        save_card(conn, pid, fields={**cur["fields"], "where_to_watch": w},
                                  sources={"where_to_watch": "lookup"})
                    _remember(conn, pid, "tmdb", query + "|" + region)
    return out


def look_up_all(conn: sqlite3.Connection, *, lock=None, should_stop=lambda: False, on_post=None, data_dir=None,
                **kw) -> dict:
    """Every film, series and book not looked up yet. Network trouble stops the run quietly."""
    import contextlib
    from . import config
    from . import settings as ST
    lock = lock or contextlib.nullcontext()
    data_dir = data_dir or config.data_dir()
    key = ST.tmdb_key(data_dir)
    region = str(ST.load(data_dir).get("tmdb_region") or "IT")
    with lock:
        ids = [r[0] for r in conn.execute(
            "SELECT post_id FROM cards WHERE COALESCE(json_extract(fields, '$.title'), '') != '' "
            "AND post_id NOT IN (SELECT post_id FROM merges)")]
    counts = {"filled": 0, "choose": 0, "none": 0, "error": ""}
    for pid in ids:
        if should_stop():
            break
        try:
            r = look_up_post(conn, pid, lock=lock, tmdb_key=key, region=region, **kw)
        except Exception as e:  # noqa: BLE001 - offline: the next run carries on
            counts["error"] = str(e)
            break
        if r in counts:
            counts[r] += 1
        if on_post:
            on_post(pid)
    return counts
