"""Understand one saved post end to end: download, listen, read, ask Claude, file the results."""
import contextlib
import json
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import config, extract as X, fetch as F, media_text as M
from . import db as D
from . import tags as TG
from .cards import get_card, save_card
from .dupes import norm
from .types import TYPES

VOTE_PREFIX = "From the comments"
PALETTE_SIZE = 6


def _ocr_images(images: list[Path]) -> list:
    Image = F.need("PIL.Image")
    out = []
    for p in images[:8]:
        with Image.open(p) as im:
            out.append(im.convert("RGB"))
    return out


PR_MAX_SLIDES = 20


def _ocr_images_all(images: list[Path], limit: int) -> list:
    """Every slide of a carousel (up to limit), for cutting out its products."""
    Image = F.need("PIL.Image")
    out = []
    for p in images[:limit]:
        try:
            with Image.open(p) as im:
                out.append(im.convert("RGB"))
        except OSError:
            continue
    return out


def palette(im, n: int = PALETTE_SIZE) -> str:
    """The main colours of an image as hex codes, most used first."""
    small = im.convert("RGB").resize((120, 120))
    q = small.quantize(colors=n, method=1)
    pal = q.getpalette()
    counts = sorted(q.getcolors() or [], reverse=True)
    out = []
    for _count, idx in counts:
        hexc = "#%02x%02x%02x" % tuple(pal[idx * 3: idx * 3 + 3])
        if hexc not in out:
            out.append(hexc)
    return ", ".join(out)


@dataclass
class Stages:
    fetch: Callable = F.fetch_post
    transcribe: Callable = M.transcribe
    keyframes: Callable = M.keyframes
    ocr: Callable = M.screen_text
    extract: Callable = X.extract
    fetch_comments: Callable = F.fetch_comments
    edge_frames: Callable = M.edge_frames
    text_boxes: Callable = M.text_boxes
    find_products: Callable | None = None  # None: YOLO-World when installed (sorter/detect.py)
    media_dir: Path = field(default_factory=lambda: config.data_dir() / "media")
    thumbs_dir: Path = field(default_factory=lambda: config.data_dir() / "thumbs")


def _record(conn, pid, *, status, error="", ex: X.Extraction | None = None, vote=None):
    with conn:
        conn.execute(
            """INSERT INTO analysis (post_id, status, suggested_type, new_box_name, new_box_why, suggested_box,
                   comment_vote, error, analysed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(post_id) DO UPDATE SET status=excluded.status, error=excluded.error,
                 analysed_at=excluded.analysed_at,
                 suggested_type=CASE WHEN excluded.status='done' THEN excluded.suggested_type ELSE suggested_type END,
                 new_box_name=CASE WHEN excluded.status='done' THEN excluded.new_box_name ELSE new_box_name END,
                 new_box_why=CASE WHEN excluded.status='done' THEN excluded.new_box_why ELSE new_box_why END,
                 suggested_box=CASE WHEN excluded.status='done' THEN excluded.suggested_box ELSE suggested_box END,
                 comment_vote=CASE WHEN excluded.status='done' THEN excluded.comment_vote ELSE comment_vote END""",
            (pid, status, ex.suggested_type if ex else "", ex.new_box_name if ex else "",
             ex.new_box_why if ex else "", ex.box if ex else "", json.dumps(vote, ensure_ascii=False) if vote else "",
             error, int(time.time())))


def _post_date(saved_at: int) -> str:
    ts = saved_at // 1000 if saved_at > 100_000_000_000 else saved_at
    try:
        return datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).date().isoformat()
    except (ValueError, OSError, OverflowError):
        return datetime.now(timezone.utc).date().isoformat()


@dataclass
class Started:
    """A post whose Instagram part is done (downloaded into work); the rest is local work and Claude."""
    pid: int
    post: object
    boxes: list
    meta: dict
    want_comments: bool
    work: Path
    got: "F.Fetched"
    hint: str = ""  # "read again" with your hint
    times: dict = field(default_factory=dict)  # seconds per step, logged when the post is done
    history: str = ""  # how the person filed before (learning.examples_for_run)


class _Clock:
    """Adds up seconds per step for the per-post timing line in sorter.log."""
    def __init__(self, times: dict):
        self.times = times

    @contextlib.contextmanager
    def __call__(self, step: str):
        t = time.monotonic()
        try:
            yield
        finally:
            self.times[step] = self.times.get(step, 0.0) + time.monotonic() - t


STEP_ORDER = ("instagram wait", "download", "frames", "whisper", "ocr", "claude", "comments", "meal crop",
              "products")


def log_times(shortcode: str, times: dict) -> None:
    """One line per post, e.g. "times DhBhD_Psz4m: instagram wait 9.1 s, download 4.2 s, whisper 6.0 s, ...".
    Only step names and seconds: no captions or text."""
    from .log import LOG
    parts = [f"{k} {times[k]:.1f} s" for k in STEP_ORDER if times.get(k, 0) >= 0.05]
    parts += [f"{k} {v:.1f} s" for k, v in times.items() if k not in STEP_ORDER and v >= 0.05]
    LOG.info("times %s: %s, total %.1f s", shortcode, ", ".join(parts) or "nothing", sum(times.values()))


