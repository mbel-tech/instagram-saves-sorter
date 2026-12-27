"""The home page's status line: one sentence per part of the sorter, green when fine, red when it needs you."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import config
from . import db as D
from . import settings as ST
from . import usage as U
from .backup import last_backup_at

PACE_POSTS = 50


def ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "never"
    now = now if now is not None else time.time()
    s = max(0, now - ts)
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} minutes ago"
    if s < 2 * 3600:
        return "an hour ago"
    if s < 24 * 3600:
        return f"{int(s // 3600)} hours ago"
    days = int(s // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def hours_left(conn: sqlite3.Connection, left: int) -> str:
    """'about 31 hours left' from the pace of the last 50 posts read; '' when there is no pace yet."""
    if left <= 0:
        return ""
    times = [r[0] for r in conn.execute("SELECT analysed_at FROM analysis WHERE analysed_at IS NOT NULL "
                                        "ORDER BY analysed_at DESC LIMIT ?", (PACE_POSTS,))]
    if len(times) < 5:
        return ""
    per_post = (times[0] - times[-1]) / (len(times) - 1)
    if per_post <= 0:
        return ""
    secs = per_post * left
    if secs < 3600:
        return f"about {max(1, round(secs / 60))} minutes left"
    if secs < 72 * 3600:
        return f"about {round(secs / 3600)} hours left"
    return f"about {round(secs / 86400)} days left"


def lines(conn: sqlite3.Connection, data_dir: Path, *, run: dict, sync: dict, schedule_on: bool | None,
          publish_project: str = "", now: float | None = None) -> list[dict]:
    """[{"what", "text", "ok"}]; ok is True (green), False (red) or None (nothing to say yet)."""
    now = now if now is not None else time.time()
    out = []

    ig = D.get_state(conn, "instagram_problem")
    login = ST.login_on(data_dir)
    from .fetch import cooldown
    resting = cooldown()[0]
    if not login and resting > 0:
        until = time.strftime("%a %H:%M", time.localtime(time.time() + resting))
        out.append({"what": "Instagram", "ok": False, "text": "Instagram refused a request. The sorter asks it "
                                                              f"nothing until {until}."})
    elif not login:
        out.append({"what": "Instagram", "ok": None, "text": "Instagram login is off (Settings). The sorter reads "
                                                             "captions, and can open public posts without a login."})
    elif sync.get("paused"):
        out.append({"what": "Instagram", "ok": False, "text": "Instagram login needs you: " + (sync.get("message")
                                                                                         or "the weekly check is paused.")})
    elif ig:
        out.append({"what": "Instagram", "ok": False, "text": f"Instagram downloads failed {ago(ig['at'], now)}. "
                                                             f"Log in to Instagram in {config.browser_label()} again."})
    elif conn.execute("SELECT 1 FROM analysis WHERE status = 'done' LIMIT 1").fetchone() or sync.get("last"):
        out.append({"what": "Instagram", "ok": True, "text": "Instagram login works."})
    else:
        out.append({"what": "Instagram", "ok": None, "text": "Nothing read from Instagram yet."})

    cp = D.get_state(conn, "claude_problem")
    if cp:
        out.append({"what": "Claude", "ok": False, "text": f"Claude stopped working {ago(cp['at'], now)}: {cp['value']}"})
    else:
        out.append({"what": "Claude", "ok": True, "text": "Claude is working."})

    last = sync.get("last")
    if not login:
        out.append({"what": "Weekly check", "ok": None, "text": "No weekly check while the Instagram login is off. "
                                                                "New saves come in with a new export."})
    elif sync.get("running"):
        out.append({"what": "Weekly check", "ok": True, "text": "Checking Instagram for new saves now."})
    elif last:
        fresh = now - (last.get("started_at") or 0) < 8 * 86400
        good = last.get("status") == "ok"
        text = f"Last weekly check {ago(last.get('started_at'), now)}: {last.get('message') or last.get('status')}"
        if schedule_on is False:
            text += " The weekly check is off (Settings)."
        out.append({"what": "Weekly check", "ok": good and (fresh or schedule_on is False), "text": text})
    else:
        out.append({"what": "Weekly check", "ok": None if schedule_on is not True else False,
                    "text": "No weekly check yet." + (" Turn it on in Settings." if schedule_on is False else "")})

    pub = D.get_state(conn, "last_publish")
    if pub:
        text = f"Last publish to your phone {ago(pub['at'], now)}."
        err = D.get_state(conn, "auto_publish_error")
        if err and err["at"] >= pub["at"]:
            text += f" The last automatic try ({ago(err['at'], now)}) failed: {err['value']}"
        out.append({"what": "Phone", "ok": not (err and err["at"] >= pub["at"]), "text": text})
    else:
        out.append({"what": "Phone", "ok": None if not publish_project else False,
                    "text": "Not published to your phone yet."})

    b = last_backup_at(data_dir)
    out.append({"what": "Backup", "ok": bool(b) and now - b < 8 * 86400,
                "text": f"Last backup {ago(b, now)}." if b else "No backup yet. Make one in Settings."})

    if run.get("running"):
        left = hours_left(conn, run.get("left", 0))
        out.append({"what": "Reading", "ok": True,
                    "text": f"Reading your posts, {left}." if left else "Reading your posts."})
    return out


def credits(conn: sqlite3.Connection, data_dir: Path) -> dict:
    return U.month_total(conn, ST.load(data_dir))


def progress(conn: sqlite3.Connection) -> dict:
    """How far reading has got, for the progress bar. Posts only in Leave alone or hidden boxes, merged posts and
    posts no longer on Instagram don't count: they are never read."""
    skip_boxes = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    boxes: dict[int, set[int]] = {}
    for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections"):
        boxes.setdefault(pid, set()).add(cid)
    skip = {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    skip |= {r[0] for r in conn.execute("SELECT id FROM posts WHERE gone = 1")}
    from .my_films import own_ids
    skip |= own_ids(conn)  # films added by hand: there is nothing to read
    if skip_boxes:
        skip |= {pid for pid, cs in boxes.items() if cs <= skip_boxes}
    posts = {r[0] for r in conn.execute("SELECT id FROM posts")} - skip
    status = {r[0]: r[1] for r in conn.execute("SELECT post_id, status FROM analysis")}
    read = {p for p in posts if status.get(p) == "done"}
    failed = sum(1 for p in posts if status.get(p) == "failed")
    in_box = sum(1 for p in read if boxes.get(p, set()) - skip_boxes)
    total = len(posts)
    out = {"total": total, "read": len(read), "failed": failed, "in_box": in_box, "to_sort": len(read) - in_box,
           "percent": round(100 * len(read) / total, 1) if total else 0.0}
    try:
        out["flagged"] = conn.execute("SELECT COUNT(DISTINCT post_id) FROM flags WHERE status = 'open'").fetchone()[0]
    except sqlite3.OperationalError:  # Needs a look arrives with a later version
        pass
    return out
