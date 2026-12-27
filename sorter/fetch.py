"""Download one saved post (video or photos, caption, comments) on this computer, slowly."""
import json
import os
import random
import re
import threading
import time
import urllib.request

from . import browser_id, config
from dataclasses import dataclass, field
from pathlib import Path

VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_COMMENTS = 300


class MissingExtra(RuntimeError):
    """An optional library for the AI step is not installed."""


class FetchError(RuntimeError):
    pass


class LoginTrouble(FetchError):
    """Instagram turned us away (login check, too many requests): stop the run at once, ask nothing more."""


# Clear signs Instagram is pushing back. yt-dlp's "rate-limit reached or login required" line is left out
# on purpose: it also comes back for deleted and private posts, which the photo path tells apart.
TROUBLE = ("http error 401", "http error 403", "http error 429", "too many requests", "checkpoint",
           "challenge_required", "please wait a few minutes")


def need(module: str, extra: str = "ai"):
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError as e:
        raise MissingExtra(f"{module} is not installed. Run: py -m pip install -e .[{extra}]") from e


@dataclass
class Fetched:
    caption: str = ""
    comments: list[dict] = field(default_factory=list)
    video: Path | None = None
    images: list[Path] = field(default_factory=list)
    thumb_src: Path | None = None


WAITED = threading.local()  # seconds this thread slept for the Instagram gap; the reader logs it per post


def waited() -> float:
    """Seconds this thread spent waiting for the Instagram gap since the last call, then starts again at 0."""
    s, WAITED.s = getattr(WAITED, "s", 0.0), 0.0
    return s