def _cleanup(work: Path) -> None:
    if not os.environ.get("SORTER_KEEP_MEDIA"):
        shutil.rmtree(work, ignore_errors=True)


def _fail(conn, pid: int, post, e: Exception, *, fetched: bool, lock) -> dict:
    """Any stage's error becomes a readable failure on the post, never a crash."""
    known = isinstance(e, (F.FetchError, F.MissingExtra, X.ExtractError))
    msg = str(e) if known else f"{type(e).__name__}: {e}"
    from .log import LOG
    if known:
        LOG.warning("post %s failed: %s", post["shortcode"], msg)
    else:  # an unexpected error: keep the whole traceback
        LOG.exception("post %s failed", post["shortcode"], exc_info=e)
    gone = isinstance(e, F.FetchError) and getattr(e, "empty", False)
    claude_down = isinstance(e, (X.SignInError, X.ClaudeUnavailable))
    pushback = isinstance(e, F.LoginTrouble)
    with lock:
        if not claude_down and not pushback:  # Claude's or Instagram's problem, not the post's: it stays unread
            _record(conn, pid, status="failed", error=msg)
        if gone:
            mark_empty(conn, pid)
        if claude_down:
            D.set_state(conn, "claude_problem", msg)
        if isinstance(e, F.LoginTrouble) and not getattr(e, "login_off", False):
            D.set_state(conn, "instagram_problem", msg)
    return {"ok": False, "error": msg,
            "fatal": isinstance(e, (F.MissingExtra, F.LoginTrouble, X.SignInError, X.ClaudeUnavailable)),
            "fetch_failed": not fetched and not gone, "gone": gone, "closed": bool(getattr(e, "closed", False))}


def start_post(conn: sqlite3.Connection, pid: int, stages: Stages, lock=None) -> "Started | dict":
    """The Instagram part of reading a post: download it. Returns Started, or a result dict when it failed."""
    lock = lock or contextlib.nullcontext()
    from .importer import export_meta
    from . import about as AB
    with lock:
        post = D.get_post(conn, pid)
        if post is None:
            return {"ok": False, "error": "No such post"}
        from .my_films import is_own
        if is_own(post):
            return {"ok": False, "error": "You added this film by hand: there is no Instagram post to read."}
        boxes = [(b["path"], D.effective_type(conn, b["id"]), AB.label(AB.get_about(conn, b["id"])))
                 for b in D.flat_boxes(conn)]
        meta = export_meta(conn, pid)
        needs = caption_needs(conn, pid)
        from . import learning as LR
        history = LR.examples_for_run(conn)
    # Comments cost Instagram requests: ask for them up front only when the caption read said so.
    want_comments = bool(needs and "comments" in needs)
    work = Path(stages.media_dir) / post["shortcode"]
    times: dict = {}
    try:
        F.waited()
        t = time.monotonic()
        try:
            got = stages.fetch(post["shortcode"], post["url"], work,
                               **_accepted(stages.fetch, kind=meta["kind"], comments=want_comments))
        finally:
            w = F.waited()
            times["instagram wait"] = w
            times["download"] = max(0.0, time.monotonic() - t - w)
        if not (got.caption.strip() or got.video or got.images):
            err = F.FetchError(f"Nothing could be read from {post['shortcode']}: no caption, video or photo "
                               "came back. It may be private or deleted.")
            err.empty = True
            raise err
    except Exception as e:  # noqa: BLE001 - see _fail
        _cleanup(work)
        return _fail(conn, pid, post, e, fetched=False, lock=lock)
    # Short ids (1, 2, 3 ...) instead of Instagram's long ones: fewer tokens in and out.
    got.comments = [dict(c, id=str(i)) for i, c in enumerate(got.comments or [], 1)]
    return Started(pid, post, boxes, meta, want_comments, work, got, times=times, history=history)


def _in_recipes(conn, pid: int, lock) -> bool:
    with lock:
        boxes = D.boxes_for_post(conn, pid)
        if {b["id"] for b in boxes} & (D.left_alone_boxes(conn) | D.hidden_boxes(conn)):
            return False  # Leave alone and hidden boxes are never read
        return any(D.effective_type(conn, b["id"]) == "recipes" for b in boxes)


def _keep_big(conn, pid: int, shortcode: str, src, stages: Stages, lock) -> None:
    """The same picture as the thumbnail, large enough to cut a detail from (big/<shortcode>.webp). Kept now
    because downloads are deleted after reading, and asking Instagram again later costs requests."""
    with lock:
        boxes = {b["id"] for b in D.boxes_for_post(conn, pid)}
        if boxes & (D.left_alone_boxes(conn) | D.hidden_boxes(conn)):
            return
    try:
        F.make_thumb(src if isinstance(src, Path) else src.copy(),
                     Path(stages.thumbs_dir).parent / "big" / f"{shortcode}.webp", F.BIG_WIDTH, 80)
    except Exception as e:  # noqa: BLE001 - nice to have, like the thumbnail
        from .log import LOG
        LOG.warning("bigger copy of %s not kept: %s", shortcode, e)


