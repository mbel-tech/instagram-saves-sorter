"""The phone's To sort deck: data/phone/tosort.json, rebuilt at each publish.

Up to 50 To sort posts where the AI named an existing box (the "Put in <box>" groups), biggest group first, the
same order as Sort N on the PC. Posts skipped on the PC or the phone stay out. Each post carries its picture, the
AI's box and up to 3 other boxes. The person answers on the phone; the taps ("file", "sortignore", "sortskip")
come back through the dashboard's tap store and the PC applies them at its next publish (sorter/taps.py).

Never in here: Leave alone or hidden boxes (as choices, or by name), boxes kept off the phone in publish.json,
posts not read yet, gone posts. To sort posts are in no box, so no post from a Leave alone box can get in.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import bulk as BK
from .. import db as D
from .. import sorting as SR
from .phone import _picture

SIZE = 50
MAX_PICTURES = 3 * 1024 * 1024  # base64 picture text in the whole deck (the person approved "up to about 3 MB")


def _skipped(conn) -> set[int]:
    SR.ensure_table(conn)
    return {r[0] for r in conn.execute("SELECT post_id FROM sort_skips")}


def _url(conn, pid: int, sc: str) -> str:
    row = conn.execute("SELECT url FROM posts WHERE id = ?", (pid,)).fetchone()
    url = str(row[0] or "") if row else ""
    return url if url.startswith("https://www.instagram.com/") else f"https://www.instagram.com/p/{sc}/"


def deck(conn: sqlite3.Connection, snap, thumbs_dir: Path, size: int = SIZE) -> dict:
    idx = snap.index
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    on_phone = {b["id"] for b in idx["boxes"]}  # publish.json "hidden_boxes" (and their sub-boxes) are not in here
    allowed = {b["id"]: b for b in SR.target_boxes(conn) if b["id"] not in off and b["id"] in on_phone}
    posts = {p["id"]: p for p in idx["posts"] if not p["boxes"]}
    skipped = _skipped(conn)

    from .. import learning as LR
    learned = LR.Learned(conn)
    out: list[dict] = []
    left = 0
    picture_bytes = 0
    for g in BK.inbox_groups(conn):
        if g["kind"] != "box" or g.get("box_id") not in allowed:
            continue
        for pid in g["ids"]:
            if pid in skipped or pid not in posts:
                continue
            left += 1
            if len(out) >= size:
                continue
            p = posts[pid]
            yes = allowed[g["box_id"]]
            ch = SR.choices(conn, pid, learned=learned)
            chips: list[dict] = []
            for b in [ch.get("yes"), *ch.get("chips", [])]:
                if b and b["id"] in allowed and b["id"] != yes["id"] and all(c["id"] != b["id"] for c in chips):
                    chips.append(b)
            chips = chips[:3]
            thumb = _picture(p["sc"], thumbs_dir) if picture_bytes < MAX_PICTURES else ""
            if picture_bytes + len(thumb) > MAX_PICTURES:
                thumb = ""
            picture_bytes += len(thumb)
            entry = {"id": pid, "sc": p["sc"], "title": p.get("title") or "", "author": p.get("author") or "",
                     "summary": (p.get("summary") or "")[:240], "url": _url(conn, pid, p["sc"]),
                     "thumb": thumb, "box": {"id": yes["id"], "path": yes["path"]},
                     "chips": [{"id": b["id"], "path": b["path"]} for b in chips]}
            out.append(entry)
    return {"v": 2, "id": "tosort", "label": "To sort", "view": "deck", "updated_at": idx["updated_at"],
            "left": left, "posts": out}
