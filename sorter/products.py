"""Shopping posts with several products: one entry per product, each with its own picture.

A gift guide or a carousel shows one product per slide. Claude lists every product it reads; each becomes an entry
in the Shopping box with its own status, and YOLO-World (sorter/detect.py) cuts the product out of its slide or
frame, using a short description Claude gives ("fountain pen") as the words to look for. Without the detector, or
when it finds nothing, the product gets the whole slide as its picture.

Posts in Leave alone or hidden boxes are never read, so they never get products; save() also refuses them.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .types import BUY_STATUSES

PRODUCT_TYPES = ("shopping",)
FIELDS = ("name", "brand", "price", "shop")
CROP_SIDE = 640
PAD = 0.06  # a little room around the detected box


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS post_products (
        post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        idx INTEGER NOT NULL,
        name TEXT NOT NULL DEFAULT '', brand TEXT NOT NULL DEFAULT '', price TEXT NOT NULL DEFAULT '',
        shop TEXT NOT NULL DEFAULT '', looks_like TEXT NOT NULL DEFAULT '', slide INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT '',
        image TEXT NOT NULL DEFAULT '',   -- file name in the thumbs folder, "" when none
        found_by TEXT NOT NULL DEFAULT '', -- "detector" (cut out), "slide" (whole slide) or ""
        edited INTEGER NOT NULL DEFAULT 0, -- you changed it: a new read never replaces this list
        PRIMARY KEY (post_id, idx))""")


def image_name(shortcode: str, idx: int) -> str:
    return f"{shortcode}-p{idx}.webp"


def for_post(conn: sqlite3.Connection, pid: int) -> list[dict]:
    ensure_table(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM post_products WHERE post_id = ? ORDER BY idx", (pid,))]


def for_posts(conn: sqlite3.Connection, pids) -> dict[int, list[dict]]:
    ensure_table(conn)
    want = set(pids)
    out: dict[int, list[dict]] = {}
    for r in conn.execute("SELECT * FROM post_products ORDER BY post_id, idx"):
        if r["post_id"] in want:
            out.setdefault(r["post_id"], []).append(dict(r))
    return out


def _clean(items) -> list[dict]:
    out, seen = [], set()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        row = {k: str(it.get(k) or "").strip()[:200] for k in (*FIELDS, "looks_like")}
        if not row["name"]:
            continue
        key = (row["name"].casefold(), row["brand"].casefold())
        if key in seen:
            continue
        seen.add(key)
        try:
            row["slide"] = max(0, int(str(it.get("slide") or "0").strip() or 0))
        except ValueError:
            row["slide"] = 0
        out.append(row)
    return out[:30]


def save(conn: sqlite3.Connection, pid: int, items) -> list[dict] | None:
    """Replace the post's products with a new read. Returns the saved rows, or None when nothing changed: the
    post is left alone or hidden, or you edited its products (yours are kept)."""
    from . import db as D
    ensure_table(conn)
    if pid in D.left_alone_posts(conn):
        return None
    if conn.execute("SELECT 1 FROM post_products WHERE post_id = ? AND edited = 1", (pid,)).fetchone():
        return None
    rows = _clean(items)
    old = {r["name"].casefold(): r["status"] for r in for_post(conn, pid)}
    with conn:
        conn.execute("DELETE FROM post_products WHERE post_id = ?", (pid,))
        for i, r in enumerate(rows, 1):
            conn.execute("""INSERT INTO post_products (post_id, idx, name, brand, price, shop, looks_like, slide, status)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (pid, i, r["name"], r["brand"], r["price"], r["shop"], r["looks_like"], r["slide"],
                          old.get(r["name"].casefold(), "")))  # a status you set survives a new read
    return for_post(conn, pid)


def set_status(conn: sqlite3.Connection, pid: int, idx: int, status: str) -> None:
    ensure_table(conn)
    if status and status not in BUY_STATUSES:
        raise ValueError(f"Unknown status: {status}")
    with conn:
        conn.execute("UPDATE post_products SET status = ? WHERE post_id = ? AND idx = ?", (status, pid, idx))


def edit(conn: sqlite3.Connection, pid: int, idx: int, **values) -> None:
    """You changed a product: saved as typed, and the list is no longer replaced by a new read."""
    ensure_table(conn)
    sets = {k: str(v).strip()[:200] for k, v in values.items() if k in FIELDS}
    if not sets:
        return
    with conn:
        conn.execute(f"UPDATE post_products SET {', '.join(f'{k} = ?' for k in sets)} WHERE post_id = ? AND idx = ?",
                     (*sets.values(), pid, idx))
        conn.execute("UPDATE post_products SET edited = 1 WHERE post_id = ?", (pid,))


def remove(conn: sqlite3.Connection, pid: int, idx: int) -> None:
    ensure_table(conn)
    with conn:
        conn.execute("DELETE FROM post_products WHERE post_id = ? AND idx = ?", (pid, idx))
        conn.execute("UPDATE post_products SET edited = 1 WHERE post_id = ?", (pid,))


def has_named(conn: sqlite3.Connection, pid: int) -> bool:
    ensure_table(conn)
    return conn.execute("SELECT 1 FROM post_products WHERE post_id = ? AND name != ''", (pid,)).fetchone() is not None


# -- pictures --------------------------------------------------------------------------------------------------

def _crop(im, box):
    w, h = im.size
    x1, y1, x2, y2 = box
    px, py = (x2 - x1) * PAD, (y2 - y1) * PAD
    return im.crop((max(0, int(x1 - px)), max(0, int(y1 - py)), min(w, int(x2 + px)), min(h, int(y2 + py))))


def _choose(hits, slide: int):
    """The product's own slide when the detector found it there, else its best box anywhere."""
    if not hits:
        return None
    on_slide = [h for h in hits if h.image == slide - 1] if slide else []
    return (on_slide or hits)[0]


def make_pictures(conn: sqlite3.Connection, pid: int, shortcode: str, images: list, out_dir: Path,
                  model_dir: Path, find=None) -> int:
    """Give each product of the post a picture: cut out by the detector, or its whole slide. images are the
    post's slides, then its video frames (PIL images), in order. Returns how many pictures were written."""
    rows = for_post(conn, pid)
    if not rows or not images:
        return 0
    from .log import LOG
    hits = {}
    if find is None:
        from . import detect
        find = (lambda ims, words: detect.find(ims, words, model_dir)) if detect.available() else None
    if find is not None:
        try:
            hits = find(images, [r["looks_like"] or r["name"] for r in rows])
        except Exception as e:  # noqa: BLE001 - the detector is a nice-to-have; slides still work
            LOG.warning("product detector failed for %s: %s", shortcode, e)
            hits = {}
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for r in rows:
        hit = _choose(hits.get(r["looks_like"] or r["name"]), r["slide"])
        if hit is not None:
            pic, how = _crop(images[hit.image].convert("RGB"), hit.box), "detector"
        elif 0 < r["slide"] <= len(images):
            pic, how = images[r["slide"] - 1].convert("RGB"), "slide"
        elif len(rows) == 1:
            pic, how = images[0].convert("RGB"), "slide"
        else:
            continue  # no idea where it is: better no picture than another product's
        pic = pic.copy()
        pic.thumbnail((CROP_SIDE, CROP_SIDE))
        name = image_name(shortcode, r["idx"])
        pic.save(out_dir / name, "WEBP", quality=82)
        with conn:
            conn.execute("UPDATE post_products SET image = ?, found_by = ? WHERE post_id = ? AND idx = ?",
                         (name, how, pid, r["idx"]))
        written += 1
    return written