def finish_post(conn: sqlite3.Connection, st: Started, stages: Stages, lock=None) -> dict:
    """The local part (frames, speech, screen text) and Claude, then filing. Only the rare comments
    look-up touches Instagram here, and it waits its turn behind any download."""
    lock = lock or contextlib.nullcontext()
    from . import about as AB
    pid, post, got, meta = st.pid, st.post, st.got, st.meta
    step = _Clock(st.times)
    try:
        with step("frames"):
            frames = stages.keyframes(got.video) if got.video else []
        thumb_src = got.thumb_src or (frames[0] if frames else None)
        if thumb_src is not None:
            try:
                F.make_thumb(thumb_src if isinstance(thumb_src, Path) else thumb_src.copy(),
                             Path(stages.thumbs_dir) / f"{post['shortcode']}.webp")
            except Exception:  # a thumbnail is nice to have; never fail the post for it
                pass
            _keep_big(conn, pid, post["shortcode"], thumb_src, stages, lock)
        photos = _ocr_images([p for p in got.images if p != got.thumb_src or not got.video])
        with step("whisper"):
            transcript = stages.transcribe(got.video) if got.video else ""
        with step("ocr"):
            screen = stages.ocr(frames + photos)
        with lock:
            in_boxes, known = AB.paths_with_about(conn, pid), TG.vocabulary(conn)
        ask = lambda comments: X.build_request(
            author=post["author"], caption=got.caption or meta["caption"], transcript=transcript, screen_text=screen,
            comments=comments, images=(photos + frames)[:X.MAX_IMAGES], boxes=st.boxes,
            today=_post_date(post["saved_at"]), in_boxes=in_boxes, known_tags=known,
            hashtags=meta["hashtags"], partners=meta["partners"], hint=st.hint, history=st.history)
        with step("claude"):
            ex = X.extract_retrying(stages.extract, ask(got.comments))
        if not ex.named_in_post and not got.comments and not st.want_comments:
            # The post won't say what it is: only now spend one request on the comments, and ask again.
            try:
                F.waited()
                with step("comments"):
                    got.comments = stages.fetch_comments(post["shortcode"]) or []
                w = F.waited()
                st.times["comments"] -= w
                st.times["instagram wait"] = st.times.get("instagram wait", 0.0) + w
            except F.LoginTrouble:
                raise
            except F.FetchError as e:
                from .log import LOG
                LOG.warning("comments for %s not read: %s", post["shortcode"], e)
            got.comments = [dict(c, id=str(i)) for i, c in enumerate(got.comments, 1)]
            if got.comments:
                with step("claude"):
                    ex = X.extract_retrying(stages.extract, ask(got.comments))
        if got.video and (ex.suggested_type == "recipes" or _in_recipes(conn, pid, lock)):
            from . import pictures as PX
            with step("meal crop"):
                PX.save_meal_crop(got.video, stages.edge_frames, stages.text_boxes,
                                  Path(stages.thumbs_dir).parent / "pics" / f"{post['shortcode']}.webp")
        slides = []
        if ex.products:  # loaded now: the downloads are deleted before the products are filed
            slides = _ocr_images_all(got.images, PR_MAX_SLIDES) + list(frames)
        colours = ""
        if ex.suggested_type == "palettes":
            src = photos[:1] or (_ocr_images([got.thumb_src]) if got.thumb_src else []) or frames[:1]
            colours = palette(src[0]) if src else ""
    except Exception as e:  # noqa: BLE001 - see _fail
        return _fail(conn, pid, post, e, fetched=True, lock=lock)
    finally:
        _cleanup(st.work)
    _apply(conn, pid, post, ex, comments=got.comments, transcript=transcript, screen=screen, colours=colours,
           caption=got.caption or meta["caption"], lock=lock, replace_guessed=bool(st.hint.strip()))
    if slides:
        with step("products"):
            _product_pictures(conn, pid, post["shortcode"], slides, stages, lock)
    log_times(post["shortcode"], st.times)
    return {"ok": True, "error": ""}


def _product_pictures(conn, pid: int, shortcode: str, slides: list, stages: Stages, lock) -> None:
    """Cut each product out of its slide (YOLO-World, on this PC). Never fails the post."""
    from . import products as PR
    try:
        with lock:
            PR.make_pictures(conn, pid, shortcode, slides, Path(stages.thumbs_dir), config.data_dir() / "models",
                             find=stages.find_products)
    except Exception as e:  # noqa: BLE001 - pictures are nice to have
        from .log import LOG
        LOG.warning("product pictures for %s not made: %s", shortcode, e)


def understand_post(conn: sqlite3.Connection, pid: int, stages: Stages, lock=None, hint: str = "") -> dict:
    """Returns {"ok": bool, "error": str}. Database work happens under `lock`; downloads and AI do not."""
    st = start_post(conn, pid, stages, lock)
    if isinstance(st, dict):
        return st
    st.hint = hint
    return finish_post(conn, st, stages, lock)


