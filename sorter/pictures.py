"""Real pictures for the phone's box views (pics/<shortcode>.webp, used before the post's own thumbnail).

- Books: the cover from Open Library (the work the catalogue look-up matched, else a search by title and writer).
- Films and series: the poster from TMDB with your own free key, else the Wikidata image of the matched item.
- Videogames: the box cover from IGDB, only with your own free Twitch developer app codes (Settings).
- Podcasts: the show's artwork from the Apple Podcasts search (free, no account, no key).
- Places: a photo from Wikimedia Commons when the place is a Wikidata item within 2 km of the card's map pin.
- Recipes: a square crop of the finished meal from the first or last seconds of the reel (made while reading).

Free services only, the same slow pace as the catalogue look-ups (one request a second), one try per post, Leave
alone posts skipped. Nothing here talks to Instagram or spends Claude credits.
"""
from __future__ import annotations

import io
import math
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import catalogue as CT
from . import db as D
from .cards import get_card

COMMONS = "https://commons.wikimedia.org/wiki/Special:FilePath/"
TYPES = ("films_tv", "books", "games", "podcasts", "places")
ITUNES = "https://itunes.apple.com/search"
IGDB_TOKEN = "https://id.twitch.tv/oauth2/token"
IGDB_GAMES = "https://api.igdb.com/v4/games"
_igdb_tokens: dict[str, tuple[str, float]] = {}  # client id -> (access token, good until, monotonic)
MAX_KM = 2.0
SIDES = (0.5, 0.65, 0.8)
STRIDE = 0.1
MAX_TEXT_OVERLAP = 0.05
MIN_BRIGHTNESS = 30
WORK_SIDE = 360


def pics_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "pics"


def _commons(file_name: str) -> str:
    return COMMONS + urllib.parse.quote(file_name) + "?width=640"


def _p18(entity: dict) -> str | None:
    for c in (entity.get("claims") or {}).get("P18") or []:
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def wikidata_image(qid: str, get=CT._get) -> str | None:
    if not re.fullmatch(r"Q\d+", str(qid or "")):
        return None
    ent = ((get(CT.WD, {"action": "wbgetentities", "ids": qid, "props": "claims", "format": "json"}) or {})
           .get("entities") or {}).get(qid) or {}
    f = _p18(ent)
    return _commons(f) if f else None


def book_cover(ref: str, get=CT._get) -> str | None:
    if not re.fullmatch(r"/works/OL\d+W", str(ref or "")):
        return None
    covers = (get(f"https://openlibrary.org{ref}.json", {}) or {}).get("covers") or []
    first = next((c for c in covers if isinstance(c, int) and c > 0), None)
    return f"https://covers.openlibrary.org/b/id/{first}-M.jpg" if first else None


def book_cover_by_title(title: str, writer: str = "", get=CT._get) -> str | None:
    """The cover of the book with exactly this title. Without a writer, only when every match is by the same one."""
    title = " ".join(str(title or "").split())[:150]
    if not title:
        return None
    params = {"title": title, "limit": 8, "fields": "key,title,author_name,cover_i"}
    if writer:
        params["author"] = writer
    docs = (get("https://openlibrary.org/search.json", params) or {}).get("docs") or []
    same = [d for d in docs if isinstance(d, dict) and CT.norm(d.get("title")) == CT.norm(title)]
    if not writer and len({CT.norm((d.get("author_name") or [""])[0]) for d in same}) > 1:
        return None  # several books share the title: no cover beats a wrong one
    first = next((d["cover_i"] for d in same if isinstance(d.get("cover_i"), int) and d["cover_i"] > 0), None)
    return f"https://covers.openlibrary.org/b/id/{first}-M.jpg" if first else None


def film_poster(title: str, year: str, kind: str, key: str, qid: str = "", get=CT._get) -> str | None:
    if key and title:
        tv = kind == "series"
        params = {"api_key": key, "query": title, "include_adult": "false"}
        if year:
            params["first_air_date_year" if tv else "year"] = year
        hits = (get(f"https://api.themoviedb.org/3/search/{'tv' if tv else 'movie'}", params) or {}).get("results") or []
        hits = [h for h in hits if CT.norm(h.get("title") or h.get("name")) == CT.norm(title)] or hits[:1]
        if hits and hits[0].get("poster_path"):
            return "https://image.tmdb.org/t/p/w342" + hits[0]["poster_path"]
    return wikidata_image(qid, get) if qid else None


