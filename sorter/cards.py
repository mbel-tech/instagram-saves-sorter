"""Catalogue cards: what is known about each post, and searching them."""
import json
import re
import sqlite3
import time

MULTI_VALUE_FIELDS = ("styles",)


def split_values(field: str, v) -> list[str]:
    """The group values of one field: comma-separated only for multi-value fields."""
    if v is None:
        return []
    parts = str(v).split(",") if field in MULTI_VALUE_FIELDS else [str(v)]
    return [x.strip() for x in parts if x.strip()]


def groups_from_posts(rows, field: str) -> list[tuple[str, int]]:
    """Automatic sub-boxes from already-loaded post rows that carry a card_fields JSON column."""
    groups: dict[str, list] = {}
    for r in rows:
        try:
            f = json.loads(r["card_fields"] or "{}")
        except json.JSONDecodeError:
            continue
        for part in set(split_values(field, f.get(field))):
            g = groups.setdefault(part.casefold(), [part, 0])
            g[1] += 1
            if part[:1].isupper() and not g[0][:1].isupper():
                g[0] = part
    return sorted(((n, c) for n, c in groups.values()), key=lambda x: (-x[1], x[0].casefold()))


def in_group(row, field: str, value: str) -> bool:
    try:
        f = json.loads(row["card_fields"] or "{}")
    except json.JSONDecodeError:
        return False
    return value.strip().casefold() in [x.casefold() for x in split_values(field, f.get(field))]


_KEYS = ("summary", "notes", "tags", "transcript", "screen_text")


def get_card(conn: sqlite3.Connection, post_id: int) -> dict:
    r = conn.execute("SELECT * FROM cards WHERE post_id = ?", (post_id,)).fetchone()
    if r is None:
        return {**{k: "" for k in _KEYS}, "fields": {}, "sources": {}, "updated_at": None}
    card = dict(r)
    try:
        card["fields"] = json.loads(card["fields"] or "{}")
    except json.JSONDecodeError:
        card["fields"] = {}
    try:
        card["sources"] = json.loads(card.get("sources") or "{}")
    except json.JSONDecodeError:
        card["sources"] = {}
    return card


SOURCES = ("ai", "comments", "lookup", "confirmed", "you")
GUESSED = ("ai", "comments", "lookup")  # shown with a dotted mark: not checked against a catalogue or map


def save_card(conn: sqlite3.Connection, post_id: int, *, summary=None, notes=None, tags=None,
              fields=None, transcript=None, screen_text=None, sources: dict | None = None) -> dict:
    """sources: {field: where its value came from} for the fields this call sets. A field whose value is
    emptied loses its source."""
    card = get_card(conn, post_id)
    given = dict(summary=summary, notes=notes, tags=tags, transcript=transcript, screen_text=screen_text)
    for k, v in given.items():
        if v is not None:
            card[k] = v
    if fields is not None:
        card["fields"] = {k: v for k, v in fields.items() if v not in (None, "")}
    src = {**card.get("sources", {}), **{k: v for k, v in (sources or {}).items() if v in SOURCES}}
    card["sources"] = {k: v for k, v in src.items() if k in card["fields"]}
    author = conn.execute("SELECT author FROM posts WHERE id = ?", (post_id,)).fetchone()
    with conn:
        conn.execute(
            """INSERT INTO cards (post_id, summary, notes, tags, fields, transcript, screen_text, updated_at, sources)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(post_id) DO UPDATE SET summary=excluded.summary, notes=excluded.notes,
                 tags=excluded.tags, fields=excluded.fields, transcript=excluded.transcript,
                 screen_text=excluded.screen_text, updated_at=excluded.updated_at, sources=excluded.sources""",
            (post_id, card["summary"], card["notes"], card["tags"], json.dumps(card["fields"], ensure_ascii=False),
             card["transcript"], card["screen_text"], int(time.time()), json.dumps(card["sources"])),
        )
        conn.execute("DELETE FROM cards_fts WHERE post_id = ?", (post_id,))
        conn.execute(
            "INSERT INTO cards_fts (post_id, author, summary, notes, tags, fields, transcript, screen_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (post_id, author[0] if author else "", card["summary"], card["notes"], card["tags"],
             " ".join(str(v) for v in card["fields"].values()), card["transcript"], card["screen_text"]),
        )
    from .recipes import refresh_quietly
    refresh_quietly(conn, post_id)  # a recipe's .md file follows every edit
    return card


def _fts_query(q: str) -> str:
    terms = re.findall(r"\w+", q or "", flags=re.UNICODE)
    return " ".join('"' + t.replace('"', '""') + '"*' for t in terms)


def search(conn: sqlite3.Connection, q: str, limit: int = 100) -> list[sqlite3.Row]:
    fq = _fts_query(q)
    if not fq:
        return []
    return conn.execute(
        """SELECT p.*, COALESCE(c.summary, '') AS summary FROM cards_fts f
           JOIN posts p ON p.id = f.post_id LEFT JOIN cards c ON c.post_id = p.id
           WHERE cards_fts MATCH ? AND p.id NOT IN (SELECT post_id FROM merges) ORDER BY rank LIMIT ?""",
        (fq, limit),
    ).fetchall()


def group_values(conn: sqlite3.Connection, collection_id: int, field: str) -> list[tuple[str, int]]:
    """Automatic sub-boxes: the distinct values of one card field among a box's posts."""
    rows = conn.execute(
        """SELECT c.fields AS card_fields FROM cards c
           JOIN post_collections pc ON pc.post_id = c.post_id WHERE pc.collection_id = ?
             AND c.post_id NOT IN (SELECT post_id FROM merges)""",
        (collection_id,),
    ).fetchall()
    return groups_from_posts(rows, field)
