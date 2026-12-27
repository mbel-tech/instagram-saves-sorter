"""The scrapbook: a day-by-day notebook, on the phone, of the saves you really used.

A save enters by itself when it gets a done status (been, cooked, watched ...), or when you tap "Tape it in". Each
scrap can hold one sticker, one short line, and either up to three stamps or one rough cut of its photo. All of it
comes from your taps: the app never writes a line, picks a sticker or asks Claude anything here.

Leave alone and hidden boxes never take part. That is checked when a scrap is made and again each time the phone's
copy is built, because a box can be closed later.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import date, datetime

from . import db as D

DONE = frozenset({"been", "loved", "watched", "read", "played", "listened", "cooked", "made it", "done", "bought"})
STICKERS = ("heart", "star", "smile", "sad", "fire", "sparkle", "crown", "flower")
MAX_LINE = 120
MAX_POINTS = 24
STAMPS = ("c1", "c2", "c3")
WAITING = "scrap_waiting"  # app_state: scrapbook changes the phone's copy doesn't have yet (auto_publish.py)
_RATIO = r"(\d{2,5})"  # round(1000 * height / width) of the photo the cut was made on
_STAMP = re.compile(_RATIO + r":(\d{1,4}),(\d{1,4}),(\d{1,4}),(\d{1,4})")
_ROUGH = re.compile(_RATIO + r":((?:[0-9a-f]{4}){3,%d})" % MAX_POINTS)


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS scraps (
        post_id INTEGER PRIMARY KEY, day TEXT NOT NULL, at INTEGER NOT NULL, how TEXT NOT NULL, word TEXT NOT NULL,
        sticker TEXT NOT NULL DEFAULT '', line TEXT NOT NULL DEFAULT '', cuts TEXT NOT NULL DEFAULT '{}',
        removed INTEGER NOT NULL DEFAULT 0)""")


def day_of(at: float) -> str:
    """The day in Oslo at that moment."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(at, ZoneInfo("Europe/Oslo")).date().isoformat()
    except Exception:  # noqa: BLE001 - Windows without the tzdata package: the PC's own clock is on Oslo time
        return datetime.fromtimestamp(at).date().isoformat()


def closed(conn: sqlite3.Connection, pid: int) -> bool:
    """In a Leave alone or hidden box, even if it is in another box too."""
    boxes = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
    return bool(boxes & (D.left_alone_boxes(conn) | D.hidden_boxes(conn)))


def get(conn: sqlite3.Connection, pid: int) -> dict | None:
    ensure_table(conn)
    r = conn.execute("SELECT post_id, day, at, how, word, sticker, line, cuts, removed FROM scraps WHERE post_id = ?",
                     (pid,)).fetchone()
    if r is None:
        return None
    out = dict(zip(("post_id", "day", "at", "how", "word", "sticker", "line", "cuts", "removed"), r))
    out["cuts"] = json.loads(out["cuts"] or "{}")
    return out


def _set(conn, pid: int, **cols) -> None:
    if "cuts" in cols:
        cols["cuts"] = json.dumps(cols["cuts"])
    with conn:
        conn.execute(f"UPDATE scraps SET {', '.join(f'{k} = ?' for k in cols)} WHERE post_id = ?",
                     (*cols.values(), pid))


def _word(conn, pid: int) -> str:
    """The word under the name of a save taped in by hand: its done status, or what kind of box it is in."""
    from .cards import get_card
    status = str(get_card(conn, pid)["fields"].get("status") or "")
    if status in DONE:
        return status
    boxes = D.boxes_for_post(conn, pid)
    if any(D.effective_type(conn, b["id"]) in ("shopping", "furniture") for b in boxes):
        return "wishlist"
    if any(b["name"].strip().casefold() == "art inspiration" for b in boxes):
        return "art"
    return "saved"


def _add(conn, pid: int, at: int, how: str, word: str) -> None:
    with conn:
        conn.execute("INSERT INTO scraps (post_id, day, at, how, word) VALUES (?, ?, ?, ?, ?)",
                     (pid, day_of(at), at, how, word))


def on_status(conn: sqlite3.Connection, pid: int, status: str, at: int) -> None:
    """A status was set (or cleared, with "") by you at `at`: the scrap follows it."""
    if closed(conn, pid):
        return
    s = get(conn, pid)
    if status in DONE:
        if s is None:
            _add(conn, pid, at, "auto", status)
        elif not s["removed"]:
            _set(conn, pid, word=status)
    elif s is not None and not s["removed"]:
        if s["how"] == "hand":
            _set(conn, pid, word=_word(conn, pid))
        elif not (s["sticker"] or s["line"] or s["cuts"]):  # never throw away something you made
            with conn:
                conn.execute("DELETE FROM scraps WHERE post_id = ?", (pid,))


def on_pc_status(conn: sqlite3.Connection, pid: int, status: str) -> None:
    """A status you set on the PC just now. When the scrapbook changes, the phone's copy is out of date."""
    before = get(conn, pid)
    on_status(conn, pid, status, int(time.time()))
    if get(conn, pid) != before:
        D.set_state(conn, WAITING, "1")


