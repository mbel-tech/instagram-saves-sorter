"""SQLite schema and queries for the local library."""
import sqlite3
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    shortcode TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    saved_at INTEGER NOT NULL DEFAULT 0,
    imported_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL DEFAULT 'none',
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS post_collections (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    collection_id INTEGER NOT NULL REFERENCES collections(id),
    added_at INTEGER,
    PRIMARY KEY (post_id, collection_id)
);
"""

MIGRATE_V2 = """
CREATE TABLE collections_v2 (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'none',
    created_at INTEGER,
    parent_id INTEGER REFERENCES collections_v2(id),
    source TEXT NOT NULL DEFAULT 'instagram'
);
INSERT INTO collections_v2 (id, name, type, created_at) SELECT id, name, type, created_at FROM collections;
DROP TABLE collections;
ALTER TABLE collections_v2 RENAME TO collections;
CREATE UNIQUE INDEX ix_instagram_box_name ON collections(name) WHERE parent_id IS NULL AND source = 'instagram';
CREATE UNIQUE INDEX ix_user_box_name ON collections(COALESCE(parent_id, 0), name) WHERE source = 'user';
CREATE TABLE cards (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    summary TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '{}',
    transcript TEXT NOT NULL DEFAULT '',
    screen_text TEXT NOT NULL DEFAULT '',
    updated_at INTEGER
);
CREATE VIRTUAL TABLE cards_fts USING fts5(
    post_id UNINDEXED, author, summary, notes, tags, fields, transcript, screen_text,
    tokenize = 'unicode61 remove_diacritics 2'
);
INSERT INTO cards_fts (post_id, author) SELECT id, author FROM posts;
"""

MIGRATE_V3 = """
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'event',
    place TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL,
    end_date TEXT,
    lat REAL,
    lon REAL
);
CREATE INDEX ix_events_post ON events(post_id);
CREATE INDEX ix_events_start ON events(start_date);
CREATE TABLE analysis (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    status TEXT NOT NULL,
    suggested_type TEXT NOT NULL DEFAULT '',
    new_box_name TEXT NOT NULL DEFAULT '',
    new_box_why TEXT NOT NULL DEFAULT '',
    suggested_box TEXT NOT NULL DEFAULT '',
    comment_vote TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    analysed_at INTEGER
);
CREATE TABLE merges (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    into_id INTEGER NOT NULL REFERENCES posts(id)
);
CREATE TABLE dismissed_pairs (
    a INTEGER NOT NULL,
    b INTEGER NOT NULL,
    PRIMARY KEY (a, b)
);
"""

MIGRATE_V4 = """
ALTER TABLE collections ADD COLUMN leave_alone INTEGER NOT NULL DEFAULT 0;
"""

MIGRATE_V5 = """
CREATE TABLE sync_runs (
    id INTEGER PRIMARY KEY,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    status TEXT NOT NULL,
    new_posts INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT ''
);
"""

MIGRATE_V6 = """
ALTER TABLE posts ADD COLUMN empty_at INTEGER;
ALTER TABLE posts ADD COLUMN gone INTEGER NOT NULL DEFAULT 0;
CREATE TABLE claude_usage (
    day TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    searches INTEGER NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, model)
);
CREATE TABLE app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    at INTEGER
);
"""

MIGRATE_V7 = """
CREATE TABLE flags (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    "check" TEXT NOT NULL,
    field TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    value_seen TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    closed_at INTEGER,
    UNIQUE (post_id, "check", field)
);
CREATE INDEX ix_flags_status ON flags(status, "check");
ALTER TABLE cards ADD COLUMN sources TEXT NOT NULL DEFAULT '{}';
CREATE TABLE hidden_memberships (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    collection_id INTEGER NOT NULL REFERENCES collections(id),
    hidden_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, collection_id)
);
"""

MIGRATE_V8 = """
ALTER TABLE post_collections ADD COLUMN how TEXT NOT NULL DEFAULT 'hand';
UPDATE post_collections SET how = 'instagram'
    WHERE collection_id IN (SELECT id FROM collections WHERE source = 'instagram');
