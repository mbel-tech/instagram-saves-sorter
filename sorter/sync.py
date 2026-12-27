"""Read your newest Instagram saves, read-only and slowly, once a week (or when you press Check now).

Only GET requests, with your own Firefox login, read at run time and never stored. It reads your "All saved"
feed from newest to oldest (only that: the collections list is gone from Instagram's web), and stops at the
first page it already knows
(at most MAX_PAGES pages and MAX_REQUESTS requests). On any sign of trouble (a login check, a refusal, an answer
it doesn't recognise) it stops at once and stays paused until you press Resume: no retries, no workarounds.

This goes against Instagram's terms; the user chose it knowing that (decision 2026-12-20).
"""
from __future__ import annotations

import http.client
import json
import os
import random
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config
from .filelock import take_lock
from .export_parser import CollectionEntry, ExportData, SavedPost
from .importer import ImportSummary, import_export

BASE = "https://www.instagram.com"
APP_ID = "936619743392459"  # the id instagram.com's own web page sends
MAX_PAGES = 5               # "All saved" pages, about 20 posts each
MAX_COLLECTION_PAGES = 2    # per collection, only when the feed doesn't say which collections a post is in
MAX_REQUESTS = 30
GAP = (8.0, 20.0)           # seconds between requests
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
SHORTCODE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TROUBLE_MESSAGES = ("checkpoint", "challenge", "login_required", "feedback_required", "consent_required",
                    "please wait", "spam")
MAX_HELD = 5000            # held-back shortcodes remembered, so they don't count as new every week
LOCK_STALE_S = 30 * 60  # a check takes a few minutes at most

PAUSE_HELP = ("Open instagram.com in {browser}, log in and clear any security check it shows, wait a day, "
              "then press Resume.")


OTHER_HELP = ("This is not about your login. Copy this message into the Instagram stuff project so the sorter "
              "can be fixed, then press Resume.")
STEPS = (("/api/v1/collections/list/", "your list of collections"), ("/api/v1/feed/saved/", "your saved feed"),
         ("/api/v1/feed/collection/", "a collection"), ("/api/v1/media/", "a post"))
TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
LOGIN_WORDS = ("login", "log in", "accedi", "accesso", "sign up", "iscriviti")


class Paused(Exception):
    """Instagram showed a sign of trouble: stop now, and wait for the user."""
    help = PAUSE_HELP.format(browser=config.browser_label())


class Odd(Paused):
    """Not a login problem: an address or answer the sorter doesn't know. Still stop, but say so."""
    help = OTHER_HELP


def _step(path: str) -> str:
    return next((name for prefix, name in STEPS if path.startswith(prefix)), "a page")


def _web_page(status: int, path: str, headers_type: str, body: bytes) -> Paused:
    """A non-JSON answer: say what it was, instead of guessing it's a login page."""
    m = TITLE.search(body[:200_000] or b"")
    title = re.sub(r"\s+", " ", m.group(1).decode("utf-8", "replace")).strip()[:80] if m else ""
    what = _step(path)
    seen = f"status {status}" + (f', page title "{title}"' if title else "") + \
           (f", {headers_type}" if headers_type and not title else "")
    from .log import LOG
    LOG.warning("weekly check: %s (%s) answered with a web page: %s, %d bytes", what, path, seen, len(body))
    if status == 404:
        return Odd(f"Instagram has no page at the address for {what} (error 404). Instagram may have moved it.")
    if status >= 500:
        return Odd(f"Instagram had a problem on its side while sending {what} ({seen}).")
    if any(w in title.lower() for w in LOGIN_WORDS):
        return Paused(f"Instagram answered {what} with its login page ({seen}).")
    return Odd(f"Instagram answered {what} with a web page instead of data ({seen}).")


class Budget(Exception):
    """The request budget for this run is spent."""


@dataclass
class SyncResult:
    status: str            # ok | paused | error | busy | off (Settings: no Instagram login)
    new_posts: int = 0
    pages: int = 0
    requests: int = 0
    message: str = ""
    summary: ImportSummary | None = None


# -- the network -------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):  # a redirect (to the login page, usually) is an answer, not a hop
        return None


def load_cookies():
    """Your Instagram login: a cookies.txt file (SORTER_COOKIES) or straight from your browser (config.browser())."""
    path = os.environ.get("SORTER_COOKIES")
    if path:
        import http.cookiejar
        jar = http.cookiejar.MozillaCookieJar(path)
        jar.load(ignore_discard=True, ignore_expires=True)
        return jar
    from yt_dlp.cookies import extract_cookies_from_browser
    return extract_cookies_from_browser(config.browser())