_REAL_UNDERSTAND = understand_post  # the reader pipelines only the real thing, never a stand-in


def _accepted(fn, **kw) -> dict:
    """Only the keyword arguments fn takes (tests and older fetchers take just shortcode, url, dest)."""
    import inspect
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kw
    return {k: v for k, v in kw.items() if k in params}


def _apply(conn, pid: int, post, ex: "X.Extraction", *, comments: list, transcript: str, screen: str,
           colours: str, caption: str, lock, replace_guessed: bool = False) -> None:
    """File what Claude found: card fields, tags, events, box, and the analysis record."""
    vote = None if ex.named_in_post else X.vote(ex.comment_answers, comments)
    with lock:
        card = get_card(conn, pid)
        fields = dict(card["fields"])
        allowed = {f.key for f in TYPES.get(ex.suggested_type, TYPES["none"]).fields}
        new = {k: v for k, v in ex.fields.items() if k in allowed}
        if colours:
            new["colors"] = colours
        first_run = conn.execute("SELECT 1 FROM analysis WHERE post_id = ? AND status = 'done'",
                                 (pid,)).fetchone() is None
        known_boxes = {b["path"].casefold(): b["path"] for b in D.flat_boxes(conn)}
        if ex.box and ex.box.casefold() not in known_boxes and not ex.new_box_name:
            ex.new_box_name = ex.box  # not an exact box path: offered on To sort (one click), never filed by itself
        ex.box = known_boxes.get(ex.box.casefold(), "") if ex.box else ""
        if ex.box and pid not in D.left_alone_posts(conn):
            auto_file(conn, pid, ex.box)
        primary = X.PRIMARY.get(ex.suggested_type)
        if not ex.named_in_post and primary:
            new.pop(primary, None)  # the post won't say; only the comments may name it
            if vote and vote["winner"]:
                new[primary] = vote["winner"]
        filled = {}
        for k, v in new.items():
            # Read again with your hint: guessed fields may be replaced; fields you typed never are.
            if not fields.get(k) or (replace_guessed and card["sources"].get(k) in ("ai", "comments")):
                fields[k] = v
                filled[k] = "ai"
        if "colors" in filled:
            filled["colors"] = "lookup"  # measured from the picture, not guessed
        if primary in filled and not ex.named_in_post:
            filled[primary] = "comments"
        notes = "\n".join(l for l in card["notes"].splitlines() if not l.startswith(VOTE_PREFIX)).strip()
        if vote:
            notes = (notes + "\n" + X.vote_text(vote)).strip()
        if not ex.tags:  # every read post gets tags, even when Claude gave none
            ex.tags = ", ".join(TG.fallback(ex.suggested_type, {**new, **fields}))
        from .names import known_spelling
        ex.tags = known_spelling(ex.tags, TG.vocabulary(conn))  # "leg workout" -> your "leg workouts"
        tags = card["tags"]
        if first_run or not tags:
            seen, merged = set(), []
            for t in (card["tags"] + "," + ex.tags).split(","):
                if t.strip() and t.strip().casefold() not in seen:
                    seen.add(t.strip().casefold())
                    merged.append(t.strip())
            tags = ", ".join(merged)
        from .tidy import apply_aliases
        fields, tags = apply_aliases(conn, fields, tags)
        save_card(conn, pid, fields=fields, notes=notes, tags=tags, summary=card["summary"] or ex.summary,
                  transcript=transcript, screen_text=screen, sources=filled)
        lat, lon = fields.get("lat"), fields.get("lon")
        with conn:
            conn.execute("DELETE FROM events WHERE post_id = ?", (pid,))
            for ev in ex.events:
                here = norm(ev["place"]) and norm(ev["place"]) == norm(fields.get("name") or fields.get("studio"))
                conn.execute(
                    """INSERT INTO events (post_id, title, kind, place, city, country, start_date, end_date, lat, lon)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (pid, ev["title"], ev["kind"], ev["place"], ev["city"], ev["country"], ev["start_date"],
                     ev["end_date"], lat if here else None, lon if here else None))
        _record(conn, pid, status="done", ex=ex, vote=vote)
        from .log import LOG
        LOG.info("post %s read", post["shortcode"])
        with conn:
            conn.execute("UPDATE posts SET empty_at = NULL, gone = 0 WHERE id = ?", (pid,))
        D.clear_state(conn, "claude_problem")
        D.clear_state(conn, "instagram_problem")
        save_raw(conn, pid, caption, ex)
        from . import products as PR
        if ex.suggested_type in PR.PRODUCT_TYPES:
            PR.save(conn, pid, ex.products)
        from . import split as SP
        SP.save(conn, pid, ex.things)  # several places or items: Needs a look offers to split it
        from . import checks
        checks.run_checks(conn, pid)
        from .bulk import auto_file_after_read
        auto_file_after_read(conn, pid, config.data_dir())
        from . import ai_box
        ai_box.file_one(conn, pid)  # about AI (not AI art): into the AI box too
        from . import podcasts
        podcasts.file_one(conn, pid)  # shares a podcast: into the Podcasts box too
        from . import games_box
        games_box.file_one(conn, pid)  # about a videogame: into the Videogames box too
        from . import filing_rules
        filing_rules.file_one(conn, pid)  # shops, gift guides, Handmade, example_news, wineries, tattoos: fixed rules
        from . import profumi
        profumi.file_one(conn, pid)  # a perfume post read as Shopping: into Shopping > Profumi too
        from .recipes import refresh_quietly
        refresh_quietly(conn, pid)  # now that the read is recorded, a recipe still in To sort gets its file too



# -- caption first: file what the export's caption already says, without asking Instagram ----------------

def _ensure_caption_reads(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS caption_reads (post_id INTEGER PRIMARY KEY, needs TEXT NOT NULL, "
                 "read_at INTEGER NOT NULL)")


def caption_needs(conn, pid: int) -> list[str] | None:
    """What the caption read said was still missing ([] = settled), or None when it never ran."""
    _ensure_caption_reads(conn)
    row = conn.execute("SELECT needs FROM caption_reads WHERE post_id = ?", (pid,)).fetchone()
    return None if row is None else [n for n in row[0].split(",") if n]


def caption_queue(conn) -> list[int]:
    """Unread posts with an export caption that have not had their caption read yet."""
    from .importer import ensure_export_meta
    ensure_export_meta(conn)
    _ensure_caption_reads(conn)
    have = {r[0] for r in conn.execute("SELECT post_id FROM export_meta WHERE caption != '' OR hashtags != ''")}
    done = {r[0] for r in conn.execute("SELECT post_id FROM caption_reads")}
    return [p for p in batch_queue(conn, retry_failed=False) if p in have and p not in done]


def caption_read(conn, pid: int, stages: Stages, lock=None, sleep=None) -> dict:
    """One text-only Claude call. {"ok", "settled", "error", "fatal"}; a settled post is read, no Instagram."""
    from .importer import export_meta
    lock = lock or contextlib.nullcontext()
    with lock:
        post = D.get_post(conn, pid)
        if post is None:
            return {"ok": False, "settled": False, "error": "No such post"}
        meta = export_meta(conn, pid)
        from . import about as AB
        boxes = [(b["path"], D.effective_type(conn, b["id"]), AB.label(AB.get_about(conn, b["id"])))
                 for b in D.flat_boxes(conn)]
        in_boxes, known = AB.paths_with_about(conn, pid), TG.vocabulary(conn)
        from . import learning as LR
        history = LR.examples_for_run(conn)
    try:
        ex = X.extract_retrying(stages.extract, X.build_request(
            author=post["author"], caption=meta["caption"], boxes=boxes, today=_post_date(post["saved_at"]),
            in_boxes=in_boxes, known_tags=known, hashtags=meta["hashtags"], partners=meta["partners"],
            caption_only=True, history=history), sleep=sleep)
    except X.ExtractError as e:
        from .log import LOG
        LOG.warning("caption read of %s failed: %s", post["shortcode"], e)
        return {"ok": False, "settled": False, "error": str(e),
                "fatal": isinstance(e, (X.SignInError, X.ClaudeUnavailable))}
    needs = list(ex.needs)
    look = "photos" if meta["kind"] == "p" else "video"
    primary = X.PRIMARY.get(ex.suggested_type)
    # Checked in code too: never settle a post whose main field is empty, a palette, or one that fits nothing.
    if not needs and (ex.suggested_type in ("none", "palettes") or (primary and not ex.fields.get(primary))):
        needs = [look]
    if not ex.named_in_post and "comments" not in needs:
        needs.append("comments")
    with lock:
        _ensure_caption_reads(conn)
        with conn:
            conn.execute("INSERT OR REPLACE INTO caption_reads (post_id, needs, read_at) VALUES (?, ?, ?)",
                         (pid, ",".join(needs), int(time.time())))
    if needs:
        return {"ok": True, "settled": False, "error": ""}
    _apply(conn, pid, post, ex, comments=[], transcript="", screen="", colours="", caption=meta["caption"],
           lock=lock)
    return {"ok": True, "settled": True, "error": ""}


def caption_pass(conn, stages: Stages, *, workers: int = 8, should_stop=lambda: False, on_post=None,
                 lock=None, sleep=None) -> dict:
    """Read every waiting caption, a few at a time (Claude only, no Instagram). Stops on a Claude problem
    that would fail every post. Returns {"read", "settled", "failed", "stopped", "error"}."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock = lock or threading.Lock()
    with lock:
        queue = caption_queue(conn)
    out = {"read": 0, "settled": 0, "failed": 0, "stopped": "", "error": ""}
    halt = threading.Event()

    def one(pid):
        if halt.is_set() or should_stop():
            return
        r = caption_read(conn, pid, stages, lock, sleep=sleep)
        with lock:
            if r["ok"]:
                out["read"] += 1
                out["settled"] += r["settled"]
            else:
                out["failed"] += 1
                out["error"] = r["error"]
                if r.get("fatal"):
                    out["stopped"] = "fatal"
                    halt.set()
        if on_post:
            on_post(pid, out)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(one, queue))
    if should_stop() and not out["stopped"]:
        out["stopped"] = "stopped"
    return out