CREATE TABLE batches (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    at INTEGER NOT NULL,
    detail TEXT NOT NULL DEFAULT '[]',
    undone_at INTEGER
);
"""

MIGRATE_V9 = """
CREATE TABLE identities (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    source TEXT NOT NULL,
    ref TEXT NOT NULL,
    PRIMARY KEY (post_id, source)
);
CREATE INDEX ix_identities_ref ON identities(source, ref);
ALTER TABLE collections ADD COLUMN about TEXT NOT NULL DEFAULT '';
DELETE FROM app_state WHERE key = 'checks_catchup';
CREATE TABLE known_places (
    key TEXT PRIMARY KEY,
    lat REAL,
    lon REAL,
    country TEXT NOT NULL DEFAULT '',
    looked_at INTEGER NOT NULL
);
"""

MIGRATE_V10 = """
CREATE TABLE catalogue_tries (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    at INTEGER NOT NULL,
    PRIMARY KEY (post_id, source, query)
);
CREATE TABLE aliases (
    field TEXT NOT NULL,
    variant TEXT NOT NULL,
    canonical TEXT NOT NULL,
    PRIMARY KEY (field, variant)
);
CREATE TABLE name_merges (
    id INTEGER PRIMARY KEY,
    field TEXT NOT NULL,
    variants TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at INTEGER NOT NULL,
    UNIQUE (field, variants)
);
"""

MIGRATE_V11 = """
CREATE TABLE post_marks (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    mark TEXT NOT NULL,
    at INTEGER NOT NULL
);
CREATE TABLE spot_checks (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    type TEXT NOT NULL,
    verdict TEXT NOT NULL,
    at INTEGER NOT NULL
);
"""

SCHEMA_VERSION = 11


def _migrate(conn: sqlite3.Connection, backup_to: Path | None = None) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return
    steps = ""
    if version < 2:
        steps += SCHEMA_V1 + MIGRATE_V2
    if version < 3:
        steps += MIGRATE_V3
    if version < 4:
        steps += MIGRATE_V4
    if version < 5:
        steps += MIGRATE_V5
    if version < 6:
        steps += MIGRATE_V6
    if version < 7:
        steps += MIGRATE_V7
    if version < 8:
        steps += MIGRATE_V8
    if version < 9:
        steps += MIGRATE_V9
    if version < 10:
        steps += MIGRATE_V10
    if version < 11:
        steps += MIGRATE_V11
    if version >= 1 and backup_to is not None:  # an existing library is about to change shape: copy it first
        from .backup import make_backup
        make_backup(backup_to, f"before-upgrade-v{SCHEMA_VERSION}", conn=conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with conn:
            conn.executescript("BEGIN;" + steps + f"PRAGMA user_version = {SCHEMA_VERSION};COMMIT;")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    if version < 7:
        _seed_sources(conn)
    if version < 9:
        _seed_identities(conn)


def _seed_identities(conn: sqlite3.Connection) -> None:
    """Upgrading: the OpenStreetMap match the address check already found becomes the post's map identity."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'place_checks'").fetchone():
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(place_checks)")}
    if "osm" not in cols:
        return
    with conn:
        conn.execute("""INSERT OR IGNORE INTO identities (post_id, source, ref)
                        SELECT post_id, 'osm', osm FROM place_checks
                        WHERE osm IS NOT NULL AND osm != '' AND status IN ('confirmed', 'differs', 'closed')""")


# Fields AI never fills (extract.NOT_GUESSED): coordinates and colours come from a lookup, statuses are yours.
_LOOKUP_FIELDS = {"lat", "lon", "colors"}
_YOUR_FIELDS = {"status"}