def csrf_from(jar) -> str:
    for c in jar or []:
        if c.name == "csrftoken" and "instagram.com" in (c.domain or ""):
            return c.value
    return ""


def urllib_transport(cookiejar, opener=None):
    """get(url, headers, method="GET") -> (status, location, body). Refuses anything but GET."""
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookiejar), _NoRedirect())

    def get(url: str, headers: dict, method: str = "GET"):
        assert method == "GET", "the sync only ever reads"
        assert url.startswith(BASE + "/api/v1/"), url
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with opener.open(req, timeout=30) as r:
                get.content_type = r.headers.get("Content-Type", "")
                return r.status, r.headers.get("Location", ""), r.read(5_000_000)
        except urllib.error.HTTPError as e:  # 3xx (no redirects followed), 4xx, 5xx
            get.content_type = (e.headers.get("Content-Type", "") if e.headers else "")
            return e.code, e.headers.get("Location", "") if e.headers else "", e.read(200_000) if e.fp else b""
    get.content_type = ""
    return get


class Client:
    def __init__(self, get, csrftoken: str, *, sleep=time.sleep, rand=random.uniform):
        self.get, self.csrftoken, self.sleep, self.rand = get, csrftoken, sleep, rand
        self.requests = 0

    def headers(self) -> dict:
        from . import browser_id
        me = browser_id.identity()  # the same browser name and languages as the Firefox the login comes from
        return {"User-Agent": me["User-Agent"], "Accept": "*/*", "Accept-Language": me["Accept-Language"],
                "X-IG-App-ID": APP_ID, "X-CSRFToken": self.csrftoken, "X-Requested-With": "XMLHttpRequest",
                "Referer": BASE + "/", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}

    def json(self, path: str, params: dict | None = None, *, list_key: str = "items") -> dict:
        from . import fetch as F
        if self.requests >= MAX_REQUESTS:
            raise Budget()
        if self.requests:
            self.sleep(self.rand(*GAP))
        left, why = F.cooldown()
        if left > 0:  # Instagram pushed back earlier: ask it nothing, from any window, until the stop ends
            err = Paused(F.cooldown_message(left, why or "an earlier refusal"))
            err.cooling = True
            raise err
        self.requests += 1
        F.BUDGET.add(1)  # the same count as the reader's, kept on disk
        q = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
        status, location, body = self.get(url, self.headers(), method="GET")
        if status in (401, 403, 429):
            raise Paused(f"Instagram said {status} ({'too many requests' if status == 429 else 'not allowed'}).")
        if 300 <= status < 400:
            where = "a login page" if "login" in (location or "") else \
                "a security check" if "challenge" in (location or "") else "another page"
            raise Paused(f"Instagram sent the request to {where}.")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise _web_page(status, path, str(getattr(self.get, "content_type", "") or ""), body or b"")
        if not isinstance(data, dict):
            raise Paused("Instagram's answer had a shape the sorter doesn't know.")
        msg = str(data.get("message") or "").lower()
        if any(t in msg for t in TROUBLE_MESSAGES) or data.get("checkpoint_url") or data.get("challenge"):
            raise Paused(f"Instagram asked for a check ({msg or 'security check'}).")
        if status != 200 or data.get("status") != "ok":
            raise Paused(f"Instagram answered {status} {msg or data.get('status') or ''}".strip() + ".")
        if not isinstance(data.get(list_key), list):
            raise Paused("Instagram's answer had a shape the sorter doesn't know (it may have changed).")
        return data


# -- reading -----------------------------------------------------------------------------------------------
def _post(item) -> tuple[SavedPost | None, list[str] | None]:
    m = item.get("media") if isinstance(item, dict) else None
    if not isinstance(m, dict):
        return None, None
    code = str(m.get("code") or "")
    if not SHORTCODE.fullmatch(code):
        return None, None
    reel = m.get("product_type") == "clips"
    author = str((m.get("user") or {}).get("username") or "")[:100]
    cids = m.get("saved_collection_ids")
    cids = [str(c) for c in cids] if isinstance(cids, list) else None
    return SavedPost(code, f"{BASE}/{'reel' if reel else 'p'}/{code}/", author, 0), cids