def podcast_cover(title: str, host: str = "", get=CT._get) -> str | None:
    """The artwork of the show with this name on Apple Podcasts (also shows heard on Spotify)."""
    title = " ".join(str(title or "").split())[:100]
    if not title:
        return None
    hits = (get(ITUNES, {"term": title, "media": "podcast", "entity": "podcast", "limit": 10}) or {}).get("results") or []
    hits = [h for h in hits if isinstance(h, dict) and (h.get("artworkUrl600") or h.get("artworkUrl100"))]
    same = [h for h in hits if CT.norm(h.get("collectionName")) == CT.norm(title)]
    if host and len(same) > 1:
        same = [h for h in same if CT.norm(host) in CT.norm(h.get("artistName"))] or same
    pick = same or hits[:1]
    return (pick[0].get("artworkUrl600") or pick[0]["artworkUrl100"]) if pick else None


class IGDBRefused(RuntimeError):
    """IGDB or Twitch said no to the codes: stop the run, keep every game for the next one."""


def igdb_token(cid: str, secret: str, post=CT._post) -> str:
    """An app access token (Twitch client credentials), kept in memory until shortly before it runs out."""
    import urllib.error
    held = _igdb_tokens.get(cid)
    if held and held[1] > time.monotonic():
        return held[0]
    q = urllib.parse.urlencode({"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"})
    try:
        r = post(f"{IGDB_TOKEN}?{q}", b"", {}) or {}
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500 and e.code != 429:
            raise IGDBRefused(f"Twitch refused the IGDB codes in Settings ({e.code}). Check the Client ID and Secret.") from e
        raise
    tok = str(r.get("access_token") or "")
    if not tok:
        raise IGDBRefused("Twitch gave no IGDB access token. Check the Client ID and Secret in Settings.")
    _igdb_tokens[cid] = (tok, time.monotonic() + max(60, int(r.get("expires_in") or 0) - 300))
    return tok


def _release_year(ts) -> str:
    try:
        return str(time.gmtime(int(ts)).tm_year)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def game_cover(title: str, year: str, cid: str, secret: str, post=CT._post) -> str | None:
    """The IGDB box cover of the game with this title (and year, when the card has one)."""
    import urllib.error
    title = " ".join(str(title or "").replace("\\", " ").replace('"', " ").split())[:100]
    if not (cid and secret and title):
        return None
    tok = igdb_token(cid, secret, post)
    body = f'search "{title}"; fields name,first_release_date,cover.image_id; limit 10;'.encode()
    try:
        hits = post(IGDB_GAMES, body, {"Client-ID": cid, "Authorization": f"Bearer {tok}"}) or []
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            _igdb_tokens.pop(cid, None)
            raise IGDBRefused(f"IGDB refused the codes in Settings ({e.code}).") from e
        raise
    hits = [h for h in hits if isinstance(h, dict) and ((h.get("cover") or {}).get("image_id"))]
    same = [h for h in hits if CT.norm(h.get("name")) == CT.norm(title)]
    if year:
        same = [h for h in same if _release_year(h.get("first_release_date")) == year] or same
    pick = (same or hits[:1])
    return f"https://images.igdb.com/igdb/image/upload/t_cover_big/{pick[0]['cover']['image_id']}.jpg" if pick else None


def _km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def landmark_photo(name: str, city: str, lat, lon, get=CT._get) -> str | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not str(name or "").strip():
        return None
    found = get(CT.WD, {"action": "wbsearchentities", "search": f"{name} {city or ''}".strip(), "language": "en",
                        "type": "item", "limit": 5, "format": "json"}) or {}
    ids = [x["id"] for x in found.get("search") or [] if isinstance(x, dict) and x.get("id")]
    if not ids and city:
        found = get(CT.WD, {"action": "wbsearchentities", "search": name, "language": "en", "type": "item",
                            "limit": 5, "format": "json"}) or {}
        ids = [x["id"] for x in found.get("search") or [] if isinstance(x, dict) and x.get("id")]
    if not ids:
        return None
    ents = (get(CT.WD, {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims", "format": "json"}) or {}
            ).get("entities") or {}
    for qid in ids:
        e = ents.get(qid) or {}
        for c in (e.get("claims") or {}).get("P625") or []:
            v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
            if not isinstance(v, dict) or v.get("latitude") is None:
                continue
            if _km(lat, lon, float(v["latitude"]), float(v["longitude"])) <= MAX_KM:
                f = _p18(e)
                if f:
                    return _commons(f)
    return None


# --- the meal in a recipe reel ------------------------------------------------------------------------------------

def _plain_score(crop) -> float:
    """Sharp and colourful: edge strength times the Hasler-Suesstrunk colourfulness."""
    from PIL import ImageFilter, ImageStat
    small = crop.convert("RGB").resize((96, 96))
    sharp = ImageStat.Stat(small.convert("L").filter(ImageFilter.FIND_EDGES)).stddev[0]
    b = small.tobytes()
    px = [(b[i], b[i + 1], b[i + 2]) for i in range(0, len(b), 3)]
    rg = [r - g for r, g, b in px]
    yb = [(r + g) / 2 - b for r, g, b in px]

    def ms(xs):
        m = sum(xs) / len(xs)
        return m, math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))
    (mrg, srg), (myb, syb) = ms(rg), ms(yb)
    colour = math.sqrt(srg ** 2 + syb ** 2) + 0.3 * math.sqrt(mrg ** 2 + myb ** 2)
    return sharp * colour