def _seed_sources(conn: sqlite3.Connection) -> None:
    """Upgrading: say where each filled field came from. On posts already read, filled fields are taken as AI
    guesses (hand edits made before this upgrade will show as guessed); on unread posts, everything is yours."""
    import json as _json
    read = {r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'done'")}
    rows = conn.execute("SELECT post_id, fields FROM cards").fetchall()
    with conn:
        for pid, raw in rows:
            try:
                fields = _json.loads(raw or "{}")
            except ValueError:
                continue
            src = {}
            for k, v in fields.items():
                if v in (None, ""):
                    continue
                if k in _LOOKUP_FIELDS:
                    src[k] = "lookup"
                elif k in _YOUR_FIELDS or pid not in read:
                    src[k] = "you"
                else:
                    src[k] = "ai"
            conn.execute("UPDATE cards SET sources = ? WHERE post_id = ?", (_json.dumps(src), pid))


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")  # the web app and the background reader write side by side
    _migrate(conn, backup_to=path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.isolation_level = ""  # back to normal transactions for `with conn:` blocks
    return conn


def list_collections(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT c.id, c.name, c.type, COUNT(pc.post_id) AS count
           FROM collections c LEFT JOIN post_collections pc ON pc.collection_id = c.id
                AND pc.post_id NOT IN (SELECT post_id FROM merges)
           WHERE c.parent_id IS NULL
           GROUP BY c.id ORDER BY c.name COLLATE NOCASE"""
    ).fetchall()
    return [dict(r) for r in rows]


def get_collection(conn: sqlite3.Connection, collection_id: int) -> dict | None:
    r = conn.execute("SELECT id, name, type, parent_id, source FROM collections WHERE id = ?",
                     (collection_id,)).fetchone()
    return dict(r) if r else None


def list_posts(conn: sqlite3.Connection, collection_id: int | None) -> list[sqlite3.Row]:
    if collection_id is None:
        sql = """SELECT p.* FROM posts p
                 WHERE NOT EXISTS (SELECT 1 FROM post_collections pc WHERE pc.post_id = p.id)
                   AND p.id NOT IN (SELECT post_id FROM merges) AND p.id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')
                 ORDER BY p.saved_at DESC"""
        return conn.execute(sql).fetchall()
    sql = """SELECT p.* FROM posts p JOIN post_collections pc ON pc.post_id = p.id
             WHERE pc.collection_id = ? AND p.id NOT IN (SELECT post_id FROM merges) AND p.id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')
             ORDER BY p.saved_at DESC"""
    return conn.execute(sql, (collection_id,)).fetchall()


def inbox_count(conn: sqlite3.Connection) -> int:
    return conn.execute(
        """SELECT COUNT(*) FROM posts p
           WHERE NOT EXISTS (SELECT 1 FROM post_collections pc WHERE pc.post_id = p.id)
             AND p.id NOT IN (SELECT post_id FROM merges)
             AND p.id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')"""
    ).fetchone()[0]


def set_collection_type(conn: sqlite3.Connection, collection_id: int, type_: str) -> None:
    with conn:
        conn.execute("UPDATE collections SET type = ? WHERE id = ?", (type_, collection_id))


def create_box(conn: sqlite3.Connection, name: str, type_: str = "none") -> int:
    """Create one of your own top-level boxes."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A box needs a name.")
    from .names import sibling_with_same_name
    if (same := sibling_with_same_name(conn, name, None)):
        raise ValueError(f"There is already a box called {same!r} here.")
    try:
        with conn:
            cur = conn.execute("INSERT INTO collections (name, type, source) VALUES (?, ?, 'user')", (name, type_))
    except sqlite3.IntegrityError as e:
        raise ValueError(f"There is already a box called {name!r} here.") from e
    return cur.lastrowid


def create_subbox(conn: sqlite3.Connection, parent_id: int, name: str) -> int:
    parent = get_collection(conn, parent_id)
    if parent is None:
        raise ValueError("That parent box does not exist.")
    name = (name or "").strip()
    if not name:
        raise ValueError("A sub-box needs a name.")
    from .names import sibling_with_same_name
    if (same := sibling_with_same_name(conn, name, parent_id)):
        raise ValueError(f"There is already a sub-box called {same!r} here.")
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO collections (name, type, parent_id, source) VALUES (?, 'none', ?, 'user')",
                (name, parent_id),
            )
    except sqlite3.IntegrityError as e:
        raise ValueError(f"There is already a sub-box called {name!r} here.") from e
    return cur.lastrowid


def children(conn: sqlite3.Connection, collection_id: int | None) -> list[dict]:
    where = "c.parent_id IS NULL" if collection_id is None else "c.parent_id = ?"
    args = () if collection_id is None else (collection_id,)
    rows = conn.execute(
        f"""SELECT c.id, c.name, c.type, c.source,
               (SELECT COUNT(*) FROM post_collections pc WHERE pc.collection_id = c.id
                AND pc.post_id NOT IN (SELECT post_id FROM merges)) AS count,
               (SELECT COUNT(*) FROM collections k WHERE k.parent_id = c.id) AS child_count
            FROM collections c WHERE {where} ORDER BY c.name COLLATE NOCASE""",
        args,
    ).fetchall()
    return [dict(r) for r in rows]


def ancestors(conn: sqlite3.Connection, collection_id: int) -> list[dict]:
    chain: list[dict] = []
    seen: set[int] = set()
    cur = get_collection(conn, collection_id)
    while cur is not None and cur["id"] not in seen:
        seen.add(cur["id"])
        chain.append(cur)
        cur = get_collection(conn, cur["parent_id"]) if cur["parent_id"] else None
    return list(reversed(chain))


def move_box(conn: sqlite3.Connection, box_id: int, new_parent_id: int | None) -> None:
    if new_parent_id is not None:
        if any(a["id"] == box_id for a in ancestors(conn, new_parent_id)):
            raise ValueError("A box cannot go inside itself.")
    with conn:
        conn.execute("UPDATE collections SET parent_id = ? WHERE id = ?", (new_parent_id, box_id))


HOWS = ("instagram", "hand", "bulk", "auto")


def add_to_box(conn: sqlite3.Connection, post_id: int, collection_id: int, how: str = "hand") -> bool:
    """File a post into any box (your own or an Instagram collection: this changes the sorter, not Instagram).
    how says who filed it: instagram (import), hand, bulk or auto. True if it was not in the box yet."""
    with conn:
        cur = conn.execute(
            "INSERT INTO post_collections (post_id, collection_id, added_at, how) VALUES (?, ?, strftime('%s','now'), ?) "
            "ON CONFLICT DO NOTHING",
            (post_id, collection_id, how if how in HOWS else "hand"),
        )
    if cur.rowcount:
        from .recipes import refresh_quietly
        refresh_quietly(conn, post_id)  # filed into (or next to) a recipes box
    return bool(cur.rowcount)


def remove_from_box(conn: sqlite3.Connection, post_id: int, collection_id: int) -> str:
    """Take a post out of a box. A post that came from Instagram is only hidden there inside the sorter, so the next
    import or weekly check doesn't bring it back (Instagram is never changed). Returns "removed", "hidden" or ""."""
    import time as _time
    row = conn.execute("SELECT how FROM post_collections WHERE post_id = ? AND collection_id = ?",
                       (post_id, collection_id)).fetchone()
    if row is None:
        return ""
    with conn:
        if row[0] in ("instagram", "auto"):  # remembered, so no import or auto-filing puts it back
            conn.execute("INSERT OR IGNORE INTO hidden_memberships (post_id, collection_id, hidden_at) VALUES (?, ?, ?)",
                         (post_id, collection_id, int(_time.time())))
        conn.execute("DELETE FROM post_collections WHERE post_id = ? AND collection_id = ?", (post_id, collection_id))
    from .recipes import refresh_quietly
    refresh_quietly(conn, post_id)
    return "hidden" if row[0] == "instagram" else "removed"


def boxes_for_post(conn: sqlite3.Connection, post_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT c.id, c.name, c.type, c.parent_id, c.source FROM collections c
           JOIN post_collections pc ON pc.collection_id = c.id WHERE pc.post_id = ?
           ORDER BY c.name COLLATE NOCASE""",
        (post_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_post(conn: sqlite3.Connection, post_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()


def descendant_ids(conn: sqlite3.Connection, collection_id: int) -> list[int]:
    rows = conn.execute(
        """WITH RECURSIVE d(id) AS (SELECT ? UNION SELECT c.id FROM collections c JOIN d ON c.parent_id = d.id)
           SELECT id FROM d""",
        (collection_id,),
    ).fetchall()
    return [r[0] for r in rows]


def ensure_hidden(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS box_hidden (collection_id INTEGER PRIMARY KEY)")


def hidden_boxes(conn: sqlite3.Connection) -> set[int]:
    """Boxes switched to Hide, and every box inside them."""
    ensure_hidden(conn)
    rows = conn.execute(
        """WITH RECURSIVE d(id) AS (SELECT collection_id FROM box_hidden
                                    UNION SELECT c.id FROM collections c JOIN d ON c.parent_id = d.id)
           SELECT id FROM d""").fetchall()
    return {r[0] for r in rows}


def is_hidden_self(conn: sqlite3.Connection, collection_id: int) -> bool:
    ensure_hidden(conn)
    return conn.execute("SELECT 1 FROM box_hidden WHERE collection_id = ?", (collection_id,)).fetchone() is not None


def set_hidden(conn: sqlite3.Connection, collection_id: int, on: bool) -> None:
    """Hide = the AI leaves it alone and it drops out of the box lists. (The phone side is publish.json.)"""
    ensure_hidden(conn)
    with conn:
        if on:
            conn.execute("INSERT OR IGNORE INTO box_hidden (collection_id) VALUES (?)", (collection_id,))
        else:
            conn.execute("DELETE FROM box_hidden WHERE collection_id = ?", (collection_id,))
    set_leave_alone(conn, collection_id, on)


def box_tree(conn: sqlite3.Connection, include_hidden: bool = False) -> list[dict]:
    """Every box, nested: [{id, name, type, count, children: [...]}, ...]. Hidden boxes are left out."""
    rows = [dict(r) for r in conn.execute(
        """SELECT c.id, c.name, c.type, c.parent_id, c.source,
                  (SELECT COUNT(*) FROM post_collections pc WHERE pc.collection_id = c.id
                   AND pc.post_id NOT IN (SELECT post_id FROM merges)
                   AND pc.post_id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')) AS count
           FROM collections c ORDER BY c.name COLLATE NOCASE""").fetchall()]
    if not include_hidden:
        gone = hidden_boxes(conn)
        rows = [r for r in rows if r["id"] not in gone]
    by_id = {r["id"]: {**r, "children": []} for r in rows}
    roots = []
    for r in by_id.values():
        (by_id[r["parent_id"]]["children"] if r["parent_id"] in by_id else roots).append(r)
    return roots


def set_leave_alone(conn: sqlite3.Connection, collection_id: int, on: bool) -> None:
    with conn:
        conn.execute("UPDATE collections SET leave_alone = ? WHERE id = ?", (1 if on else 0, collection_id))


def left_alone_boxes(conn: sqlite3.Connection) -> set[int]:
    """Boxes marked "Leave alone", and every box inside them."""
    rows = conn.execute(
        """WITH RECURSIVE d(id) AS (SELECT id FROM collections WHERE leave_alone = 1
                                    UNION SELECT c.id FROM collections c JOIN d ON c.parent_id = d.id)
           SELECT id FROM d""").fetchall()
    return {r[0] for r in rows}


def is_left_alone(conn: sqlite3.Connection, collection_id: int) -> bool:
    return collection_id in left_alone_boxes(conn)


def left_alone_posts(conn: sqlite3.Connection) -> set[int]:
    """Posts that are only in left-alone boxes: the AI never reads them and duplicates skip them."""
    alone = left_alone_boxes(conn)
    if not alone:
        return set()
    boxes: dict[int, set[int]] = {}
    for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections"):
        boxes.setdefault(pid, set()).add(cid)
    return {pid for pid, cs in boxes.items() if cs <= alone}


def boxes_of_post(conn: sqlite3.Connection, post_id: int) -> list[str]:
    """Paths ("Altri posti > Bergen") of the boxes a post is in."""
    mine = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (post_id,))}
    return [b["path"] for b in flat_boxes(conn) if b["id"] in mine]


def flat_boxes(conn: sqlite3.Connection, include_hidden: bool = False) -> list[dict]:
    """Every box with a "Parent > Child" path, for pickers (hidden boxes left out unless asked)."""
    out: list[dict] = []

    def walk(nodes, prefix):
        for n in nodes:
            path = f"{prefix} > {n['name']}" if prefix else n["name"]
            out.append({"id": n["id"], "path": path, "source": n["source"], "type": n["type"],
                        "count": n["count"], "depth": path.count(" > ")})
            walk(n["children"], path)

    walk(box_tree(conn, include_hidden), "")
    return out


def posts_in_boxes(conn: sqlite3.Connection, ids: list[int]) -> list[sqlite3.Row]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return conn.execute(
        f"""SELECT DISTINCT p.*, COALESCE(c.summary, '') AS summary, COALESCE(c.fields, '{{}}') AS card_fields
            FROM posts p JOIN post_collections pc ON pc.post_id = p.id LEFT JOIN cards c ON c.post_id = p.id
            WHERE pc.collection_id IN ({marks}) AND p.id NOT IN (SELECT post_id FROM merges)
              AND p.id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go') ORDER BY p.saved_at DESC""",
        ids,
    ).fetchall()


def effective_type(conn: sqlite3.Connection, collection_id: int) -> str:
    """A box's own type, or else the nearest typed box above it."""
    for a in reversed(ancestors(conn, collection_id)):
        if a["type"] != "none":
            return a["type"]
    return "none"


def set_state(conn: sqlite3.Connection, key: str, value: str = "") -> None:
    """Small facts for the home page's status line (last publish, last Claude problem, ...)."""
    import time
    with conn:
        conn.execute("INSERT INTO app_state (key, value, at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                     "value = excluded.value, at = excluded.at", (key, value, int(time.time())))


def get_state(conn: sqlite3.Connection, key: str) -> dict | None:
    r = conn.execute("SELECT value, at FROM app_state WHERE key = ?", (key,)).fetchone()
    return {"value": r[0], "at": r[1]} if r else None


def clear_state(conn: sqlite3.Connection, key: str) -> None:
    with conn:
        conn.execute("DELETE FROM app_state WHERE key = ?", (key,))