def _parsed(data: dict) -> list[tuple[SavedPost, list[str] | None]]:
    page = [(p, c) for p, c in map(_post, data["items"]) if p]
    if data["items"] and not page:
        raise Paused("Instagram's saved posts came back in a shape the sorter doesn't know (it may have changed).")
    return page


def _read(client: Client, known) -> tuple[list[tuple[SavedPost, list[str] | None]], list[tuple[str, list[str]]],
                                          int, str]:
    """Read only the "All saved" feed, newest first. Instagram's web retired the collections list and the
    collection feeds (404 since about November 2026); the saved feed still answers and says, for each post, the
    ids of the collections it is in. -> (new posts with their collection ids, newest first; (shortcode, ids) of
    posts you already have, to learn which id is which box; feed pages; note)."""
    new: list[tuple[SavedPost, list[str] | None]] = []
    hints: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    pages, note = 0, ""
    try:
        max_id = None
        while pages < MAX_PAGES:
            from . import fetch as F
            if pages and F.BUDGET.wait_seconds() > 0:  # the reader used this hour's or day's requests
                raise Budget()
            data = client.json("/api/v1/feed/saved/posts/", {"max_id": max_id})
            pages += 1
            page = _parsed(data)
            for p, cids in page:
                if p.shortcode in seen:
                    continue
                seen.add(p.shortcode)
                if known(p.shortcode):
                    if cids:
                        hints.append((p.shortcode, cids))
                else:
                    new.append((p, cids))
            if all(known(p.shortcode) for p, _ in page) or not data.get("more_available") \
                    or not data.get("next_max_id"):
                break
            max_id = data["next_max_id"]
    except Budget:
        note = " Stopped early to keep the pace slow; the rest comes next week."
    except Paused as e:
        e.partial = (new, hints, pages, "")  # keep what was read before the trouble
        raise
    return new, hints, pages, note


def learn_ids(conn: sqlite3.Connection, ids: dict[str, str], hints: list[tuple[str, list[str]]]) -> dict[str, str]:
    """Work out which Instagram collection id is which of your boxes, from posts you already have: an id that
    is on a post in only one box (after the ids already known are taken out) is that box. No request to
    Instagram. Returns the new {id: box name} pairs it found."""
    names_of: dict[str, set[str]] = {}
    for code, _ in hints:
        rows = conn.execute(
            "SELECT c.name FROM posts p JOIN post_collections pc ON pc.post_id = p.id "
            "JOIN collections c ON c.id = pc.collection_id WHERE p.shortcode = ? AND c.source = 'instagram' "
            "UNION SELECT c.name FROM posts p JOIN hidden_memberships h ON h.post_id = p.id "
            "JOIN collections c ON c.id = h.collection_id WHERE p.shortcode = ? AND c.source = 'instagram'",
            (code, code)).fetchall()
        names_of[code] = {r[0] for r in rows}
    found: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        known_ids = {**ids, **found}
        taken = set(known_ids.values())
        cand: dict[str, set[str]] = {}
        for code, cids in hints:
            left = [c for c in cids if c not in known_ids]
            if not left:
                continue
            names = names_of.get(code, set()) - {known_ids[c] for c in cids if c in known_ids}
            for c in left:
                cand[c] = cand[c] & names if c in cand else set(names)
        for c, names in cand.items():
            names -= taken
            if len(names) == 1:
                found[c] = names.pop()
                changed = True
                break  # take one at a time, then look again with it known
    ids.update(found)
    return found


COLLECTION_URL = re.compile(r"instagram\.com/[A-Za-z0-9._]+/saved/([^/?#]+)/(\d{5,30})/?")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def teach(conn: sqlite3.Connection, data_dir: Path, url: str) -> str:
    """You paste a collection's address from instagram.com (…/saved/<name>/<id>/): the sorter notes which box
    that id is. No request to Instagram. Returns one sentence for you."""
    m = COLLECTION_URL.search(url or "")
    if not m:
        return f"That isn't a collection address. It looks like instagram.com/you/saved/altri-posti/1803…/ ({url})."
    slug, cid = urllib.parse.unquote(m.group(1)), m.group(2)
    names = [r[0] for r in conn.execute("SELECT name FROM collections WHERE source = 'instagram' AND parent_id IS NULL "
                                        "UNION SELECT name FROM collections WHERE source = 'instagram'")]
    hits = sorted({n for n in names if _slug(n) == _slug(slug)})
    if len(hits) != 1:
        return (f"No box matches \"{slug}\"." if not hits else f"More than one box matches \"{slug}\": "
                + ", ".join(hits) + ".") + " Nothing changed."
    st = load_state(data_dir)
    ids = dict(st["ids"])
    ids = {k: v for k, v in ids.items() if v != hits[0]}  # one id per box: the address you paste wins
    ids[cid] = hits[0]
    _save_state(data_dir, st["paused"], st["message"], held=st["held"], ids=ids)
    return f"{hits[0]} is collection {cid}. New saves in it go there from the next check."