GONE_AFTER_S = 7 * 24 * 3600  # Instagram answers the same for deleted and private posts: ask twice, a week apart


def mark_empty(conn: sqlite3.Connection, pid: int, now: int | None = None) -> bool:
    """Record an empty answer. True when this makes the post gone (a second empty answer a week or more later)."""
    now = int(now if now is not None else time.time())
    row = conn.execute("SELECT empty_at FROM posts WHERE id = ?", (pid,)).fetchone()
    if row is None:
        return False
    with conn:
        if row[0] is None:
            conn.execute("UPDATE posts SET empty_at = ? WHERE id = ?", (now, pid))
            return False
        if now - row[0] >= GONE_AFTER_S:
            conn.execute("UPDATE posts SET gone = 1 WHERE id = ?", (pid,))
            return True
    return False


def waiting_ids(conn: sqlite3.Connection, now: int | None = None) -> tuple[set[int], set[int]]:
    """(gone posts, posts whose second try is not due yet): neither is read automatically."""
    now = int(now if now is not None else time.time())
    gone, wait = set(), set()
    for pid, empty_at, g in conn.execute("SELECT id, empty_at, gone FROM posts WHERE gone = 1 OR empty_at IS NOT NULL"):
        if g:
            gone.add(pid)
        elif now - empty_at < GONE_AFTER_S:
            wait.add(pid)
    return gone, wait


