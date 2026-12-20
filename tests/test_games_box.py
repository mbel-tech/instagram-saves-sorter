"""The Videogames box: made at app start, old game posts filed for free (no Claude call), and posts in Leave alone
or hidden boxes never looked at."""
import json

import pytest

from sorter import box_setup as BS, db as D, extract as X, games_box as GB
from sorter.cards import save_card
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    f = tmp_path / "setup.json"
    f.write_text(json.dumps({"boxes": {"Videogames": BS.load_setup()["boxes"]["Videogames"]}}), encoding="utf-8")
    monkeypatch.setenv("SORTER_BOX_SETUP", str(f))
    BS.create_missing(conn, BS.load_setup())
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["path"]: b["id"] for b in D.flat_boxes(conn, include_hidden=True)}
    return conn, ids, boxes


def _read(conn, pid, *, summary="", tags="", caption="", fields=None, stype="resources"):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                 "VALUES (?, 'done', ?, '')", (pid, stype))
    conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                 "read_at INTEGER)")
    conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption, answer, read_at) VALUES (?, ?, '{}', 0)",
                 (pid, caption))
    conn.commit()
    save_card(conn, pid, summary=summary, tags=tags, fields=fields or {})


def _in_box(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def test_setup_makes_a_top_videogames_box(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    assert D.get_collection(conn, boxes["Videogames"])["parent_id"] is None
    assert D.effective_type(conn, boxes["Videogames"]) == "games"
    assert '"Videogames"' in X.SYSTEM and '"games"' in X.SYSTEM


@pytest.mark.parametrize("read", [
    {"stype": "games"},
    {"summary": "Trailer for a cosy indie game coming to Switch."},
    {"tags": "videogames, cozy"},
    {"summary": "A new video game about gardening."},
    {"fields": {"title": "Hades", "kind": "video game"}},
    {"caption": "Wishlist now https://store.steampowered.com/app/1145360/Hades/"},
    {"caption": "play it free at https://someone.itch.io/tiny-farm"},
])
def test_backfill_files_old_game_posts(tmp_path, export_data, monkeypatch, read):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], **read)
    assert GB.backfill(conn) == 1 and _in_box(conn, ids["ABC123"], boxes["Videogames"])
    assert GB.backfill(conn) == 0


@pytest.mark.parametrize("read", [
    {"summary": "A board game night with friends.", "tags": "board games, gaming"},
    {"summary": "Highlights of the football game."},
    {"summary": "Squat tips.", "caption": "my new video game is out, link in bio"},
])
def test_not_videogames_stay_out(tmp_path, export_data, monkeypatch, read):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], **read)
    assert GB.backfill(conn) == 0


def test_leave_alone_and_hidden_posts_are_never_filed(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    alone, hidden = D.create_box(conn, "Inspo"), D.create_box(conn, "Private")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], alone)
    D.add_to_box(conn, ids["DEF456"], hidden)
    for sc in ("ABC123", "DEF456"):
        _read(conn, ids[sc], stype="games", tags="videogames")
    assert GB.backfill(conn) == 0
    assert not GB.file_one(conn, ids["ABC123"]) and not GB.file_one(conn, ids["DEF456"])


def test_a_post_taken_out_is_never_put_back(tmp_path, export_data, monkeypatch):
    from sorter import bulk as B
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], stype="games")
    _read(conn, ids["DEF456"], stype="games")
    assert GB.backfill(conn) == 2
    B.take_out_posts(conn, [ids["ABC123"]], boxes["Videogames"])
    assert GB.backfill(conn) == 0 and not _in_box(conn, ids["ABC123"], boxes["Videogames"])
    assert B.auto_filed(conn)[1]  # in the day's Auto-filed batch


def test_file_one_after_a_read(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], tags="gaming, rpg")
    assert GB.file_one(conn, ids["ABC123"]) and _in_box(conn, ids["ABC123"], boxes["Videogames"])