def _cut(kind: str, text: str):
    """The checked cut, None to clear it, or ValueError."""
    if not text:
        return None
    m = (_ROUGH if kind == "cr" else _STAMP).fullmatch(text)
    if not m or not 100 <= int(m[1]) <= 10_000:
        raise ValueError("bad cut")
    if kind == "cr":
        return text
    x, y, w, h = (int(m[i]) for i in range(2, 6))
    if w < 20 or h < 20 or x + w > 1000 or y + h > 1000:
        raise ValueError("bad cut")
    return text


def apply_tap(conn: sqlite3.Connection, pid: int, value: str, at: int) -> str:
    """One scrapbook tap from the phone: "in", "out", or "<field>:<value>". Returns "applied" or why not."""
    if closed(conn, pid):
        return "left alone"
    s = get(conn, pid)
    kind, _, text = value.partition(":")
    if value == "out":
        if s is None:
            return "not in the scrapbook"
        _set(conn, pid, removed=1)
        return "applied"
    if value == "in":
        if s is None:
            _add(conn, pid, at, "hand", _word(conn, pid))
        elif s["removed"]:
            _set(conn, pid, removed=0, how="hand", word=_word(conn, pid), day=day_of(at), at=at,
                 sticker="", line="", cuts={})  # a fresh scrap, as the phone shows it
        return "applied"

    change: dict = {}
    cuts = dict(s["cuts"]) if s else {}
    if kind == "day":
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) or date.fromisoformat(text).year < 2010:
                return "bad day"
        except ValueError:
            return "bad day"
        if text > day_of(time.time()):
            return "bad day"
        change = {"day": text, "at": 0}  # a day set by hand has no time
    elif kind == "st":
        if text and text not in STICKERS:
            return "no such sticker"
        change = {"sticker": text}
    elif kind == "ln":
        line = " ".join(text.split())
        if len(line) > MAX_LINE:
            return "line too long"
        change = {"line": line}
    elif value == "cw":
        change = {"cuts": {}}
    elif kind in (*STAMPS, "cr"):
        try:
            cut = _cut(kind, text)
        except ValueError:
            return "bad cut"
        cuts.pop(kind, None)
        if cut:  # stamps and a rough cut exclude each other
            cuts = {"cr": cut} if kind == "cr" else {**{k: v for k, v in cuts.items() if k != "cr"}, kind: cut}
        change = {"cuts": cuts}
    else:
        return "unreadable"
    if s is not None and s["removed"]:
        return "taken out"
    if s is None:
        _add(conn, pid, at, "hand", _word(conn, pid))
    _set(conn, pid, **change)
    return "applied"