def clip_scorer():
    """CLIP similarity to "a photo of a plated meal", when the optional picture model is installed; else None."""
    try:
        from . import vision as V
        import numpy as np
        text = np.asarray(next(iter(V.text_model().embed(["a photo of a plated meal"]))), dtype="float32")
        text /= np.linalg.norm(text) or 1
        model = V.image_model()
    except Exception:  # noqa: BLE001 - no vision extra: the plain score does the job
        return None

    def score(crop):
        buf = io.BytesIO()
        crop.convert("RGB").resize((224, 224)).save(buf, "PNG")
        v = np.asarray(next(iter(model.embed([buf.getvalue()]))), dtype="float32")
        return float(v @ text / (np.linalg.norm(v) or 1))
    return score


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def meal_crop(frames, text_boxes, scorer=None, with_box: bool = False):
    """The best square crop of the meal across the frames, away from on-screen text. None when nothing fits.
    Without a given scorer: every crop gets the quick plain score, and the best 12 are re-scored with CLIP when the
    picture model is installed (so a reel costs a dozen CLIP looks, not hundreds)."""
    from PIL import ImageStat
    quick = scorer or _plain_score
    found = []
    for i, frame in enumerate(frames):
        if ImageStat.Stat(frame.convert("L")).mean[0] < MIN_BRIGHTNESS:
            continue
        k = min(1.0, WORK_SIDE / min(frame.size))  # look at a small copy; cut the final crop from the full frame
        work = frame if k == 1.0 else frame.resize((round(frame.width * k), round(frame.height * k)))
        boxes = [tuple(v * k for v in t) for t in (text_boxes[i] if i < len(text_boxes) else [])]
        w, h = work.size
        short = min(w, h)
        for frac in SIDES:
            side = int(short * frac)
            step = max(1, int(short * STRIDE))
            for y in range(0, h - side + 1, step):
                for x in range(0, w - side + 1, step):
                    box = (x, y, x + side, y + side)
                    if sum(_overlap(box, t) for t in boxes) > MAX_TEXT_OVERLAP * side * side:
                        continue
                    fs, fx, fy = round(side / k), round(x / k), round(y / k)
                    fx, fy = min(fx, frame.width - fs), min(fy, frame.height - fs)
                    full = (fx, fy, fx + fs, fy + fs)
                    found.append((quick(work.crop(box)), frame, full))
    if not found:
        return (None, None) if with_box else None
    found.sort(key=lambda c: -c[0])
    best = found[0]
    if scorer is None:
        clip = clip_scorer()
        if clip is not None:
            best = max(found[:12], key=lambda c: clip(c[1].crop(c[2])))
    crop = best[1].crop(best[2])
    return (crop, best[2]) if with_box else crop


def save_meal_crop(video, edge_frames, text_boxes, out: Path) -> bool:
    """Used while reading a recipe reel. Never raises: a picture is nice to have."""
    try:
        frames = edge_frames(video)
        crop = meal_crop(frames, [text_boxes(f) for f in frames])
        if crop is None:
            return False
        from .fetch import make_thumb
        make_thumb(crop, out)
        return True
    except Exception:  # noqa: BLE001
        return False


# --- covers, posters and landmark photos for posts already read ----------------------------------------------------

