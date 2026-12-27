"""Read posts the way a visitor without an account sees them: video or photos, caption and the comments shown
on the open page (about a dozen). No login is read or sent, whatever Settings says.

It is slower than a read with the login: at most fetch.public_limits() requests (100 an hour, 1,000 a day),
spread evenly instead of in bursts, on the same saved count (fetch.BUDGET). It stops at the first refusal.
A post that doesn't open may be private or deleted: without an account the two look the same, so it is never
marked as gone.
"""
from __future__ import annotations

import sqlite3
import random
import time
from pathlib import Path

from . import fetch as F
from . import pipeline as PL
from . import public_test as T

NEW_VISIT_EVERY = 50  # posts before a new visit starts, so its page tokens never get old


def queue(conn: sqlite3.Connection, retry_failed: bool = False) -> list[int]:
    """Posts the captions couldn't settle, in reading order; ones that didn't open before only on request.
    Leave alone and hidden boxes are left out."""
    ids = [p for p, _ in PL.needs_instagram(conn)]
    if retry_failed:
        return ids
    failed = {r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'failed'")}
    due = {r[0] for r in conn.execute("SELECT id FROM posts WHERE gone = 0 AND empty_at IS NOT NULL")}
    return [p for p in ids if p not in failed or p in due]


def gap_s() -> float:
    """Seconds from one post to the next that spread the hourly limit evenly (108 at 100 requests an hour)."""
    return 3600 * T.REQUESTS_PER_POST / max(1, F.public_limits()[0])


def hours(posts: int) -> float:
    """About how long that many posts take with the PC on, the daily request limit included."""
    a_day = max(1, F.public_limits()[1] // T.REQUESTS_PER_POST)
    full_days = max(0, posts - 1) // a_day
    return full_days * 24 + (posts - full_days * a_day) * gap_s() * 1.125 / 3600  # the gap is up to 1/4 longer


def time_text(posts: int) -> str:
    h = hours(posts)
    if h < 1:
        return "less than an hour"
    if h < 48:
        return f"about {round(h)} hour{'' if round(h) == 1 else 's'}"
    return f"about {round(h / 24)} days"


def _closed(message: str) -> F.FetchError:
    err = F.FetchError(message)
    err.closed = True
    return err


def _refused(why: str) -> F.LoginTrouble:
    F.start_cooldown(f"reading without a login: {why}")
    return F.LoginTrouble(f"Instagram refused ({why}). Nothing already read is lost. The sorter asks Instagram "
                          f"nothing for {F.pushback_hours():.0f} hours. After that, press the button again.")


class PublicReader:
    """fetch() for pipeline.Stages, with one yt-dlp visit shared by many posts."""

    def __init__(self, *, ydl_factory=None, download=None, clock=time.monotonic):
        self._factory, self._download = ydl_factory, download or F._download
        self._clock, self._next = clock, 0.0
        self._ydl, self._posts = None, 0

    def close(self) -> None:
        ydl, self._ydl = self._ydl, None
        if ydl is not None:
            ydl.__exit__(None, None, None)

    def rest(self) -> float:
        """Seconds to wait before the next post: the even gap, or longer when the hour or day is used up."""
        return max(0.0, self._next - self._clock(), F.BUDGET.wait_seconds(F.public_limits()))

    def _visit(self):
        if self._ydl is not None and self._posts >= NEW_VISIT_EVERY:
            self.close()
        if self._ydl is None:
            factory = self._factory or F.need("yt_dlp").YoutubeDL
            self._ydl, self._posts = factory(T.options()).__enter__(), 0
            F.BUDGET.add(1)  # a new visit opens one page of its own first
        self._posts += 1
        if any(c.name == "sessionid" for c in getattr(self._ydl, "cookiejar", None) or []):
            raise F.LoginTrouble("An Instagram login turned up in a read that must not use one. Stopped.")
        return self._ydl

    def fetch(self, shortcode: str, url: str, dest: Path) -> F.Fetched:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with F.IG_LOCK:
            F.wait_turn()
            self._next = self._clock() + gap_s() * random.uniform(1, 1.25)
            ydl = self._visit()
            F.BUDGET.add(T.REQUESTS_PER_POST)
            try:
                info = ydl.extract_info(url, download=False, process=False) or {}
            except Exception as e:  # noqa: BLE001 - yt-dlp raises DownloadError and friends
                why = T._clean(e)
                if any(t in str(e).lower() for t in T.REFUSED):
                    raise _refused(why) from e
                raise _closed(f"{shortcode} did not open without a login. It may be private or deleted. ({why})") from e
            return self._files(shortcode, info, dest)

    def _files(self, shortcode: str, info: dict, dest: Path) -> F.Fetched:
        parts = [e for e in info.get("entries") or [] if e] or [info]
        video, images, problem = None, [], ""
        for i, part in enumerate(parts[:F.MAX_PHOTOS]):
            try:
                v = T._video_url(part)
                if v and video is not None:
                    continue  # one video per post is listened to, like with the login
                got = self._download(v, dest / f"{i}.mp4") if v else None
                if got:
                    video = got
                    continue
                u = T._picture_url(part)
                got = self._download(u, dest / f"{i}.jpg") if u else None
                if got:
                    images.append(got)
            except Exception as e:  # noqa: BLE001 - one file that won't load doesn't sink the post
                problem = T._clean(e)
                if any(t in problem.lower() for t in F.TROUBLE):
                    raise _refused(problem) from e
        if video is None and not images:  # the caption alone was not enough: don't file it from that
            raise _closed(f"{shortcode} opened without a login, but no video or photo came with it."
                          + (f" ({problem})" if problem else ""))
        return F.Fetched(caption=info.get("description") or "", comments=F._comments(info), video=video,
                         images=images, thumb_src=images[0] if images and video is None else None)


def stages(base: "PL.Stages", reader: PublicReader) -> "PL.Stages":
    """The normal reading steps with both Instagram steps replaced: nothing here can use the login."""
    import dataclasses
    return dataclasses.replace(base, fetch=reader.fetch, fetch_comments=lambda code: [])


def unread_again(conn: sqlite3.Connection, pids: list[int]) -> None:
    """Many posts in a row that didn't open say more about Instagram than about the posts: try them next time."""
    with conn:
        conn.executemany("DELETE FROM analysis WHERE status = 'failed' AND post_id = ?", [(p,) for p in pids])