class RateLimiter:
    """At most one Instagram post every SORTER_FETCH_GAP seconds (default 12), plus up to a quarter more."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep, jitter=random.uniform):
        self.clock, self.sleep, self.jitter = clock, sleep, jitter
        self.last: float | None = None
        self.lock = threading.Lock()

    def wait(self) -> None:
        gap = float(os.environ.get("SORTER_FETCH_GAP", "12"))
        with self.lock:
            now = self.clock()
            if self.last is not None:
                due = self.last + gap + self.jitter(0, gap / 4)
                if now < due:
                    self.sleep(due - now)
                    WAITED.s = getattr(WAITED, "s", 0.0) + (due - now)
            self.last = self.clock()


def pace_file() -> Path:
    """Where the Instagram request times and any push-back stop are kept, so a restart forgets neither."""
    env = os.environ.get("SORTER_PACE_FILE")
    return Path(env) if env else config.data_dir() / "instagram-pace.json"


def _read_pace(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_pace(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def usual_limits() -> tuple[int, int]:
    return int(os.environ.get("SORTER_HOURLY_REQUESTS", "180")), int(os.environ.get("SORTER_DAILY_REQUESTS", "2500"))


def public_limits() -> tuple[int, int]:
    """(requests an hour, a day) for reading without a login. Instagram publishes no limit; 100 and 1,000 are a
    cautious choice, about half of the 200 an hour people report. Never above the usual limits."""
    hour, day = usual_limits()
    return (min(hour, int(os.environ.get("SORTER_PUBLIC_HOURLY_REQUESTS", "100"))),
            min(day, int(os.environ.get("SORTER_PUBLIC_DAILY_REQUESTS", "1000"))))


class RequestBudget:
    """Logged-in Instagram requests in the last hour and day. The reader rests when either is spent:
    SORTER_HOURLY_REQUESTS (default 180) and SORTER_DAILY_REQUESTS (default 2500).

    With a path (the app's BUDGET uses pace_file()), the times live in a file: a restart, a second window
    and the weekly check all count against the same budget. Before, each start began again at zero."""

    def __init__(self, clock=time.time, path=None):
        self.clock = clock
        self.path = path  # a Path, a function that returns one, or None (in memory only)
        self.times: list[float] = []
        self.lock = threading.Lock()

    def _where(self) -> Path | None:
        return self.path() if callable(self.path) else self.path

    def _load(self, now: float) -> list[float]:
        where = self._where()
        if where is None:
            return [t for t in self.times if now - t < 86400]
        raw = _read_pace(where).get("times")
        return [float(t) for t in raw or [] if isinstance(t, (int, float)) and 0 <= now - t < 86400]

    def add(self, n: int = 1) -> None:
        with self.lock:
            now = self.clock()
            self.times = self._load(now) + [now] * n
            where = self._where()
            if where is not None:
                data = _read_pace(where)
                data["times"] = self.times
                try:
                    _write_pace(where, data)
                except OSError as e:  # the count is still kept in memory for this run
                    from .log import LOG
                    LOG.warning("could not save the Instagram request count to %s: %s", where, e)

    def used(self) -> tuple[int, int]:
        """(requests in the last hour, requests in the last day)."""
        with self.lock:
            now = self.clock()
            day = self._load(now)
            return sum(1 for t in day if now - t < 3600), len(day)

    def wait_seconds(self, limits: tuple[int, int] | None = None) -> float:
        """0 when a post may go now, else how long until the hourly or daily budget has room again.
        limits: (an hour, a day) when they are lower than the usual ones (public_limits())."""
        hour, day = limits or usual_limits()
        with self.lock:
            now = self.clock()
            last_day = sorted(self._load(now))
            last_hour = [t for t in last_day if now - t < 3600]
            wait = 0.0
            # leave room for the 2-3 requests the next post may need
            if len(last_hour) + 3 > hour and last_hour:
                wait = max(wait, last_hour[min(len(last_hour) - 1, len(last_hour) + 3 - hour - 1)] + 3600 - now)
            if len(last_day) + 3 > day and last_day:
                wait = max(wait, last_day[min(len(last_day) - 1, len(last_day) + 3 - day - 1)] + 86400 - now)
            return max(0.0, wait)


# -- the stop after a push-back --------------------------------------------------------------------------
def pushback_hours() -> float:
    return float(os.environ.get("SORTER_PUSHBACK_HOURS", "24"))


def cooldown(clock=time.time) -> tuple[float, str]:
    """(seconds left, why) of the stop after Instagram pushed back; (0, "") when there is none."""
    data = _read_pace(pace_file())
    try:
        until = float(data.get("cooldown_until") or 0)
    except (TypeError, ValueError):
        until = 0.0
    left = until - clock()
    return (left, str(data.get("cooldown_reason") or "")) if left > 0 else (0.0, "")


def start_cooldown(reason: str, clock=time.time) -> float:
    """Instagram pushed back: no request to Instagram from any part of the sorter for pushback_hours(),
    kept in a file so a restart, Resume or Understand all can't cut it short. Returns the end time."""
    hours = pushback_hours()
    if hours <= 0:
        return 0.0
    path = pace_file()
    data = _read_pace(path)
    until = clock() + hours * 3600
    try:
        until = max(until, float(data.get("cooldown_until") or 0))
    except (TypeError, ValueError):
        pass
    data.update(cooldown_until=until, cooldown_reason=str(reason)[:500], cooldown_started=clock())
    from .log import LOG
    try:
        _write_pace(path, data)
    except OSError as e:
        LOG.warning("could not save the Instagram stop to %s: %s", path, e)
    LOG.warning("instagram: pushed back (%s). No requests to Instagram until %s.", reason,
                time.strftime("%Y-%m-%d %H:%M", time.localtime(until)))
    return until


def cooldown_message(left: float, reason: str) -> str:
    until = time.strftime("%a %H:%M", time.localtime(time.time() + left))
    hours = left / 3600
    return (f"Instagram pushed back ({reason}). The sorter asks Instagram nothing until {until} "
            f"(about {hours:.0f} h from now), even after a restart. Then start it again.")


def check_cooldown() -> None:
    """Raise LoginTrouble while the push-back stop runs. Called before every request to Instagram."""
    left, reason = cooldown()
    if left > 0:
        err = LoginTrouble(cooldown_message(left, reason or "an earlier refusal"))
        err.cooling = True
        raise err


def pushed_back(message: str, reason: str) -> "LoginTrouble":
    """A LoginTrouble for a real push-back, with the stop started."""
    start_cooldown(reason)
    return LoginTrouble(message)


def check_login() -> None:
    """Raise LoginTrouble while "Instagram login" is off in Settings. Called before your login is used."""
    from . import settings as ST
    if not ST.login_on(config.data_dir()):
        err = LoginTrouble(ST.LOGIN_OFF)
        err.login_off = True
        raise err


_limiter = RateLimiter()
BUDGET = RequestBudget(path=pace_file)


# Held for the whole of every logged-in Instagram exchange, so requests never overlap, even while the
# reader finishes one post in the background or you press "Understand this post" during a run.
IG_LOCK = threading.RLock()


def wait_turn() -> None:
    check_cooldown()
    _limiter.wait()
    check_cooldown()  # the stop may have started in another window while this one waited


class _QuietLog:
    """yt-dlp prints its own ERROR lines even when quiet; the sorter reports problems itself."""
    def debug(self, msg):
        pass
    info = warning = error = debug


def ydl_options(dest: Path) -> dict:
    opts = {
        "paths": {"home": str(dest)},
        "outtmpl": "%(playlist_index|0)s.%(ext)s",
        "format": "best[height<=720]/best",
        "writethumbnail": True,
        "getcomments": True,
        "ignore_no_formats_error": True,
        # yt-dlp would send its own browser name: use your Firefox's, so the login is seen from one browser
        "http_headers": dict(browser_id.identity()),
        "noplaylist": False,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 2,
        "socket_timeout": 30,
        "max_filesize": 300 * 1024 * 1024,
        "sleep_interval_requests": 1,
        "logger": _QuietLog(),
    }
    cookies = os.environ.get("SORTER_COOKIES")
    if cookies:
        opts["cookiefile"] = cookies
    else:
        opts["cookiesfrombrowser"] = (config.browser(),)
    return opts


def _comments(info: dict) -> list[dict]:
    raw = info.get("comments") or []
    if not raw:
        for e in info.get("entries") or []:
            if e and e.get("comments"):
                raw = e["comments"]
                break
    out = []
    for c in raw[:MAX_COMMENTS]:
        text = (c.get("text") or "").strip()
        if text:
            out.append({"id": str(c.get("id") or len(out)), "text": text[:500], "author": c.get("author") or "",
                        "likes": int(c.get("like_count") or 0)})
    return out


def fetch_post(shortcode: str, url: str, dest: Path, *, ydl_factory=None, kind: str = "",
               comments: bool = True) -> Fetched:
    check_login()
    with IG_LOCK:
        return _fetch_post(shortcode, url, dest, ydl_factory=ydl_factory, kind=kind, comments=comments)


def _fetch_post(shortcode: str, url: str, dest: Path, *, ydl_factory=None, kind: str = "",
                comments: bool = True) -> Fetched:
    """Download one post into dest. Waits its turn so Instagram sees a slow, human pace.
    kind "p" (a photo or carousel link in the export) goes straight to the photo reader; comments=False
    leaves the comments out (one request fewer)."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "p" and ydl_factory is None:
        wait_turn()
        try:
            return fetch_photos(shortcode, dest, comments=comments)
        except FetchError as e:
            if isinstance(e, LoginTrouble) or getattr(e, "empty", False):
                raise
            from .log import LOG
            LOG.warning("photo reader could not read %s (%s); trying yt-dlp", shortcode, e)
    if ydl_factory is None:
        ydl_factory = need("yt_dlp").YoutubeDL
    wait_turn()
    BUDGET.add(2 if comments else 1)
    try:
        opts = ydl_options(dest)
        opts["getcomments"] = comments
        with ydl_factory(opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
    except Exception as e:  # yt-dlp raises DownloadError and friends
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
        if any(t in msg.lower() for t in TROUBLE):  # don't send Instagram more requests after a push-back
            raise pushed_back(f"Instagram turned the sorter away ({msg}). Open Instagram in {config.browser_label()}, check you "
                              "are still logged in and nothing asks you to confirm it's you. "
                              f"The sorter waits {pushback_hours():.0f} h before it asks Instagram anything again.",
                              msg[:200]) from e
        # Photo posts (yt-dlp only does videos) and posts yt-dlp can't open: ask Instagram's own page.
        # It also tells a deleted or private post apart from a login problem.
        try:
            return fetch_photos(shortcode, dest, comments=comments)
        except FetchError as e2:
            if getattr(e2, "empty", False) or any(t in msg.lower() for t in NO_VIDEO):
                raise
            raise FetchError(f"Could not download {shortcode}: {msg}. Check that you are logged in to Instagram "
                             f"in {config.browser_label()} (or set SORTER_COOKIES to a cookies.txt file), then try again.") from e
    files = sorted(p for p in dest.iterdir() if p.is_file())
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXTS]
    images = [p for p in files if p.suffix.lower() in IMAGE_EXTS]
    caption = info.get("description") or next((e.get("description") for e in info.get("entries") or []
                                              if e and e.get("description")), "") or ""
    if not (caption.strip() or videos or images):
        raise FetchError(f"Nothing could be read from {shortcode}: no caption, video or photo came back. "
                         "It may be private or deleted.")
    return Fetched(caption=caption, comments=_comments(info), video=videos[0] if videos else None,
                   images=images, thumb_src=images[0] if images else None)


NO_VIDEO = ("no video formats found", "there is no video in this post", "no video in this post")
MAX_PHOTOS = 6
GONE = ("answered 404", "answered 400 media not found", "media not found", "not found", "invalid media_id",
        "media_not_found")
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_CDN_RE = re.compile(r"^https://[a-z0-9.-]+\.(cdninstagram\.com|fbcdn\.net)/")


def media_id(shortcode: str) -> str:
    """Instagram's numeric media id from a post's shortcode (the two are the same number)."""
    n = 0
    for ch in shortcode[:11]:  # longer codes carry a suffix that is not part of the id
        n = n * 64 + _ALPHABET.index(ch)
    return str(n)


def _best(cands) -> str:
    cands = [c for c in cands or [] if isinstance(c, dict) and _CDN_RE.match(str(c.get("url") or ""))]
    if not cands:
        return ""
    small = [c for c in cands if int(c.get("width") or 0) <= 1080] or cands
    return str(max(small, key=lambda c: int(c.get("width") or 0))["url"])


def _download(url: str, out: Path, limit: int = 300 * 1024 * 1024, opener=None) -> Path | None:
    if not _CDN_RE.match(url):
        return None
    opener = opener or urllib.request.build_opener()
    with opener.open(urllib.request.Request(url, headers=browser_id.identity()), timeout=60) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        return None
    out.write_bytes(data)
    return out


def _trouble(e, message: str) -> "LoginTrouble":
    """Stop the run. A real push-back (refusal, login page, security check) also starts the long stop;
    an answer the sorter doesn't know (S.Odd) or the stop itself doesn't."""
    from . import sync as S
    if getattr(e, "cooling", False):
        return LoginTrouble(str(e))
    if isinstance(e, S.Odd):
        return LoginTrouble(message + " Then try again.")
    return pushed_back(message + f" The sorter waits {pushback_hours():.0f} h before it asks Instagram anything again.",
                       str(e)[:200])


def _photo_client():
    check_login()
    from . import sync as S
    jar = S.load_cookies()
    return S.Client(S.urllib_transport(jar), S.csrf_from(jar))


def _comment_list(com) -> list[dict]:
    out = []
    for c in (com or [])[:MAX_COMMENTS]:
        text = str((c or {}).get("text") or "").strip()
        if text:
            out.append({"id": str(c.get("pk") or len(out)), "text": text[:500],
                        "author": str((c.get("user") or {}).get("username") or ""),
                        "likes": int(c.get("comment_like_count") or 0)})
    return out


def fetch_comments(shortcode: str, *, client=None) -> list[dict]:
    """One read-only request for a post's comments, asked only when Claude needs them to name the thing."""
    check_login()
    with IG_LOCK:
        return _fetch_comments(shortcode, client=client)


def _fetch_comments(shortcode: str, *, client=None) -> list[dict]:
    from . import sync as S
    wait_turn()
    try:
        client = client or _photo_client()
        com = client.json(f"/api/v1/media/{media_id(shortcode)}/comments/", {"can_support_threading": "true"},
                          list_key="comments")["comments"]
    except S.Paused as e:
        if any(t in str(e).lower() for t in GONE):
            return []
        raise _trouble(e, f"Instagram turned the sorter away ({e}). Open Instagram in {config.browser_label()}, check you "
                          "are still logged in and nothing asks you to confirm it's you.") from e
    except Exception as e:  # noqa: BLE001 - cookies, network, an answer with another shape
        raise FetchError(f"Could not read the comments of {shortcode}: {type(e).__name__}: {e}") from e
    return _comment_list(com)


def fetch_photos(shortcode: str, dest: Path, *, client=None, download=None, comments: bool = True) -> "Fetched":
    """Read a photo or carousel post the way instagram.com's own page does: two read-only requests
    (the post, its comments) with your Firefox login, then its pictures from Instagram's image servers."""
    from . import sync as S
    download = download or _download
    try:
        if client is None:
            client = _photo_client()
        mid = media_id(shortcode)
        info = client.json(f"/api/v1/media/{mid}/info/")
        if not info["items"]:
            err = FetchError(f"{shortcode} is gone: it was deleted or made private.")
            err.empty = True
            raise err
        item = info["items"][0]
        com = []
        if comments:
            try:
                com = client.json(f"/api/v1/media/{mid}/comments/", {"can_support_threading": "true"},
                                  list_key="comments")["comments"]
            except S.Paused:
                raise
            except Exception:  # noqa: BLE001 - comments are a bonus
                com = []
    except S.Paused as e:
        if any(t in str(e).lower() for t in GONE):
            err = FetchError(f"{shortcode} is gone: it was deleted or made private.")
            err.empty = True
            raise err from e
        raise _trouble(e, f"Could not read the post {shortcode}: {e} Open Instagram in {config.browser_label()}, check "
                          "you are still logged in and nothing asks you to confirm it's you.") from e
    except FetchError:
        raise
    except Exception as e:  # noqa: BLE001 - cookies, network, an answer with another shape
        raise FetchError(f"Could not read the photo post {shortcode}: {type(e).__name__}: {e}") from e
    caption = str(((item.get("caption") or {}) if isinstance(item.get("caption"), dict) else {}).get("text") or "")
    parts = item.get("carousel_media") or [item]
    images, video = [], None
    for i, m in enumerate(parts[:MAX_PHOTOS]):
        if not isinstance(m, dict):
            continue
        try:
            if video is None and m.get("video_versions"):
                v = _best(m["video_versions"])
                video = download(v, dest / f"{i}.mp4") if v else None
            u = _best((m.get("image_versions2") or {}).get("candidates"))
            got = download(u, dest / f"{i}.jpg") if u else None
            if got:
                images.append(got)
        except Exception:  # noqa: BLE001 - one picture that won't load doesn't sink the post
            continue
    comment_list = _comment_list(com)
    if not (caption.strip() or images or video):
        err = FetchError(f"Nothing could be read from {shortcode}: no caption, video or photo came back. "
                         "It may be private or deleted.")
        err.empty = True
        raise err
    return Fetched(caption=caption, comments=comment_list, video=video, images=images,
                   thumb_src=images[0] if images else None)


BIG_WIDTH = 1080  # the scrapbook's copy: enough for a stamp cut from a corner of the photo


def make_thumb(src, out: Path, width: int = 320, quality: int = 70) -> Path:
    """A small WebP for lists and the phone dashboard. src is a path or a PIL image."""
    Image = need("PIL.Image")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    im = src if hasattr(src, "convert") else Image.open(src)
    try:
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)))
        tmp = out.with_suffix(".tmp")
        im.save(tmp, "WEBP", quality=quality)
        os.replace(tmp, out)
    finally:
        im.close()
    return out