def _download(url: str, out: Path) -> bool:
    from PIL import Image
    from .fetch import make_thumb
    req = urllib.request.Request(url, headers={"User-Agent": CT.UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(5 * 1024 * 1024)
    make_thumb(Image.open(io.BytesIO(data)), out)
    return True


def _post_type(conn, pid: int, off: set[int]) -> str:
    types = {D.effective_type(conn, b["id"]) for b in D.boxes_for_post(conn, pid) if b["id"] not in off}
    return next((t for t in TYPES if t in types), "")


def _bad_picture(e: Exception) -> bool:
    """True for a failure that belongs to this one post (404, a file that is not a picture). A service that says
    "not you" or "not now" (401, 403, 408, 429) is not the post's fault."""
    import urllib.error
    from PIL import UnidentifiedImageError
    if isinstance(e, urllib.error.HTTPError):
        return 400 <= e.code < 500 and e.code not in (401, 403, 408, 429)
    return isinstance(e, (UnidentifiedImageError, ValueError))


def fetch_all(conn: sqlite3.Connection, *, data_dir: Path, should_stop=lambda: False, on_post=None, get=None,
              download=None, lock=None, post=None, failed: set[int] | None = None) -> dict:
    """One pass over every post without a picture. When a service fails (offline, too many requests), only its kind
    of post rests until the next pass; the others carry on. `failed` remembers the posts it failed on between passes:
    they go last, so one post that always fails never blocks the ones behind it."""
    import contextlib
    from . import settings as ST
    lock = lock or contextlib.nullcontext()
    get = get or CT._get
    download = download or _download
    key = ST.tmdb_key(data_dir)
    igdb = ST.igdb_codes(data_dir)
    post = post or CT._post
    out_dir = pics_dir(data_dir)
    with lock:
        off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
        rows = conn.execute("SELECT id, shortcode FROM posts WHERE gone = 0 "
                            "AND id NOT IN (SELECT post_id FROM merges) ORDER BY saved_at DESC").fetchall()
    counts = {"saved": 0, "tried": 0, "error": ""}
    failed = set() if failed is None else failed
    rows = sorted(rows, key=lambda r: r[0] in failed)
    resting: dict[str, str] = {}  # kind of post -> why its service rests until the next pass
    for pid, sc in rows:
        if should_stop():
            break
        out = out_dir / f"{sc}.webp"
        if out.exists():
            continue
        with lock:
            t = _post_type(conn, pid, off)
            if not t or (t == "games" and not all(igdb)):
                continue  # a game waits for the IGDB codes; it is not marked as tried
            if t in resting:
                continue
            f = get_card(conn, pid)["fields"]
            ident = dict(conn.execute("SELECT source, ref FROM identities WHERE post_id = ?", (pid,)).fetchall())
        if t == "places":
            query = f"{CT.norm(f.get('name'))}|{f.get('lat')}|{f.get('lon')}"
        else:
            ref = ident.get("openlibrary") or ident.get("wikidata") or ""
            if t == "books" and not ident.get("openlibrary"):
                ref = f"search:{CT.norm(f.get('writer'))}"
            query = f"{CT.norm(f.get('title'))}|{CT.year_of(f.get('year'))}|{ref}"
        with lock:
            if CT._tried(conn, pid, "picture", query):
                continue
        try:
            if t == "books":
                url = (book_cover(ident["openlibrary"], get) if ident.get("openlibrary") else
                       book_cover_by_title(str(f.get("title") or ""), str(f.get("writer") or ""), get))
            elif t == "games":
                url = game_cover(str(f.get("title") or ""), CT.year_of(f.get("year")), igdb[0], igdb[1], post)
            elif t == "podcasts":
                url = podcast_cover(str(f.get("title") or ""), str(f.get("host") or ""), get)
            elif t == "films_tv":
                url = film_poster(str(f.get("title") or ""), CT.year_of(f.get("year")), str(f.get("kind") or ""),
                                  key, ident.get("wikidata", ""), get)
            else:
                url = landmark_photo(str(f.get("name") or ""), str(f.get("city") or ""), f.get("lat"), f.get("lon"), get)
            if url and download(url, out):
                counts["saved"] += 1
        except Exception as e:  # noqa: BLE001
            if not _bad_picture(e):  # offline, rate-limited or a service down: the next pass carries on
                resting[t] = str(e) or type(e).__name__
                failed.add(pid)
                continue
            # a missing or broken picture for this post only: remember it and go on
        with lock:
            CT._remember(conn, pid, "picture", query)
        failed.discard(pid)
        counts["tried"] += 1
        if on_post:
            on_post(pid)
    counts["error"] = "; ".join(f"{t}: {why}" for t, why in resting.items())
    return counts


RETRY_S = 2 * 60  # a service asked us to slow down: try the rest again this soon
IDLE_S = 30 * 60  # nothing left to look up: look again for newly read posts


def keep_fetching(conn: sqlite3.Connection, *, data_dir: Path, lock=None, should_stop=lambda: False,
                  sleep=time.sleep, fetch=None) -> None:
    """Look for covers for as long as the app is open, so posts read meanwhile get theirs without a restart.
    While a service keeps failing the wait doubles, up to IDLE_S. Every pass that did something is in sorter.log."""
    from .log import LOG
    fetch = fetch or fetch_all
    failed: set[int] = set()
    wait = RETRY_S
    while not should_stop():
        try:
            r = fetch(conn, data_dir=data_dir, lock=lock, should_stop=should_stop, failed=failed)
        except Exception as e:  # noqa: BLE001 - pictures are a bonus
            r = {"saved": 0, "tried": 0, "error": str(e) or type(e).__name__}
        if r["tried"] or r["error"]:
            LOG.info("covers: %s looked up, %s found%s", r["tried"], r["saved"],
                     f", stopped for now: {r['error']}" if r["error"] else "")
        if not r["error"]:
            pause = IDLE_S
        else:
            wait = RETRY_S if r["tried"] else min(wait * 2, IDLE_S)
            pause = wait
        sleep(pause)
