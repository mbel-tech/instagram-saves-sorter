from pathlib import Path

from sorter import config
from sorter.db import connect, inbox_count, list_collections, list_posts, set_collection_type
from sorter.export_parser import CollectionEntry, ExportData, SavedPost
from sorter.importer import import_export


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_first_import_counts(tmp_path, export_data):
    conn = connect(tmp_path / "lib.db")
    s = import_export(conn, export_data)
    assert s.new_posts == 3
    assert s.new_collections == 2
    assert s.new_memberships == 3


def test_reimport_is_idempotent(tmp_path, export_data):
    conn = connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    s = import_export(conn, export_data)
    assert (s.new_posts, s.existing_posts, s.new_memberships, s.new_collections) == (0, 3, 0, 0)
    assert count(conn, "posts") == 3 and count(conn, "post_collections") == 3


def test_reimport_keeps_collection_type(tmp_path, export_data):
    conn = connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    wid = next(c["id"] for c in list_collections(conn) if c["name"] == "Workouts")
    set_collection_type(conn, wid, "workouts")
    import_export(conn, export_data)
    assert next(c["type"] for c in list_collections(conn) if c["name"] == "Workouts") == "workouts"


def test_inbox_and_multi_membership(tmp_path, export_data):
    conn = connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {c["name"]: c["id"] for c in list_collections(conn)}
    assert "DEF456" in [r["shortcode"] for r in list_posts(conn, ids["Workouts"])]
    assert "DEF456" in [r["shortcode"] for r in list_posts(conn, ids["Cafés"])]
    inbox = [r["shortcode"] for r in list_posts(conn, None)]
    assert inbox == ["GHI789"]
    assert inbox_count(conn) == 1


def test_collection_post_missing_from_saved_list_still_imported(tmp_path):
    conn = connect(tmp_path / "lib.db")
    p = SavedPost("ONLY1", "https://www.instagram.com/p/ONLY1/", "x", 5)
    import_export(conn, ExportData([], [CollectionEntry("Shopping", None, [p])]))
    assert count(conn, "posts") == 1


def test_list_collections_counts(tmp_path, export_data):
    conn = connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    assert {c["name"]: c["count"] for c in list_collections(conn)} == {"Workouts": 2, "Cafés": 1}


def test_data_dir_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path / "d"))
    assert config.data_dir() == tmp_path / "d"
    assert config.db_path() == tmp_path / "d" / "library.db"
