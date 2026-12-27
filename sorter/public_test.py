"""`py -m sorter try-public`: how much of your saved public posts can be read with no Instagram account at all?

A small test, nothing more. It picks up to 20 random saves, opens each one the way a visitor without an account
would, and counts how many give speech, on-screen text, photos and comments. No login is read or sent, nothing
goes to Claude, and no post, card or box changes. Leave alone and hidden boxes are never picked.

It keeps the sorter's slow pace and request count, and stops at the first refusal.
"""
from __future__ import annotations

import random
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import browser_id, config
from . import db as D
from . import fetch as F
from . import media_text as M
from . import pipeline as PL
from .filelock import take_lock, touch

MAX_POSTS = 20
REEL_SHARE = 0.6         # about the share of reels in a real library
REQUESTS_PER_POST = 3    # yt-dlp asks whether the post is open, then for its data, then for its page
LOCK_STALE_S = 20 * 60   # the same as the reader's (runner.READER_LOCK_STALE_S)
STOP_AFTER_CLOSED = 6    # this many posts in a row that don't open: the answer is clear, ask nothing more
REFUSED = F.TROUBLE + ("rate-limit", "redirected to the login page")


@dataclass
class Look:
    """What one post gave."""
    code: str
    reel: bool
    opened: bool = False
    caption: bool = False
    video: bool = False
    speech: bool = False
    screen: bool = False
    photos: int = 0
    comments: int = 0
    comments_total: int | None = None  # how many Instagram says the post has
    why: str = ""


@dataclass
class Result:
    looks: list[Look] = field(default_factory=list)
    picked: int = 0
    stopped: str = ""
    notes: list[str] = field(default_factory=list)


def is_reel(url: str) -> bool:
    return "/reel/" in url or "/reels/" in url or "/tv/" in url


