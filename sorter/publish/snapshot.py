"""A read-only snapshot of the library for the phone dashboard: lean index + one detail file per card."""
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from ..tags import normalize as normalize_tags
from ..types import TYPES

TITLE_FIELDS = ("name", "artist", "product", "item", "title", "exercise")
MAP_TYPES = {"places", "tattoo_artists"}
INDEX_FIELDS = sorted({g for t in TYPES.values() for g in t.group_by}
                      | {"status", "price", "currency", "lat", "lon", "city", "colors"})


def load_settings(data_dir: Path) -> dict:
    """data_dir/publish.json; a missing or broken file means: publish everything."""
    try:
        raw = json.loads((Path(data_dir) / "publish.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    hidden = raw.get("hidden_boxes")
    out = dict(raw)
    out["hidden_boxes"] = [x for x in hidden if isinstance(x, int) and not isinstance(x, bool)] \
        if isinstance(hidden, list) else []
    return out


@dataclass
class Snapshot:
    index: dict
    cards: dict[int, dict] = field(default_factory=dict)
    thumbs: list[str] = field(default_factory=list)


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _coord(v, limit: float) -> float | None:
    try:
        x = float(str(v).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None
    return x if -limit <= x <= limit else None


def _guessed(raw, fields: dict) -> list[str]:
    """Filled fields that were guessed (AI, comments, a lookup) rather than confirmed or typed by you."""
    try:
        src = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return []
    return sorted(k for k, v in src.items() if v in ("ai", "comments", "lookup") and fields.get(k) not in (None, ""))


def _fields(raw: str) -> dict:
    try:
        f = json.loads(raw or "{}")
    except ValueError:
        return {}
    return f if isinstance(f, dict) else {}


def set_phone_hidden(data_dir: Path, cid: int, hidden: bool) -> None:
    """Keep a box off (or back on) the phone dashboard: hidden_boxes in data_dir/publish.json."""
    import os
    st = load_settings(data_dir)
    ids = [x for x in st["hidden_boxes"] if x != cid] + ([cid] if hidden else [])
    st["hidden_boxes"] = sorted(ids)
    path = Path(data_dir) / "publish.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def build_snapshot(conn: sqlite3.Connection, *, hidden_boxes: list[int], now: int) -> Snapshot:
    rows = [dict(r) for r in conn.execute("SELECT id, name, type, parent_id FROM collections")]
    by_id = {r["id"]: r for r in rows}
    kids: dict[int | None, list[int]] = {}
    for r in rows:
        kids.setdefault(r["parent_id"] if r["parent_id"] in by_id else None, []).append(r["id"])

    hidden: set[int] = set()
    stack = [h for h in hidden_boxes if h in by_id]
    while stack:
        b = stack.pop()
        if b not in hidden:
            hidden.add(b)
            stack.extend(kids.get(b, []))
    visible = [r for r in rows if r["id"] not in hidden]

    merged = {r[0] for r in conn.execute("SELECT post_id FROM merges")} if _has_table(conn, "merges") else set()
    if _has_table(conn, "post_marks"):  # let go: off the phone, still on the PC with a filter
        merged |= {r[0] for r in conn.execute("SELECT post_id FROM post_marks WHERE mark = 'let_go'")}
    member: dict[int, list[int]] = {}
    for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections"):
        member.setdefault(pid, []).append(cid)

    posts_rows = conn.execute(
        """SELECT p.id, p.shortcode, p.url, p.author, p.saved_at, c.summary, c.notes, c.tags, c.fields,
                  c.transcript, c.screen_text, c.sources
           FROM posts p LEFT JOIN cards c ON c.post_id = p.id ORDER BY p.saved_at DESC, p.id""").fetchall()

    published: dict[int, dict] = {}
    for r in posts_rows:
        pid = r["id"]
        if pid in merged:
            continue
        boxes = member.get(pid, [])
        shown = sorted(b for b in boxes if b not in hidden)
        if boxes and not shown:
            continue  # only in hidden boxes: leaks nowhere
        published[pid] = {"row": r, "boxes": shown, "fields": _fields(r["fields"])}

    events: dict[int, list[dict]] = {}
    if _has_table(conn, "events"):
        for e in conn.execute("""SELECT post_id, title, kind, place, city, country, start_date, end_date, lat, lon
                                 FROM events ORDER BY start_date, id"""):
            if e["post_id"] in published:
                events.setdefault(e["post_id"], []).append({
                    "post": e["post_id"], "title": e["title"], "kind": e["kind"], "place": e["place"],
                    "city": e["city"], "country": e["country"], "start": e["start_date"], "end": e["end_date"],
                    "lat": _coord(e["lat"], 90), "lon": _coord(e["lon"], 180)})

    # box counts: distinct published posts in the box or any visible descendant
    direct: dict[int, set[int]] = {}
    for pid, p in published.items():
        for b in p["boxes"]:
            direct.setdefault(b, set()).add(pid)

    def under(b: int) -> set[int]:
        out = set(direct.get(b, set()))
        for k in kids.get(b, []):
            if k not in hidden:
                out |= under(k)
        return out

    index_boxes = [{"id": r["id"], "name": r["name"], "type": r["type"],
                    "parent": r["parent_id"] if r["parent_id"] in by_id else None, "count": len(under(r["id"]))}
                   for r in sorted(visible, key=lambda r: r["name"].casefold())]

    looks, words = _vision(conn, set(published))
    from .. import placecheck as PC
    PC.ensure_table(conn)
    checks = {r["post_id"]: r for r in conn.execute("SELECT post_id, status, found_address, url, query FROM place_checks")}
    from .. import products as PR
    from ..my_films import is_own
    prods = PR.for_posts(conn, set(published))  # only published posts: hidden-only ones never get here
    index_posts, cards, thumbs = [], {}, []
    names = {r["id"]: r["name"] for r in visible}
    for pid, p in published.items():
        r, f = p["row"], p["fields"]
        title = next((str(f[k]).strip() for k in TITLE_FIELDS if str(f.get(k) or "").strip()), "") \
            or f"@{r['author']}"
        small = {}
        for k in INDEX_FIELDS:
            v = f.get(k)
            if k in ("lat", "lon"):
                v = _coord(v, 90 if k == "lat" else 180)
            if v not in (None, ""):
                small[k] = v
        prs = [{"i": x["idx"], "n": x["name"], "b": x["brand"], "p": x["price"], "st": x["status"],
                "img": bool(x["image"])} for x in prods.get(pid, [])]
        if len(prs) > 1 and title.startswith("@"):
            title = f"{len(prs)} products · {title}"
        search = " ".join(str(x) for x in [r["author"], title, r["summary"], r["notes"], r["tags"], *f.values(),
                                           *words.get(pid, []), *(v for x in prs for v in (x["n"], x["b"]))] if x)
        tags = normalize_tags(r["tags"] or "")
        entry = {"id": pid, "sc": r["shortcode"], "author": r["author"], "saved": r["saved_at"],
                 "title": title, "summary": r["summary"] or "", "boxes": p["boxes"], "f": small, "s": search.lower()}
        if tags:
            entry["t"] = tags
        if prs:
            entry["pr"] = prs  # one row per product on the phone, each with its own picture
            thumbs.extend(f"{r['shortcode']}-p{x['i']}" for x in prs if x["img"])
        index_posts.append(entry)
        cards[pid] = {"id": pid, "sc": r["shortcode"], "url": r["url"] if is_own(r) else f"https://www.instagram.com/p/{r['shortcode']}/",
                      "author": r["author"], "saved": r["saved_at"], "fields": f, "summary": r["summary"] or "",
                      "notes": r["notes"] or "", "tags": r["tags"] or "", "transcript": r["transcript"] or "",
                      "screen_text": r["screen_text"] or "",
                      "boxes": [{"id": b, "name": names[b]} for b in p["boxes"]], "events": events.get(pid, [])}
        guessed = _guessed(r["sources"], f)
        if guessed:
            cards[pid]["guessed"] = guessed  # shown on the phone as "not confirmed"
        ck = checks.get(pid)
        if ck is not None and ck["query"] != PC.query_of(f):
            ck = None  # edited since the check: the old verdict would mislead
        if ck is not None and ck["status"] in PC.LABELS:
            cards[pid]["check"] = {"status": ck["status"], "label": PC.LABELS[ck["status"]],
                                   "address": ck["found_address"] or "", "url": ck["url"] or ""}
            entry["pc"] = ck["status"]
        gm = PC.maps_link({**f, "name": f.get("name") or (title if not title.startswith("@") else "")})
        if gm and (ck is not None or f.get("address") or (f.get("lat") and f.get("lon"))):
            cards[pid]["gmaps"] = gm
        thumbs.append(r["shortcode"])
        p["title"] = title
    for pid, near in looks.items():
        cards[pid]["looks_like"] = [{"id": n, "title": published[n]["title"], "sc": published[n]["row"]["shortcode"]}
                                    for n in near if n in published]

    types = {k: {"label": t.label, "group_by": list(t.group_by), "map": k in MAP_TYPES,
                 "fields": [{"key": fd.key, "label": fd.label} for fd in t.fields]} for k, t in TYPES.items()}
    index = {"v": 1, "updated_at": now, "boxes": index_boxes, "posts": index_posts,
             "events": [e for pid in published for e in events.get(pid, [])], "types": types}
    index["events"].sort(key=lambda e: (e["start"], e["title"]))
    _rediscovery(conn, index, cards, now)
    _taps(conn, index, cards, visible)
    return Snapshot(index=index, cards=cards, thumbs=thumbs)


def _rediscovery(conn, index: dict, cards: dict, now: int) -> None:
    """Three picks a day for two weeks (so the widget stays fresh between publishes), the weekly digest, and how
    many times something was saved. A bonus: any problem leaves them out."""
    from datetime import datetime, timedelta, timezone
    try:
        from .. import rediscover as RD
        shown = {p["id"] for p in index["posts"]}
        pool = [x for x in RD.still_to_do(conn) if x[0] in shown]
        start = datetime.fromtimestamp(now or 0, tz=timezone.utc).date() - timedelta(days=1)
        index["picks"] = {(start + timedelta(days=i)).isoformat(): RD.picks(pool, start + timedelta(days=i))
                          for i in range(RD.PICK_DAYS + 1)}
        index["digest"] = RD.digest_text(RD.digest(conn))
        for pid, n in RD.times_saved(conn).items():
            if pid in cards:
                cards[pid]["saved_times"] = n
                next(p for p in index["posts"] if p["id"] == pid)["n"] = n
    except Exception:  # noqa: BLE001
        index.setdefault("picks", {})


def _taps(conn, index: dict, cards: dict, visible) -> None:
    """What the phone needs for its few taps: the statuses each card may take, the open doubts (a phone copy of
    Needs a look), and the newest tap the PC has taken in. A bonus: any problem leaves them out."""
    try:
        from .. import checks as CK
        from .. import db as D
        from .. import taps as TP
        from ..types import STATUSES
        allowed = {}
        for r in visible:
            allowed[r["id"]] = list(STATUSES.get(D.effective_type(conn, r["id"]), ()))
        for pid, card in cards.items():
            opts: list[str] = []
            for b in card["boxes"]:
                opts += [x for x in allowed.get(b["id"], []) if x not in opts]
            if opts:
                card["statuses"] = opts
        flags = []
        for g in CK.groups(conn):
            if g["check"] in CK.PC_ONLY:  # answered only on the PC (Split needs it): not sent to the phone
                continue
            for f in g["flags"]:
                if f["post_id"] in cards and len(flags) < 300:
                    flags.append({"id": f["id"], "post": f["post_id"], "kind": g["title"], "msg": f["message"],
                                  "title": next((p["title"] for p in index["posts"] if p["id"] == f["post_id"]), "")})
        index["flags"] = flags
        index["taps_seen"] = TP.seen(conn)
    except Exception:  # noqa: BLE001
        index.setdefault("flags", [])


def _vision(conn, published: set[int]) -> tuple[dict, dict]:
    """Look-alikes and picture words, when the optional vision extra is installed and fingerprints exist.
    A bonus: any problem here leaves them out and the dashboard is built as before."""
    looks, words = {}, {}
    try:
        import numpy  # noqa: F401  (part of the vision extra)
        from .. import vision as V
        if not _has_table(conn, "vectors"):
            return looks, words
        looks = V.neighbours(conn, published)
    except Exception:
        return {}, {}
    try:
        words = V.picture_words(conn, published)  # cached word vectors only: no model is loaded here
    except Exception:
        words = {}
    return looks, words


TODO = {"to_watch": (("films_tv",), ("to watch",)),
        "to_read": (("books", "resources"), ("to read", "reading", "to try"))}


def _fold(s) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if not unicodedata.combining(c)).lower()


def widget_data(snapshot: Snapshot, today: str, site_url: str = "") -> dict:
    """What the Home Screen widget shows: the next 10 dated things and the to-watch / to-read counts.
    Same rules as upcoming() and todoList() in dashboard/logic.js. No notes, transcripts or post ids."""
    idx = snapshot.index
    coming = sorted((e for e in idx["events"] if e.get("start") and (e.get("end") or e["start"]) >= today),
                    key=lambda e: (e["start"], e.get("title") or ""))[:10]
    boxes = {b["id"]: b for b in idx["boxes"]}

    def btype(bid):
        seen = set()
        b = boxes.get(bid)
        while b and b["id"] not in seen:
            seen.add(b["id"])
            if b.get("type") and b["type"] != "none":
                return b["type"]
            b = boxes.get(b.get("parent"))
        return "none"

    counts = {}
    for key, (types, statuses) in TODO.items():
        ok = {bid for bid in boxes if btype(bid) in types}
        counts[key] = sum(1 for p in idx["posts"] if any(b in ok for b in p["boxes"])
                          and _fold((p.get("f") or {}).get("status")) in statuses)
    titles = {p["id"]: p.get("title") or p.get("author") or "" for p in idx["posts"]}
    picks = {d: [titles[i] for i in ids if titles.get(i)] for d, ids in (idx.get("picks") or {}).items() if d >= today}
    return {"v": 1, "updated_at": idx["updated_at"], "picks": picks,
            "coming": [{"start": e["start"], "end": e.get("end"), "title": e.get("title") or "",
                        "city": e.get("city") or "", "kind": e.get("kind") or ""} for e in coming],
            **counts, "url": (site_url.rstrip("/") + "/" if site_url else "") + "#/coming-up"}
