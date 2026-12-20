"""Podcasts: their own box type under Media on the phone, and old podcast posts filed for free (no Claude call).
Posts in Leave alone or hidden boxes are never looked at."""
import json

import pytest

from sorter import box_setup as BS, config, db as D, extract as X, podcasts as PD
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.phone import DONE, TODO_STATUS, media_kind, phone_data
from sorter.publish.snapshot import build_snapshot
from sorter.types import STATUSES, TYPES


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    f = tmp_path / "setup.json"
    f.write_text(json.dumps({"boxes": {"Podcasts": BS.load_setup()["boxes"]["Podcasts"]}}), encoding="utf-8")
    monkeypatch.setenv("SORTER_BOX_SETUP", str(f))
    BS.create_missing(conn, BS.load_setup())
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["path"]: b["id"] for b in D.flat_boxes(conn, include_hidden=True)}
    return conn, ids, boxes


def _read(conn, pid, *, summary="", tags="", caption="", fields=None):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                 "VALUES (?, 'done', 'resources', '')", (pid,))
    conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                 "read_at INTEGER)")
    conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption, answer, read_at) VALUES (?, ?, '{}', 0)",
                 (pid, caption))
    conn.commit()
    save_card(conn, pid, summary=summary, tags=tags, fields=fields or {})


def _in_box(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def test_podcasts_type_and_statuses():
    assert "podcasts" in TYPES and "podcasts" in config.COLLECTION_TYPES and TYPES["podcasts"].label == "Podcasts"
    assert [f.key for f in TYPES["podcasts"].fields] == ["title", "episode", "host", "guest", "topic", "link", "status"]
    assert STATUSES["podcasts"] == ("to listen", "listening", "listened", "loved", "not for me")
    assert DONE["podcasts"] == "listened" and TODO_STATUS["podcasts"] == "to listen"
    assert media_kind("podcasts", "") == "Podcasts"
    assert '"podcasts"' in X.SYSTEM and '"Podcasts"' in X.SYSTEM


def test_setup_makes_a_top_podcasts_box(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    assert D.get_collection(conn, boxes["Podcasts"])["parent_id"] is None
    assert D.effective_type(conn, boxes["Podcasts"]) == "podcasts"


@pytest.mark.parametrize("read", [
    {"summary": "A clip from the Huberman Lab podcast about sleep."},
    {"tags": "podcast, sleep"},
    {"fields": {"title": "Lex Fridman", "kind": "podcast"}},
    {"caption": "Full episode: https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk"},
    {"caption": "Ascolta qui https://podcasts.apple.com/it/podcast/x/id123"},
])
def test_backfill_files_old_podcast_posts(tmp_path, export_data, monkeypatch, read):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], **read)
    assert PD.backfill(conn) == 1 and _in_box(conn, ids["ABC123"], boxes["Podcasts"])
    assert PD.backfill(conn) == 0  # cheap to run again


def test_a_strangers_podcast_word_alone_is_not_enough(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], summary="Squat form tips.", caption="new podcast out now, link in bio")
    assert PD.backfill(conn) == 0


def test_leave_alone_and_hidden_posts_are_never_filed(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    alone, hidden = D.create_box(conn, "Inspo"), D.create_box(conn, "Private")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], alone)
    D.add_to_box(conn, ids["DEF456"], hidden)
    for sc in ("ABC123", "DEF456"):
        _read(conn, ids[sc], tags="podcast")
    assert PD.backfill(conn) == 0
    assert not PD.file_one(conn, ids["ABC123"]) and not PD.file_one(conn, ids["DEF456"])


def test_a_post_taken_out_is_never_put_back_and_backfill_is_undoable(tmp_path, export_data, monkeypatch):
    from sorter import bulk as B
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], tags="podcast")
    _read(conn, ids["DEF456"], tags="podcast")
    assert PD.backfill(conn) == 2
    B.take_out_posts(conn, [ids["ABC123"]], boxes["Podcasts"])
    assert PD.backfill(conn) == 0 and not _in_box(conn, ids["ABC123"], boxes["Podcasts"])
    _, batches, _ = B.auto_filed(conn)
    assert batches  # in the day's Auto-filed batch


def test_file_one_after_a_read(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], summary="Episode 12 of a design podcast.")
    assert PD.file_one(conn, ids["ABC123"]) and _in_box(conn, ids["ABC123"], boxes["Podcasts"])


def test_podcasts_show_under_media_on_the_phone(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    D.add_to_box(conn, ids["ABC123"], boxes["Podcasts"])
    save_card(conn, ids["ABC123"], fields={"title": "Huberman Lab", "status": "to listen"})
    index, groups = phone_data(conn, build_snapshot(conn, hidden_boxes=[], now=5), tmp_path / "thumbs", ["media"])
    p = next(p for p in groups["media"]["posts"] if p["title"] == "Huberman Lab")
    assert p["type"] == "podcasts" and p["kind"] == "Podcasts" and p["done"] == "listened"
    assert next(g for g in index["groups"] if g["id"] == "media")["todo"] == 1


# --- covers from the Apple Podcasts search (no network: every request is a fake) ------------------------------------

from sorter import pictures as PX  # noqa: E402


def itunes(hits, calls=None):
    def get(url, params):
        if calls is not None:
            calls.append((url, params))
        assert url == PX.ITUNES and params["media"] == "podcast"
        return {"results": hits}
    return get


def test_podcast_cover_picks_the_same_show():
    hits = [{"collectionName": "Huberman Lab Clips", "artworkUrl600": "https://a/clips.jpg"},
            {"collectionName": "Huberman Lab", "artistName": "Scicomm Media", "artworkUrl600": "https://a/main.jpg"}]
    assert PX.podcast_cover("Huberman Lab", "", itunes(hits)) == "https://a/main.jpg"
    assert PX.podcast_cover("", "", itunes(hits)) is None
    assert PX.podcast_cover("Nothing", "", itunes([{"collectionName": "X"}])) is None  # no artwork


def test_fetch_all_gets_podcast_covers_and_skips_leave_alone_and_hidden(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    alone, hidden = D.create_box(conn, "PodInspo", "podcasts"), D.create_box(conn, "PodPrivate", "podcasts")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], boxes["Podcasts"])
    D.add_to_box(conn, ids["DEF456"], alone)
    D.add_to_box(conn, ids["GHI789"], hidden)
    for sc, title in (("ABC123", "Huberman Lab"), ("DEF456", "SecretA"), ("GHI789", "SecretB")):
        save_card(conn, ids[sc], fields={"title": title})
    calls, saved = [], []

    def download(url, out):
        saved.append((url, out.name))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return True
    get = itunes([{"collectionName": "Huberman Lab", "artworkUrl600": "https://a/main.jpg"}], calls)
    r = PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download)
    assert r["saved"] == 1 and saved == [("https://a/main.jpg", "ABC123.webp")]
    assert all("Secret" not in p["term"] for _, p in calls)
    calls.clear()
    PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download)
    assert calls == []  # tried once
