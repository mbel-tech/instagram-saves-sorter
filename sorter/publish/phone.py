"""What the phone's box views show: one file per box group (data/phone/<group>.json) plus a small index.

The Scriptable script downloads these with the Cloudflare Access service token and shows them itself, so there is
no login on the phone. Hidden and Leave alone boxes, and everything only in them, never get in here.
Each post carries its picture inline (a small WebP as a data: URL), so a whole box is one download.
"""
from __future__ import annotations

import base64
import sqlite3
import unicodedata
from pathlib import Path

from .. import db as D
from ..types import STATUSES

# group id -> (label, box types, view)
GROUPS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "media": ("Media", ("films_tv", "books", "games", "podcasts"), "list"),
    "places": ("Places", ("places",), "map"),
    "food": ("Food", ("recipes",), "grid"),
    "workouts": ("Workouts", ("workouts",), "grid"),
    "shopping": ("Shopping", ("shopping",), "grid"),
    "tattoo": ("Tattoo", ("tattoo_artists",), "grid"),
    "furniture": ("Furniture", ("furniture",), "grid"),
}
DEFAULT_WIDGET = ["media", "places", "food"]
# The status the phone's Done button sends, per type.
DONE = {"films_tv": "watched", "books": "read", "games": "played", "podcasts": "listened", "places": "been", "recipes": "cooked", "workouts": "tried",
        "shopping": "bought", "furniture": "bought", "tattoo_artists": "done"}
TODO_STATUS = {"films_tv": "to watch", "books": "to read", "games": "to play", "podcasts": "to listen"}
MAX_THUMB = 60 * 1024
MAX_GROUP_PICTURES = 16 * 1024 * 1024  # base64 picture text per box file (Cloudflare Pages takes 25 MB); older posts past it show none
_FIELDS = ("city", "price", "currency", "year", "status")


def _fold(s) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if not unicodedata.combining(c)).lower().strip()


def media_kind(ptype: str, kind) -> str:
    if ptype == "books":
        return "Books"
    if ptype == "games":
        return "Videogames"
    if ptype == "podcasts":
        return "Podcasts"
    k = _fold(kind)
    return "TV series" if any(w in k for w in ("series", "tv", "show")) else "Movies"


def _picture(sc: str, thumbs_dir: Path) -> str:
    """pics/<sc>.webp (real cover, poster, landmark or meal crop) when there is one, else the post's thumbnail."""
    for d in (Path(thumbs_dir).parent / "pics", Path(thumbs_dir)):
        p = d / f"{sc}.webp"
        try:
            if p.is_file():
                data = p.read_bytes()
                if len(data) <= MAX_THUMB:
                    return "data:image/webp;base64," + base64.b64encode(data).decode()
        except OSError:
            continue
    return ""


def widget_choice(raw) -> list[str]:
    """publish.json "phone_widget": known group ids only, in the given order, no repeats."""
    if not isinstance(raw, list):
        return list(DEFAULT_WIDGET)
    out = []
    for g in raw:
        if isinstance(g, str) and g in GROUPS and g not in out:
            out.append(g)
    return out


def phone_data(conn: sqlite3.Connection, snap, thumbs_dir: Path, widget: list[str]) -> tuple[dict, dict[str, dict]]:
    idx = snap.index
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    boxes = {b["id"]: b for b in idx["boxes"]}

    def btype(bid):
        seen = set()
        b = boxes.get(bid)
        while b and b["id"] not in seen:
            seen.add(b["id"])
            if b.get("type") and b["type"] != "none":
                return b["type"]
            b = boxes.get(b.get("parent"))
        return "none"

    group_of_type = {t: g for g, (_, types, _) in GROUPS.items() for t in types}
    posts: dict[str, list[dict]] = {g: [] for g in GROUPS}
    todo = {g: 0 for g in GROUPS}
    picture_bytes = {g: 0 for g in GROUPS}
    # A post in any Leave alone or hidden box stays off the phone: the PC refuses taps on it anyway
    in_off = {r[0] for r in conn.execute(
        f"SELECT DISTINCT post_id FROM post_collections WHERE collection_id IN ({','.join('?' * len(off))})",
        tuple(off)).fetchall()} if off else set()
    for p in sorted(idx["posts"], key=lambda p: (-(p.get("saved") or 0), p["id"])):
        if p["id"] in in_off:
            continue
        card = snap.cards.get(p["id"]) or {}
        f = card.get("fields") or {}
        placed = set()
        for bid in p["boxes"]:
            if bid in off:
                continue
            t = btype(bid)
            g = group_of_type.get(t)
            if not g or g in placed:
                continue
            placed.add(g)
            entry = {"id": p["id"], "sc": p["sc"], "title": p.get("title") or "", "type": t,
                     "author": p.get("author") or "", "url": card.get("url") or "",
                     "statuses": list(STATUSES.get(t, ())), "done": DONE.get(t, "")}
            for k in _FIELDS:
                v = f.get(k)
                if v not in (None, ""):
                    entry[k] = v
            if f.get("where_to_watch"):
                entry["where"] = f["where_to_watch"]
            small = p.get("f") or {}
            if small.get("lat") is not None and small.get("lon") is not None:
                entry["lat"], entry["lon"] = small["lat"], small["lon"]
            if g == "media":
                entry["kind"] = media_kind(t, f.get("kind"))
            thumb = _picture(p["sc"], thumbs_dir) if picture_bytes[g] < MAX_GROUP_PICTURES else ""
            if picture_bytes[g] + len(thumb) > MAX_GROUP_PICTURES:
                thumb = ""  # keeps the box file small enough to open on weak signal; newest posts keep pictures
            picture_bytes[g] += len(thumb)
            entry["thumb"] = thumb
            entry = {k: v for k, v in entry.items() if v not in (None, "", []) or k in ("id", "title", "type", "thumb")}
            posts[g].append(entry)
            if TODO_STATUS.get(t) and _fold(f.get("status")) in ("", TODO_STATUS[t]):
                todo[g] += 1

    now = idx["updated_at"]
    groups = {g: {"v": 2, "id": g, "label": GROUPS[g][0], "view": GROUPS[g][2], "updated_at": now, "posts": ps}
              for g, ps in posts.items() if ps}
    index = {"v": 2, "updated_at": now, "widget": [g for g in widget_choice(widget) if g in groups],
             "groups": [{"id": g, "label": GROUPS[g][0], "view": GROUPS[g][2], "count": len(groups[g]["posts"]),
                         "todo": todo[g]} for g in GROUPS if g in groups]}
    return index, groups