def second_tries_due(conn: sqlite3.Connection, now: int | None = None) -> int:
    """Posts that came back empty a week or more ago and are due their second try."""
    now = int(now if now is not None else time.time())
    return conn.execute("SELECT COUNT(*) FROM posts WHERE gone = 0 AND empty_at IS NOT NULL AND empty_at <= ?",
                        (now - GONE_AFTER_S,)).fetchone()[0]


def auto_file(conn: sqlite3.Connection, pid: int, path: str) -> bool:
    """Put the post in the box Claude named when that box is set to "auto_file" in box_setup.json."""
    from .box_setup import load_setup
    key = lambda n: " ".join(str(n).split()).casefold()
    auto = {key(n) for n, r in load_setup().get("boxes", {}).items() if r.get("auto_file") is True}
    box = next((b for b in D.flat_boxes(conn) if b["path"] == path), None)
    if box is None or key(path.split(" > ")[-1]) not in auto:
        return False
    from .bulk import was_taken_out
    if was_taken_out(conn, pid, box["id"]):
        return False  # you took it out of this box before: don't put it back
    from .bulk import _you_file_elsewhere
    if _you_file_elsewhere(conn, pid, box["id"]):
        return False  # your own filing says another box: it waits in To sort
    if D.add_to_box(conn, pid, box["id"], how="auto"):
        from .bulk import record_auto
        record_auto(conn, pid, box["id"])
    return True


def save_raw(conn: sqlite3.Connection, pid: int, caption: str, ex) -> None:
    """Keep the caption and Claude's whole answer, so later checks need no second read."""
    import dataclasses
    conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                 "read_at INTEGER)")
    answer = json.dumps(dataclasses.asdict(ex) if dataclasses.is_dataclass(ex) else {}, ensure_ascii=False)
    with conn:
        conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption, answer, read_at) "
                     "VALUES (?, ?, ?, strftime('%s','now'))", (pid, caption or "", answer))


NO_CAPTION = "none"
INSTAGRAM_REASONS = {"video": "The video has to be watched or heard", "photos": "The photos carry what matters",
                     "comments": "The comments may name it", NO_CAPTION: "No caption in your export"}


def needs_instagram(conn: sqlite3.Connection) -> list[tuple[int, list[str]]]:
    """Unread posts that captions can't settle, in reading order, each with why (keys of INSTAGRAM_REASONS).
    A post that is in a Leave alone or hidden box is left out, even if it is in another box too; captions
    still to be read are not in it."""
    closed = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    kept_out = {p for p, c in conn.execute("SELECT post_id, collection_id FROM post_collections") if c in closed}
    todo = set(caption_queue(conn))
    needs = {r[0]: [n for n in r[1].split(",") if n] for r in conn.execute("SELECT post_id, needs FROM caption_reads")}
    return [(p, needs.get(p) or [NO_CAPTION]) for p in batch_queue(conn)
            if p not in todo and p not in kept_out]


def unread_count(conn: sqlite3.Connection) -> int:
    """Posts the background reader still has to do (not done, not failed before, not left alone)."""
    return len(batch_queue(conn, retry_failed=False))


def failed_count(conn: sqlite3.Connection) -> int:
    alone = D.left_alone_posts(conn)
    gone, wait = waiting_ids(conn)
    skip = alone | gone | wait
    return sum(1 for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'failed' AND post_id NOT IN "
                                       "(SELECT post_id FROM merges)") if r[0] not in skip)


