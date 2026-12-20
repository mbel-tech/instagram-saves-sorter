import sqlite3

from sorter import config, db as D
from sorter.types import TYPES, WATCH_STATUSES, READ_STATUSES


def test_new_types():
    assert "films_tv" in TYPES and "books" in TYPES
    assert "films_tv" in config.COLLECTION_TYPES and "books" in config.COLLECTION_TYPES
    assert [f.key for f in TYPES["films_tv"].fields][:2] == ["title", "kind"]
    assert "status" in [f.key for f in TYPES["books"].fields]
    assert WATCH_STATUSES[0] == "to watch" and READ_STATUSES[0] == "to read"


def test_v3_tables_and_migration_from_v2(tmp_path):
    p = tmp_path / "lib.db"
    raw = sqlite3.connect(p)
    raw.executescript("BEGIN;" + D.SCHEMA_V1 + D.MIGRATE_V2 + "PRAGMA user_version = 2;COMMIT;")
    raw.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES ('A', 'u', 1)")
    raw.commit(); raw.close()
    conn = D.connect(p)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION
    assert conn.execute("SELECT shortcode FROM posts").fetchone()[0] == "A"
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    assert {"post_id", "title", "kind", "place", "city", "country", "start_date", "end_date", "lat", "lon"} <= cols
    assert {r[1] for r in conn.execute("PRAGMA table_info(merges)")} == {"post_id", "into_id"}
    assert "comment_vote" in {r[1] for r in conn.execute("PRAGMA table_info(analysis)")}
    conn.close()
    assert D.connect(p).execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION  # idempotent


def test_fresh_db_is_v3(tmp_path):
    conn = D.connect(tmp_path / "new.db")
    assert conn.execute("SELECT COUNT(*) FROM dismissed_pairs").fetchone()[0] == 0