def _size(path) -> list[int] | None:
    """[width, height] of a kept photo, or None when there is none or it can't be read."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return [im.width, im.height]
    except Exception:  # noqa: BLE001 - no Pillow, no file, half a file: the small photo is used
        return None


def phone_data(conn: sqlite3.Connection, snap, big_dir) -> dict:
    """data/scrapbook.json: the scraps, the saves you took out, and the ones that may not go in ("never").
    Built only from saves the phone already shows, so boxes kept off the phone stay off."""
    ensure_table(conn)
    _tried(conn)
    gave_up = {r[0] for r in conn.execute("SELECT post_id FROM scrap_big WHERE again = 0")}
    shut = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    never = {pid for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections")
             if cid in shut and pid in snap.cards}
    scraps, out = [], []
    for r in conn.execute("SELECT post_id, day, at, how, word, sticker, line, cuts, removed FROM scraps "
                          "ORDER BY day, at, post_id"):
        pid, day, at, how, word, sticker, line, cuts, removed = r
        if pid not in snap.cards or pid in never:
            continue
        if removed:
            out.append(pid)
            continue
        s = {"p": pid, "day": day, "at": at, "how": how, "word": word, "st": sticker, "ln": line,
             "cuts": json.loads(cuts or "{}")}
        size = _size(big_dir / f"{snap.cards[pid]['sc']}.webp")
        if size:
            s["big"] = size
        elif pid in gave_up:
            s["soft"] = 1  # no sharp photo will come: the cutter doesn't promise one
        scraps.append(s)
    return {"scraps": scraps, "out": out, "never": sorted(never)}


# --- sharp photos for older saves ----------------------------------------------------------------------------------
# New reads keep a bigger copy (pipeline._keep_big). A save read before that has only its small photo, so when you cut
# it, the reader opens it once more without a login: same pace, same saved request count, same stop on a refusal.

_NO_NET = re.compile(r"resolve|getaddrinfo|unreachable|timed out|connection (?:refused|reset|aborted)|unable to connect", re.I)


def _tried(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS scrap_big (post_id INTEGER PRIMARY KEY, at INTEGER NOT NULL, "
                 "again INTEGER NOT NULL DEFAULT 0)")  # again: when it may be asked once more; 0 = never


def wants_big(conn: sqlite3.Connection, data_dir) -> list[int]:
    """Cut scraps with no sharp photo that were never reopened, oldest first. Never a save in a closed box, nor one
    that is only in boxes kept off the phone."""
    from .auto_publish import skipped_boxes
    from .my_films import own_ids
    ensure_table(conn)
    _tried(conn)
    rows = conn.execute("""SELECT s.post_id, p.shortcode FROM scraps s JOIN posts p ON p.id = s.post_id
        WHERE s.removed = 0 AND s.cuts != '{}' AND p.gone = 0
          AND s.post_id NOT IN (SELECT post_id FROM scrap_big WHERE again = 0 OR again > ?) AND s.post_id NOT IN (SELECT post_id FROM merges)
        ORDER BY s.post_id""", (int(time.time()),)).fetchall()
    own = own_ids(conn) if rows else set()
    off = skipped_boxes(conn, data_dir) if rows else set()

    def off_phone(pid: int) -> bool:
        boxes = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
        return bool(boxes) and boxes <= off
    return [pid for pid, code in rows
            if pid not in own and not (data_dir / "big" / f"{code}.webp").exists() and not closed(conn, pid)
            and not off_phone(pid)]


def _same_picture(small, big) -> bool:
    """The small photo and this one show the same thing: same shape within 2%, and alike when shrunk to a speck.
    A reel's cover and its first frame have the same shape, so the shape alone would not do."""
    from PIL import ImageChops, ImageStat
    if abs(big.height / big.width / (small.height / small.width) - 1) > 0.02:
        return False
    a, b = (im.convert("L").resize((24, 24)) for im in (small, big))
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0] <= 12


def fetch_big(db_path, data_dir, reader, keyframes) -> bool:
    """Reopen the next cut save for its sharp photo. One post, tried once. True if Instagram was asked.
    Called by the reader (runner.py) while it holds the reader lock, never by a publish."""
    import tempfile
    from pathlib import Path
    from PIL import Image
    from . import fetch as F
    from .log import LOG
    if F.cooldown()[0] > 0 or reader.rest() > 0:
        return False
    data_dir = Path(data_dir)
    conn = D.connect(db_path)
    try:
        todo = wants_big(conn, data_dir)
        if not todo:
            return False
        pid = todo[0]
        post = D.get_post(conn, pid)
        code = post["shortcode"]
        with conn:  # before asking: whatever happens, it is not asked again by itself
            conn.execute("INSERT OR REPLACE INTO scrap_big (post_id, at) VALUES (?, ?)", (pid, int(time.time())))
        try:
            with tempfile.TemporaryDirectory() as d, Image.open(data_dir / "thumbs" / f"{code}.webp") as small:
                got = reader.fetch(code, post["url"], Path(d))
                for src in [*got.images[:1], *(keyframes(got.video) if got.video else [])]:
                    if isinstance(src, Path):
                        with Image.open(src) as im:
                            same = _same_picture(small, im)
                    else:
                        same = _same_picture(small, src)
                    if same:
                        if closed(conn, pid):  # the box was closed while this was downloading
                            return True
                        F.make_thumb(src, data_dir / "big" / f"{code}.webp", F.BIG_WIDTH, 80)
                        D.set_state(conn, WAITING, "1")
                        LOG.info("scrapbook: sharp photo of %s kept", code)
                        return True
                LOG.info("scrapbook: %s now shows another picture, the small photo stays", code)
        except Exception as e:  # noqa: BLE001 - the small photo stays; a refusal has already started the 24 h stop
            LOG.warning("scrapbook: no sharp photo of %s: %s", code, e)
            if _NO_NET.search(str(e)) and not isinstance(e, F.LoginTrouble):
                with conn:  # the PC was offline: that says nothing about the post
                    conn.execute("UPDATE scrap_big SET again = ? WHERE post_id = ?", (int(time.time()) + 86400, pid))
        return True
    finally:
        conn.close()
