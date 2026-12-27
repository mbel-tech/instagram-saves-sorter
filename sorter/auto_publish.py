"""Publish to the phone by itself: at most once every `auto_publish_hours` (settings.json, 2 by default, 0 = off),
and only when posts were filed into a box since the last publish, or the scrapbook changed from the phone. To know
about the second, it also collects the phone's taps by itself, at most every LOOK_EVERY seconds.

Filings into Leave alone, hidden or phone-hidden boxes (and boxes inside them) never count: they are not looked at
and never cause a publish. The upload is the same one the Publish button makes (sorter/publish/deploy.py); this
module only decides when. A failed try waits for the next interval, so a signed-out wrangler is not retried every
few minutes. It also runs while posts are being read, so a long Understand all run shows up on the phone as it
goes. Nothing here talks to Instagram or Claude.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from . import db as D
from . import settings as ST

CHECK_EVERY = 600  # seconds between looks at the clock; the real interval is auto_publish_hours
LOOK_EVERY = 1800  # seconds between two looks for phone taps when nothing else is due
DEFAULT_HOURS = 2.0
TAPS_ERROR = "Phone taps not collected:"


def hours(data_dir: Path) -> float:
    try:
        h = float(ST.load(data_dir).get("auto_publish_hours", DEFAULT_HOURS))
    except (TypeError, ValueError):
        return DEFAULT_HOURS
    return h if h >= 0 else DEFAULT_HOURS


def skipped_boxes(conn, data_dir: Path) -> set[int]:
    """Leave alone and hidden boxes, the boxes kept off the phone, and every box inside any of them."""
    from .publish.snapshot import load_settings
    off_phone = {int(x) for x in load_settings(data_dir).get("hidden_boxes", []) if str(x).isdigit()}
    if off_phone:
        marks = ",".join("?" * len(off_phone))
        rows = conn.execute(
            f"""WITH RECURSIVE d(id) AS (SELECT id FROM collections WHERE id IN ({marks})
                                        UNION SELECT c.id FROM collections c JOIN d ON c.parent_id = d.id)
                SELECT id FROM d""", tuple(off_phone)).fetchall()
        off_phone = {r[0] for r in rows}
    return D.left_alone_boxes(conn) | D.hidden_boxes(conn) | off_phone


def new_filings(conn, data_dir: Path, since: int) -> int:
    """Posts filed into a box after `since` (unix seconds), counting only boxes that may go to the phone."""
    skip = skipped_boxes(conn, data_dir)
    rows = conn.execute("SELECT collection_id FROM post_collections WHERE added_at > ?", (int(since),)).fetchall()
    return sum(1 for r in rows if r[0] not in skip)


def may_publish(conn, data_dir: Path, now: float) -> bool:
    """On, set up, and the interval since the last publish (or try) has passed."""
    from .publish.snapshot import load_settings
    h = hours(data_dir)
    if h <= 0 or not load_settings(data_dir).get("cloudflare_project"):
        return False
    pub = D.get_state(conn, "last_publish")
    tried = D.get_state(conn, "auto_publish_tried")
    last = max(pub["at"] if pub else 0, tried["at"] if tried else 0)
    return now - last >= h * 3600


def scraps_waiting(conn) -> int:
    """Scrapbook changes collected from the phone and not published yet."""
    from .scrapbook import WAITING
    st = D.get_state(conn, WAITING)
    return int(st["value"]) if st and str(st["value"]).isdigit() else 0


def due(conn, data_dir: Path, now: float | None = None) -> int:
    """How many new filings and scrapbook changes make a publish due now; 0 means not due (off, too soon, or
    nothing new)."""
    now = time.time() if now is None else now
    if not may_publish(conn, data_dir, now):
        return 0
    pub = D.get_state(conn, "last_publish")
    return new_filings(conn, data_dir, pub["at"] if pub else 0) + scraps_waiting(conn)


def look_for_taps(conn, data_dir: Path, *, lock, collect, now: float) -> None:
    """Collect the phone's taps when a publish would be allowed but nothing is due yet."""
    with lock:
        st = D.get_state(conn, "taps_looked")
        if not may_publish(conn, data_dir, now) or (st and now - st["at"] < LOOK_EVERY):
            return
        D.set_state(conn, "taps_looked")
    error = (collect() or {}).get("error", "")
    with lock:
        shown = D.get_state(conn, "auto_publish_error")
        if error:  # wrangler signed out, Node missing: shown on the home page like a failed publish
            from .log import LOG
            LOG.warning("phone taps not collected: %s", error)
            D.set_state(conn, "auto_publish_error", f"{TAPS_ERROR} {error}"[:300])
        elif shown and shown["value"].startswith(TAPS_ERROR):
            D.clear_state(conn, "auto_publish_error")


def tick(conn, data_dir: Path, *, lock, publishing: threading.Lock, publish, collect=None,
         now: float | None = None) -> str:
    """One look: publish if due. `publish()` does the upload; `publishing` is the lock the Publish button uses;
    `collect()` takes in the phone's taps. Returns what happened, for the log ("" when nothing was due)."""
    now = time.time() if now is None else now
    if not publishing.acquire(blocking=False):  # a publish is already going
        return ""
    try:
        with lock:
            n = due(conn, data_dir, now)
        if not n and collect:
            look_for_taps(conn, data_dir, lock=lock, collect=collect, now=now)
            with lock:
                n = due(conn, data_dir, now)
        if not n:
            return ""
        with lock:
            D.set_state(conn, "auto_publish_tried", str(n))
        try:
            publish()
        except Exception as e:  # noqa: BLE001 - shown on the home page, tried again next interval
            with lock:
                D.set_state(conn, "auto_publish_error", str(e)[:300])
            return f"automatic publish failed: {e}"
        with lock:
            D.clear_state(conn, "auto_publish_error")
        return f"published to the phone by itself ({n} new)"
    finally:
        publishing.release()


def start(conn, data_dir: Path, *, lock, publishing: threading.Lock, publish,
          stop: threading.Event | None = None) -> threading.Thread:
    stop = stop or threading.Event()

    def collect():
        from . import taps as TP
        from .publish.snapshot import load_settings
        return TP.collect(conn, str(load_settings(data_dir).get("cloudflare_project") or ""), lock=lock)

    def loop():
        from .log import LOG
        while not stop.wait(CHECK_EVERY):
            try:
                msg = tick(conn, data_dir, lock=lock, publishing=publishing, publish=publish, collect=collect)
                if msg:
                    LOG.info("%s", msg)
            except Exception as e:  # noqa: BLE001 - never stop the app for this
                LOG.warning("automatic publish check stopped: %s", e)
    t = threading.Thread(target=loop, name="auto-publish", daemon=True)
    t.start()
    return t
