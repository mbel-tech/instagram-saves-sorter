"""Load parsed export data into the library without ever deleting or overwriting user data."""
import sqlite3
import time
from dataclasses import dataclass, field

from .export_parser import ExportData, SavedPost


def ensure_export_meta(conn: sqlite3.Connection) -> None:
    """Caption, hashtags, brand partners and post kind from the export (created on demand: no schema bump)."""
    conn.execute("CREATE TABLE IF NOT EXISTS export_meta (post_id INTEGER PRIMARY KEY, caption TEXT NOT NULL "
                 "DEFAULT '', hashtags TEXT NOT NULL DEFAULT '', partners TEXT NOT NULL DEFAULT '', "
                 "kind TEXT NOT NULL DEFAULT '')")


def export_meta(conn: sqlite3.Connection, pid: int) -> dict:
    ensure_export_meta(conn)
    row = conn.execute("SELECT caption, hashtags, partners, kind FROM export_meta WHERE post_id = ?",
                       (pid,)).fetchone()
    return dict(zip(("caption", "hashtags", "partners", "kind"), row)) if row else \
        {"caption": "", "hashtags": "", "partners": "", "kind": ""}


@dataclass
class ImportSummary:
    new_posts: int = 0
    existing_posts: int = 0
    new_collections: int = 0
    new_memberships: int = 0
    new_collection_ids: list[int] = field(default_factory=list)


def _upsert_post(conn: sqlite3.Connection, p: SavedPost, now: int, seen: dict[str, int], s: ImportSummary) -> int:
    if p.shortcode in seen:
        return seen[p.shortcode]
    cur = conn.execute(
        "INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(shortcode) DO NOTHING",
        (p.shortcode, p.url, p.author, p.saved_at, now),
    )
    if cur.rowcount:
        s.new_posts += 1
        conn.execute("INSERT INTO cards_fts (post_id, author) VALUES (?, ?)", (cur.lastrowid, p.author))
    else:
        s.existing_posts += 1
    pid = conn.execute("SELECT id FROM posts WHERE shortcode = ?", (p.shortcode,)).fetchone()[0]
    seen[p.shortcode] = pid
    if p.caption or p.hashtags or p.partners or p.kind:
        # Facts from the export only; never overwrites a card. A re-import fills these in for older posts.
        conn.execute(
            """INSERT INTO export_meta (post_id, caption, hashtags, partners, kind) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(post_id) DO UPDATE SET
                 caption = CASE WHEN excluded.caption != '' THEN excluded.caption ELSE caption END,
                 hashtags = CASE WHEN excluded.hashtags != '' THEN excluded.hashtags ELSE hashtags END,
                 partners = CASE WHEN excluded.partners != '' THEN excluded.partners ELSE partners END,
                 kind = CASE WHEN excluded.kind != '' THEN excluded.kind ELSE kind END""",
            (pid, p.caption, p.hashtags, p.partners, p.kind))
    return pid


def import_export(conn: sqlite3.Connection, data: ExportData) -> ImportSummary:
    s = ImportSummary()
    now = int(time.time())
    ensure_export_meta(conn)
    seen: dict[str, int] = {}
    with conn:
        for p in data.posts:
            _upsert_post(conn, p, now, seen, s)
        for c in data.collections:
            # found anywhere: you may have moved it inside another box
            row = conn.execute("SELECT id FROM collections WHERE name = ? AND source = 'instagram' ORDER BY id",
                               (c.name,)).fetchone()
            if row:
                cid = row[0]
            else:
                cid = conn.execute("INSERT INTO collections (name, created_at, source) VALUES (?, ?, 'instagram')",
                                   (c.name, c.created_at)).lastrowid
                s.new_collections += 1
                s.new_collection_ids.append(cid)
            for p in c.posts:
                pid = _upsert_post(conn, p, now, seen, s)
                if conn.execute("SELECT 1 FROM hidden_memberships WHERE post_id = ? AND collection_id = ?",
                                (pid, cid)).fetchone():
                    continue  # you moved it out of this collection in the sorter: an import must not bring it back
                cur = conn.execute(
                    "INSERT INTO post_collections (post_id, collection_id, added_at, how) VALUES (?, ?, ?, 'instagram') "
                    "ON CONFLICT DO NOTHING",
                    (pid, cid, p.saved_at or None),
                )
                s.new_memberships += cur.rowcount
    return s