# -- state -------------------------------------------------------------------------------------------------
def _state_path(data_dir: Path) -> Path:
    return Path(data_dir) / "sync.json"


def load_state(data_dir: Path) -> dict:
    """Paused unless the state file says otherwise. If it can't be read, that counts as paused (fail closed)."""
    p = _state_path(data_dir)
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return {"paused": False, "message": "", "counts": {}, "held": {}, "ids": {}}
    except (OSError, ValueError) as e:
        return {"paused": True, "counts": {}, "held": {}, "ids": {},
                "message": f"Paused: the sorter couldn't read {p.name} ({e}). Press Resume to start fresh."}
    counts = st.get("counts") if isinstance(st.get("counts"), dict) else {}
    held = st.get("held") if isinstance(st.get("held"), dict) else {}
    ids = st.get("ids") if isinstance(st.get("ids"), dict) else {}
    return {"paused": bool(st.get("paused")), "message": str(st.get("message") or ""), "counts": counts,
            "held": {str(k): v for k, v in held.items() if isinstance(v, dict)},
            "ids": {str(k): str(v) for k, v in ids.items() if isinstance(v, str)}}


def _save_state(data_dir: Path, paused: bool, message: str = "", counts: dict | None = None,
                held: dict | None = None, ids: dict | None = None) -> None:
    p = _state_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
        old = old if isinstance(old, dict) else {}
    except (OSError, ValueError):
        old = {}
    counts = counts if counts is not None else (old.get("counts") or {})
    held = held if held is not None else (old.get("held") if isinstance(old.get("held"), dict) else {})
    ids = ids if ids is not None else (old.get("ids") if isinstance(old.get("ids"), dict) else {})
    held = dict(list(held.items())[-MAX_HELD:])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"paused": paused, "message": message, "counts": counts, "held": held,
                               "ids": ids}), encoding="utf-8")
    os.replace(tmp, p)


def resume(data_dir: Path) -> None:
    _save_state(data_dir, False)


def _take_lock(data_dir: Path) -> Path | None:
    return take_lock(Path(data_dir) / "sync.lock", LOCK_STALE_S)