def pick(conn, n: int = MAX_POSTS, rng=random) -> list[dict]:
    """n random saves, reels and photo posts mixed. Never a post that is in a Leave alone or hidden box, even
    if it is in another box too; nor posts already known to be gone."""
    closed = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    skip = {pid for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections") if cid in closed}
    gone, wait = PL.waiting_ids(conn)
    from .my_films import own_ids
    skip |= gone | wait | own_ids(conn) | {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    from .importer import ensure_export_meta
    ensure_export_meta(conn)
    kinds = dict(conn.execute("SELECT post_id, kind FROM export_meta WHERE kind != ''"))
    # saves from an export are stored as /p/ (only weekly-check saves keep /reel/): the export says which are reels
    posts = [{"id": i, "shortcode": c, "url": u, "reel": kinds[i] == "reel" if i in kinds else is_reel(u)}
             for i, c, u in conn.execute("SELECT id, shortcode, url FROM posts ORDER BY id") if i not in skip]
    reels = [p for p in posts if p["reel"]]
    others = [p for p in posts if not p["reel"]]
    rng.shuffle(reels)
    rng.shuffle(others)
    want = min(round(n * REEL_SHARE), len(reels))
    out = reels[:want] + others[:n - want]
    out += reels[want:want + n - len(out)]  # too few photo posts: fill up with reels
    rng.shuffle(out)
    return out


def options() -> dict:
    """yt-dlp without any account: no cookies file and no browser login, whatever the sorter's settings say."""
    return {
        "http_headers": dict(browser_id.identity()),
        "ignore_no_formats_error": True,  # a photo post has no video, and that is fine
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 0,
        "extractor_retries": 0,
        "socket_timeout": 30,
        "sleep_interval_requests": 1,
        "logger": F._QuietLog(),
    }


def _video_url(info: dict) -> str:
    """One file with picture and sound, 720p or less when there is one."""
    good = [f for f in info.get("formats") or [] if f.get("url") and f.get("vcodec") != "none"
            and not str(f.get("format_id") or "").startswith("dash")]
    good = [f for f in good if f.get("acodec") != "none"] or good  # a silent video still has on-screen text
    small = [f for f in good if min(f.get("width") or 0, f.get("height") or 0) <= 720] or good
    return max(small, key=lambda f: f.get("height") or 0)["url"] if small else ""


def _picture_url(info: dict) -> str:
    return next((t["url"] for t in reversed(info.get("thumbnails") or []) if t.get("url")), "")


def look(post: dict, info: dict, dest: Path, *, download, transcribe, keyframes, ocr, notes: list[str]) -> Look:
    """Download what the open page offers and try speech and on-screen text on this computer."""
    out = Look(post["shortcode"], post.get("reel", is_reel(post["url"])), opened=True)
    parts = [e for e in info.get("entries") or [] if e] or [info]
    out.caption = bool((info.get("description") or "").strip())
    out.comments = len([c for c in info.get("comments") or parts[0].get("comments") or []
                        if (c.get("text") or "").strip()])
    out.comments_total = info.get("comment_count")
    video, pictures = None, []
    for i, part in enumerate(parts[:F.MAX_PHOTOS]):
        try:
            v = _video_url(part)
            if v:
                video = video or download(v, dest / f"{i}.mp4")
            else:
                u = _picture_url(part)
                got = download(u, dest / f"{i}.jpg") if u else None
                if got:
                    pictures.append(got)
        except Exception as e:  # noqa: BLE001 - one file that won't load doesn't end the test
            out.why = f"a file did not download ({type(e).__name__})"
    out.video, out.photos = video is not None, len(pictures)

    def attempt(what, fn, empty):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - say it once, keep counting the rest
            note = f"{what} could not be tried: {e}"
            if note not in notes:
                notes.append(note)
            return empty
    if video:
        out.speech = bool(attempt("Speech", lambda: transcribe(video), "").strip())
    frames = attempt("On-screen text", lambda: keyframes(video), []) if video else []
    frames = frames + PL._ocr_images(pictures)
    if frames:
        out.screen = bool(attempt("On-screen text", lambda: ocr(frames), "").strip())
    return out


def _clean(e: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()
    return re.sub(r"\s+", " ", msg)[:200] or type(e).__name__


def run(conn, posts: list[dict], *, ydl_factory=None, download=None, transcribe=None, keyframes=None, ocr=None,
        say=lambda line: None, on_post=lambda: None) -> Result:
    ydl_factory = ydl_factory or F.need("yt_dlp").YoutubeDL
    tools = {"download": download or F._download, "transcribe": transcribe or M.transcribe,
             "keyframes": keyframes or M.keyframes, "ocr": ocr or M.screen_text}
    res = Result(picked=len(posts))
    closed_in_a_row = 0
    with ydl_factory(options()) as ydl:
        for n, post in enumerate(posts, 1):
            on_post()
            if F.BUDGET.wait_seconds(F.public_limits()) > 0:
                res.stopped = "This hour's or day's Instagram requests are used up. Try again later."
                break
            with F.IG_LOCK:
                try:
                    F.wait_turn()
                except F.LoginTrouble as e:  # an earlier push-back: ask nothing until its stop ends
                    res.stopped = str(e)
                    break
                if any(c.name == "sessionid" for c in getattr(ydl, "cookiejar", None) or []):
                    raise RuntimeError("An Instagram login turned up in a test that must not use one. Stopped.")
                F.BUDGET.add(REQUESTS_PER_POST)
                try:
                    info = ydl.extract_info(post["url"], download=False, process=False) or {}
                except Exception as e:  # noqa: BLE001 - yt-dlp raises DownloadError and friends
                    why = _clean(e)
                    res.looks.append(Look(post["shortcode"], post.get("reel", is_reel(post["url"])), why=why))
                    say(f"{n}/{len(posts)} {post['shortcode']}: did not open")
                    if any(t in str(e).lower() for t in REFUSED):
                        F.start_cooldown(f"test without a login: {why}")
                        res.stopped = (f"Instagram refused ({why}). The sorter asks Instagram nothing for "
                                       f"{F.pushback_hours():.0f} h.")
                        break
                    closed_in_a_row += 1
                    if closed_in_a_row >= STOP_AFTER_CLOSED:
                        res.stopped = f"{STOP_AFTER_CLOSED} posts in a row did not open."
                        break
                    continue
            closed_in_a_row = 0
            work = Path(tempfile.mkdtemp(prefix="sorter-public-"))
            try:
                got = look(post, info, work, notes=res.notes, **tools)
            finally:
                shutil.rmtree(work, ignore_errors=True)
            res.looks.append(got)
            found = [w for w, on in (("speech", got.speech), ("on-screen text", got.screen),
                                     (f"{got.photos} photos", got.photos), (f"{got.comments} comments", got.comments))
                     if on]
            say(f"{n}/{len(posts)} {post['shortcode']}: opened, " + (", ".join(found) or "nothing more"))
    return res


def report(res: Result) -> str:
    opened = [x for x in res.looks if x.opened]
    videos = [x for x in opened if x.video]
    reels = [x for x in opened if x.reel]
    stills = [x for x in opened if not x.reel]
    talk = [x for x in opened if x.comments_total]
    lines = [
        "Test without an Instagram account",
        f"Posts tried: {len(res.looks)} of {res.picked}",
        f"Opened: {len(opened)} of {len(res.looks)}",
        f"Reels that gave their video: {sum(x.video for x in reels)} of {len(reels)}",
        f"Speech heard: {sum(x.speech for x in videos)} of {len(videos)} videos (some have only music)",
        f"On-screen text found: {sum(x.screen for x in opened)} of {len(opened)}",
        f"Other posts that gave photos or video: {sum(bool(x.photos or x.video) for x in stills)} of {len(stills)}",
        f"Comments: {sum(bool(x.comments) for x in talk)} of {len(talk)} posts that have any, "
        f"{sum(x.comments for x in talk)} of {sum(x.comments_total for x in talk)} comments in all",
        f"Captions: {sum(x.caption for x in opened)} of {len(opened)}",
    ]
    if res.stopped:
        lines.append(f"Stopped early: {res.stopped}")
    lines += res.notes
    whys: dict[str, int] = {}
    for x in res.looks:
        if x.why:
            key = x.why.replace(x.code, "<post>")
            whys[key] = whys.get(key, 0) + 1
    lines += [f"{n} x {why}" for why, n in sorted(whys.items(), key=lambda kv: -kv[1])]
    return "\n".join(lines)


def main(n: int = MAX_POSTS, *, say=print, **kw) -> int:
    def out(line: str) -> None:
        try:
            say(line)
        except UnicodeEncodeError:  # an old Windows console
            say(line.encode("ascii", "replace").decode())
    data_dir = config.data_dir()
    if not config.db_path().exists():
        out("There is no library yet, so there are no saves to test.")
        return 1
    left, reason = F.cooldown()
    if left > 0:
        out(F.cooldown_message(left, reason or "an earlier refusal"))
        return 1
    lock = take_lock(data_dir / "reader.lock", LOCK_STALE_S)
    if lock is None:
        out("The sorter is reading posts right now. Close its window, then run this again.")
        return 1
    try:
        conn = D.connect(config.db_path())
        try:
            posts = pick(conn, max(1, min(n, MAX_POSTS)))
            if not posts:
                out("There are no posts to test.")
                return 1
            out(f"Opening {len(posts)} saved posts with no Instagram login. This takes about 10 minutes.")
            res = run(conn, posts, say=out, on_post=lambda: touch(lock), **kw)
        except F.MissingExtra as e:
            out(str(e))
            return 1
        finally:
            conn.close()
    finally:
        lock.unlink(missing_ok=True)
    text = report(res)
    path = data_dir / "public-test.txt"
    path.write_text(time.strftime("%Y-%m-%d %H:%M\n") + text + "\n", encoding="utf-8")
    out("\n" + text + f"\n\nSaved in {path}")
    return 0