READ_ORDERS = {"saved_desc": "Newest saves first (when you saved it)",
               "saved_asc": "Oldest saves first (when you saved it)",
               "posted_desc": "Newest posts first (when the author posted it)",
               "posted_asc": "Oldest posts first (when the author posted it)"}


def posted_at(shortcode: str) -> int:
    """When the author posted it, in seconds. The export has no posting date, but Instagram's media id
    (the shortcode) starts with the posting time in milliseconds since Instagram's own epoch."""
    try:
        return ((int(F.media_id(shortcode)) >> 23) + 1314220021721) // 1000
    except (ValueError, TypeError):
        return 0


def read_order(conn) -> tuple[str, bool]:
    """(order, To sort pile first) as chosen on the home page; newest saves first by default."""
    o = (D.get_state(conn, "read_order") or {}).get("value") or "saved_desc"
    first = (D.get_state(conn, "read_inbox_first") or {}).get("value") == "1"
    return (o if o in READ_ORDERS else "saved_desc"), first


def set_read_order(conn, order: str, inbox_first: bool) -> None:
    D.set_state(conn, "read_order", order if order in READ_ORDERS else "saved_desc")
    D.set_state(conn, "read_inbox_first", "1" if inbox_first else "0")


def forget_claude_failures(conn) -> int:
    """Posts that failed only because Claude was unreachable or out of budget (or the old audio bug) are
    unread again, so Understand all picks them up."""
    with conn:
        return conn.execute(
            "DELETE FROM analysis WHERE status = 'failed' AND (error LIKE '%usage limit%' OR error LIKE "
            "'%spending limit%' OR error LIKE '%credit balance%' OR error LIKE '%metadata_errors%' OR error LIKE "
            "'Claude could not sign you in%' OR error LIKE 'Claude is not available right now%' OR error LIKE "
            "'Claude could not be reached%' OR error LIKE 'Claude refused the sorter%')").rowcount