def last_run(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT started_at, finished_at, status, new_posts, pages, message FROM sync_runs "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    return dict(zip(("started_at", "finished_at", "status", "new_posts", "pages", "message"), row)) if row else None


# -- the run -----------------------------------------------------------------------------------------------
def run_sync(conn: sqlite3.Connection, data_dir: Path, *, client: Client | None = None, lock=None) -> SyncResult:
    """One check for new saves. Never raises for Instagram or network trouble: the result says what happened."""
    import contextlib
    lock = lock or contextlib.nullcontext()
    data_dir = Path(data_dir)
    from . import settings as ST
    if not ST.login_on(data_dir):
        return SyncResult("off", message=ST.LOGIN_OFF)
    st = load_state(data_dir)
    if st["paused"]:
        return SyncResult("paused", message=st["message"] or "Paused. " + PAUSE_HELP.format(browser=config.browser_label()))
    held = _take_lock(data_dir)
    if held is None:
        return SyncResult("busy", message="A check for new saves is already running.")
    started = int(time.time())
    from .backup import backup_conn
    with lock:
        backup_conn(conn, "weekly-check")
    result = SyncResult("error", message="Stopped by an unexpected error.")
    run_id = None
    try:
        with lock:
            with conn:
                run_id = conn.execute("INSERT INTO sync_runs (started_at, status) VALUES (?, 'running')",
                                      (started,)).lastrowid
        result = _run(conn, data_dir, client, lock, st["held"], st["ids"])
        return result
    finally:
        try:
            if run_id is not None:
                with lock:
                    with conn:
                        conn.execute("UPDATE sync_runs SET finished_at=?, status=?, new_posts=?, pages=?, message=? "
                                     "WHERE id=?", (int(time.time()), result.status, result.new_posts,
                                                    result.pages, result.message, run_id))
        finally:
            held.unlink(missing_ok=True)


def _run(conn, data_dir, client, lock, held_before: dict, ids: dict) -> SyncResult:
    try:
        if client is None:
            jar = load_cookies()
            token = csrf_from(jar)
            if not token:
                return SyncResult("error", message=f"You're not logged in to Instagram in {config.browser_label()}. Log in there, "
                                                   "then press Check now.")
            client = Client(urllib_transport(jar), token)
    except Exception as e:  # Firefox missing, profile locked, cookies.txt unreadable
        return SyncResult("error", message=f"Could not read your Instagram login from {config.browser_label()}: {e}")

    def known(code: str) -> bool:
        if code in held_before:
            return True
        with lock:
            return conn.execute("SELECT 1 FROM posts WHERE shortcode = ?", (code,)).fetchone() is not None

    paused_msg = ""
    new_items, hints, pages, note = [], [], 0, ""
    try:
        new_items, hints, pages, note = _read(client, known)
    except Paused as e:
        paused_msg = f"Paused: {e} {e.help}"
        if not isinstance(e, Odd) and not getattr(e, "cooling", False):  # a real push-back: the long stop too
            from . import fetch as F
            F.start_cooldown(str(e)[:200])
        new_items, hints, pages, note = getattr(e, "partial", (new_items, hints, pages, note))
    except (OSError, http.client.HTTPException) as e:  # no internet, timeouts, cut-off answers: next time
        return SyncResult("error", requests=client.requests,
                          message=f"Could not reach Instagram ({e}). It will try again next time.")
    except Exception as e:  # anything unexpected: stop, and wait for you, rather than guess
        paused_msg = f"Paused: something unexpected happened while reading Instagram ({type(e).__name__}: {e}). " \
                     + PAUSE_HELP.format(browser=config.browser_label())
    ids = dict(ids)
    with lock:
        learn_ids(conn, ids, hints)
    # posts held back on earlier checks come first in line again (older than this week's new ones)
    with lock:
        waiting = [(SavedPost(code, str(h.get("url") or ""), str(h.get("author") or ""), 0), h.get("cids"))
                   for code, h in held_before.items()
                   if SHORTCODE.fullmatch(code) and str(h.get("url") or "").startswith(BASE + "/")
                   and conn.execute("SELECT 1 FROM posts WHERE shortcode = ?", (code,)).fetchone() is None]
    now = int(time.time())
    posts: list[SavedPost] = []
    boxes: dict[str, list[SavedPost]] = {}
    held: dict[str, dict] = {}
    for i, (p, cids) in enumerate(new_items + waiting):
        p = SavedPost(p.shortcode, p.url, p.author, p.saved_at or now - i)
        if cids is not None and all(c in ids for c in cids):  # no box, or only boxes the sorter knows
            posts.append(p)
            for c in cids:
                boxes.setdefault(ids[c], []).append(p)
        else:  # in a box the sorter can't name yet (it may be Leave alone or hidden), or Instagram didn't say
            held[p.shortcode] = {"url": p.url, "author": p.author, "cids": cids}
    summary = None
    new = 0
    if posts:
        with lock:
            summary = import_export(conn, ExportData(posts, [CollectionEntry(n, None, ps) for n, ps in boxes.items()]))
        new = summary.new_posts
    if held:
        note = (f" {len(held)} new save{'s are' if len(held) != 1 else ' is'} in an Instagram collection the sorter "
                "can't name yet, so they wait. They come in once it learns that collection (from posts you already "
                "have), or with your next export.") + note
    from .log import LOG
    LOG.info("weekly check: %s, %d requests, %d pages, %d new, %d waiting, %d collections known",
             "paused" if paused_msg else "ok", client.requests, pages, new, len(held), len(ids))
    if paused_msg:
        LOG.warning("weekly check: %s", paused_msg)
        _save_state(data_dir, True, paused_msg + note, held=held, ids=ids)
        return SyncResult("paused", new, pages, client.requests, paused_msg + note, summary)
    _save_state(data_dir, False, "", held=held, ids=ids)
    msg = (f"{new} new save{'s' if new != 1 else ''}." if new else "No new saves.") + note
    return SyncResult("ok", new, pages, client.requests, msg, summary)
