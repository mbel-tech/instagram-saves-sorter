import sqlite3

import pytest

from sorter import db as D
from sorter.importer import import_export

V1_SCHEMA = """
CREATE TABLE posts (id INTEGER PRIMARY KEY, shortcode TEXT NOT NULL UNIQUE, url TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '', saved_at INTEGER NOT NULL DEFAULT 0, imported_at INTEGER NOT NULL);
CREATE TABLE collections (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  type TEXT NOT NULL DEFAULT 'none', created_at INTEGER);
CREATE TABLE post_collections (post_id INTEGER NOT NULL REFERENCES posts(id),
  collection_id INTEGER NOT NULL REFERENCES collections(id), added_at INTEGER,
  PRIMARY KEY (post_id, collection_id));
"""


def count(conn, t):
    return conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]


def ids(conn):
    return {c["name"]: c["id"] for c in D.list_collections(conn)}


def test_migrates_piece1_db(tmp_path, export_data):
    p = tmp_path / "old.db"
    old = sqlite3.connect(p)
    old.executescript(V1_SCHEMA)
    old.execute("INSERT INTO posts VALUES (1,'ABC123','https://www.instagram.com/p/ABC123/','a',1,1)")
    old.execute("INSERT INTO collections VALUES (1,'Workouts','workouts',1)")
    old.execute("INSERT INTO post_collections VALUES (1,1,1)")
    old.commit(); old.close()
    conn = D.connect(p)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION
    assert (count(conn, "posts"), count(conn, "collections"), count(conn, "post_collections")) == (1, 1, 1)
    assert D.list_collections(conn)[0]["type"] == "workouts"
    import_export(conn, export_data)
    assert count(conn, "collections") == 2


def test_same_subbox_name_under_two_parents(tmp_path):
    conn = D.connect(tmp_path / "l.db")
    places = D.create_box(conn, "Places")
    bergen = D.create_subbox(conn, places, "Bergen")
    oslo = D.create_subbox(conn, places, "Oslo")
    D.create_subbox(conn, bergen, "Cafés")
    D.create_subbox(conn, oslo, "Cafés")
    with pytest.raises(ValueError):
        D.create_subbox(conn, oslo, "Cafés")


def test_reimport_still_dedupes_top_level(tmp_path, export_data):
    conn = D.connect(tmp_path / "l.db")
    import_export(conn, export_data)
    import_export(conn, export_data)
    assert count(conn, "collections") == 2


def test_children_ancestors_and_inherited_type(tmp_path, export_data):
    conn = D.connect(tmp_path / "l.db")
    import_export(conn, export_data)
    w = ids(conn)["Workouts"]
    D.set_collection_type(conn, w, "workouts")
    legs = D.create_subbox(conn, w, "Legs")
    assert D.effective_type(conn, legs) == "workouts"
    assert [c["name"] for c in D.children(conn, w)] == ["Legs"]
    assert [c["name"] for c in D.ancestors(conn, legs)] == ["Workouts", "Legs"]
    top = {c["name"]: c for c in D.children(conn, None)}
    assert top["Workouts"]["child_count"] == 1 and "Legs" not in top


def test_blank_name_and_missing_parent(tmp_path):
    conn = D.connect(tmp_path / "l.db")
    with pytest.raises(ValueError):
        D.create_subbox(conn, 999, "x")
    p = D.create_box(conn, "P")
    with pytest.raises(ValueError):
        D.create_subbox(conn, p, "   ")


def test_cycle_refused(tmp_path):
    conn = D.connect(tmp_path / "l.db")
    a = D.create_box(conn, "A")
    b = D.create_subbox(conn, a, "B")
    c = D.create_subbox(conn, b, "C")
    with pytest.raises(ValueError):
        D.move_box(conn, a, c)
    with pytest.raises(ValueError):
        D.move_box(conn, a, a)


def test_add_remove_and_inbox(tmp_path, export_data):
    conn = D.connect(tmp_path / "l.db")
    import_export(conn, export_data)
    w = ids(conn)["Workouts"]
    legs = D.create_subbox(conn, w, "Legs")
    inbox_post = D.list_posts(conn, None)[0]["id"]
    D.add_to_box(conn, inbox_post, legs)
    assert D.inbox_count(conn) == 0
    assert [b["name"] for b in D.boxes_for_post(conn, inbox_post)] == ["Legs"]
    D.remove_from_box(conn, inbox_post, legs)
    assert D.inbox_count(conn) == 1
    some = D.list_posts(conn, w)[0]["id"]
    assert D.remove_from_box(conn, some, w) == "hidden"  # from Instagram: only hidden in the sorter
    import_export(conn, export_data)
    assert some not in [p["id"] for p in D.list_posts(conn, w)]  # and an import doesn't bring it back