def _posts_mark(conn) -> tuple:
    """Changes when posts are added (Check for new posts, an import): the reading queue is then built again."""
    return tuple(conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM posts").fetchone())


def batch_queue(conn: sqlite3.Connection, *, box: int | None = None, redo: bool = False,
                retry_failed: bool = True) -> list[int]:
    """Posts to understand: the To sort inbox first, then the rest, newest saves first; posts that failed
    before go last so they cannot block the queue."""
    if box is not None:
        posts = [p["id"] for p in D.posts_in_boxes(conn, D.descendant_ids(conn, box))]
    else:
        order, inbox_first = read_order(conn)
        rows = conn.execute("SELECT id, shortcode, saved_at FROM posts WHERE id NOT IN (SELECT post_id FROM merges)"
                            ).fetchall()
        key = (lambda r: r[2] or 0) if order.startswith("saved") else (lambda r: posted_at(r[1]))
        rows.sort(key=key, reverse=order.endswith("desc"))
        posts = [r[0] for r in rows]
        if inbox_first:
            inbox = {p["id"] for p in D.list_posts(conn, None)}
            posts = [p for p in posts if p in inbox] + [p for p in posts if p not in inbox]
    from .my_films import own_ids
    alone = D.left_alone_posts(conn) | own_ids(conn)  # a film you added by hand has no Instagram post to read
    gone, wait = waiting_ids(conn)
    posts = [p for p in posts if p not in alone and p not in gone and p not in wait]
    if not redo:
        done = {r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'done'")}
        posts = [p for p in posts if p not in done]
        failed = {r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'failed'")}
        due = {r[0] for r in conn.execute("SELECT id FROM posts WHERE gone = 0 AND empty_at IS NOT NULL")}
        # an empty answer a week ago gets its second try with the normal queue, not only with Retry failed
        posts = [p for p in posts if p not in failed or p in due] + \
            ([p for p in posts if p in failed and p not in due] if retry_failed else [])
    return posts


LONG_REST_S = 180  # a shorter wait is just the gap between two posts


def run_batch(conn, stages: Stages, *, limit: int | None = 20, box: int | None = None, redo: bool = False,
              understand=understand_post, log=print, should_stop=lambda: False, exclude: set | None = None,
              pause_every: int = 0, pause_s: float = 0, wait=None, on_post=None, retry_failed: bool = True,
              on_rest=None, pipelined: bool = False, on_result=None, only=None, stop_after_closed: int = 6,
              rest_s=None) -> dict:
    """Understand posts one at a time. limit=None reads every post in the queue. After every `pause_every`
    posts it rests `pause_s` seconds (wait(seconds) returns True if it was told to stop meanwhile).
    pipelined: while one post is transcribed, read and sent to Claude in the background, the next one is
    downloaded. Instagram still sees one request at a time, at the same pace. on_result(pid, out) is called
    for every finished post. only(): the ids that may be read now, asked again before every post, so a box you
    set to Leave alone during a long run is left alone from the next post on. rest_s(): seconds to wait before
    the next post (the usual request budget unless given).
    summary["stopped"] is "" when the queue ran out, else "stopped", "reorder", "fatal", "fetch", "closed"
    (stop_after_closed posts in a row didn't open without a login; their ids are in summary["closed"]) or "repeated"
    (three failures in a row of any kind: something is wrong for every post, so stop downloading)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock = threading.Lock() if pipelined else contextlib.nullcontext()
    summary = {"done": 0, "failed": 0, "errors": [], "stopped": ""}
    with lock:
        queue = [p for p in (only() if only else batch_queue(conn, box=box, redo=redo, retry_failed=retry_failed))
                 if not exclude or p not in exclude]
        order = read_order(conn) if box is None else None
        posts_now = _posts_mark(conn) if box is None else None
    if limit is not None:
        queue = queue[:limit]
    count = {"fetch_fails": 0, "fails": 0}
    closed: list = []  # posts in a row that did not open without a login

    def handle(pid, code, out) -> str:
        if on_result:
            with lock:
                on_result(pid, out)
        if out["ok"]:
            summary["done"] += 1
            count["fetch_fails"] = count["fails"] = 0
            closed.clear()
            return ""
        summary["failed"] += 1
        if out.get("closed"):  # private or deleted, or Instagram has stopped answering visitors
            closed.append(pid)
            summary["errors"].append(f"{code}: {out['error']}")
            if len(closed) < stop_after_closed:
                return ""
            summary["closed"] = list(closed)
            return "closed"
        if not out.get("gone"):  # a deleted post says nothing about the next one
            count["fails"] += 1
        summary["errors"].append(f"{code}: {out['error']}")
        log(f"    failed: {out['error']}")
        if out.get("fatal"):
            log("Stopping: fix this first, then run again.")
            return "fatal"
        count["fetch_fails"] = count["fetch_fails"] + 1 if out.get("fetch_failed") else 0
        if count["fetch_fails"] >= 3:
            log(f"Stopping: three downloads in a row failed. Check that you are logged in to Instagram in {config.browser_label()}.")
            return "fetch"
        if count["fails"] >= 3:
            log("Stopping: three posts in a row failed. Read the errors, fix the cause, then run again.")
            return "repeated"
        return ""

    def guarded(fn, *args) -> dict:
        try:
            return fn(*args)
        except sqlite3.OperationalError as e:  # the library was busy for 30 s: skip this post, keep going
            return {"ok": False, "error": f"The library was busy ({e}). Open the post to try again."}

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finish") if pipelined else None
    pending: list = []  # at most one (pid, code, future) being finished in the background

    def collect() -> str:
        if not pending:
            return ""
        pid_, code_, fut = pending.pop()
        t = time.monotonic()
        res = fut.result()
        held = time.monotonic() - t
        if held >= 0.5:  # the next download was ready, but this PC was still busy with the post before
            from .log import LOG
            LOG.info("times: next download waited %.1f s for the PC to finish %s", held, code_)
        return handle(pid_, code_, res)

    try:
        for n, pid in enumerate(queue, 1):
            if should_stop():
                summary["stopped"] = "stopped"
                break
            with lock:
                changed = order is not None and (read_order(conn) != order or _posts_mark(conn) != posts_now)
            if changed:  # you picked another order, or Check for new posts (or an import) brought posts in:
                summary["stopped"] = "reorder"  # the caller builds the queue again, so new saves go to the top
                break
            if exclude is not None:
                exclude.add(pid)
            rest = (rest_s or F.BUDGET.wait_seconds)()
            if rest > 0:  # the hourly or daily Instagram request budget is spent
                log(f"Resting {rest / 60:.0f} min: enough Instagram requests for now ...")
                from .log import LOG
                if rest_s is None or rest > LONG_REST_S:
                    LOG.info("times: resting %.0f s, the hourly or daily Instagram budget is spent", rest)
                if on_rest:
                    on_rest(rest)
                if (wait or time.sleep)(rest):
                    summary["stopped"] = "stopped"
                    break
            with lock:
                if only is not None and pid not in only():
                    continue
                code = D.get_post(conn, pid)["shortcode"]
            log(f"[{n}/{len(queue)}] {code} ...")
            if on_post:
                on_post(pid, code)
            if pipelined:
                st = guarded(start_post, conn, pid, stages, lock)  # Instagram: here, one at a time
                if isinstance(st, dict):
                    stop = collect() or handle(pid, code, st)
                else:
                    stop = collect()
                    if stop:  # the post before it stopped the run: leave this one unread for next time
                        _cleanup(st.work)
                        if exclude is not None:
                            exclude.discard(pid)
                    else:
                        pending.append((pid, code, pool.submit(guarded, finish_post, conn, st, stages, lock)))
            else:
                stop = handle(pid, code, understand(conn, pid, stages))
            if stop:
                summary["stopped"] = stop
                break
            if pause_every and n % pause_every == 0 and n < len(queue):
                log(f"Resting {pause_s:.0f} s so Instagram sees a slow, human pace ...")
                if (wait or time.sleep)(pause_s):
                    summary["stopped"] = "stopped"
                    break
    finally:
        stop = collect()
        if stop and summary["stopped"] in ("", "stopped", "reorder"):
            summary["stopped"] = stop
        if pool:
            pool.shutdown(wait=True)
    return summary
