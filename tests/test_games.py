"""Videogames: their own box type, grouped under Media on the phone with films, series and books."""
import json

from sorter import config, dupes
from sorter import db as D
from sorter.cards import save_card
from sorter.extract import FIELD_KEYS, PRIMARY
from sorter.importer import import_export
from sorter.publish.phone import DONE, GROUPS, TODO_STATUS, media_kind, phone_data
from sorter.publish.snapshot import build_snapshot
from sorter.types import STATUSES, TYPES


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def build(conn, tmp_path):
    snap = build_snapshot(conn, hidden_boxes=[], now=5)
    return phone_data(conn, snap, tmp_path / "thumbs", ["media"])


def test_games_is_a_box_type_with_play_statuses():
    assert "games" in TYPES and "games" in config.COLLECTION_TYPES
    assert TYPES["games"].label == "Videogames"
    assert [f.key for f in TYPES["games"].fields] == ["title", "platform", "year", "genre", "studio", "status"]
    assert STATUSES["games"] == ("to play", "playing", "played", "loved", "not for me")
    assert PRIMARY["games"] == "title" and "platform" in FIELD_KEYS and "studio" in FIELD_KEYS


def test_games_go_under_media_with_their_own_kind(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    games, films = D.create_box(conn, "Videogames", "games"), D.create_box(conn, "Films", "films_tv")
    D.add_to_box(conn, ids["ABC123"], games)
    save_card(conn, ids["ABC123"], fields={"title": "Hades", "platform": "Switch", "status": "to play"})
    D.add_to_box(conn, ids["DEF456"], games)
    save_card(conn, ids["DEF456"], fields={"title": "Celeste", "status": "played"})
    D.add_to_box(conn, ids["GHI789"], films)
    save_card(conn, ids["GHI789"], fields={"title": "Alien", "kind": "film", "status": "to watch"})
    index, groups = build(conn, tmp_path)
    assert "games" in GROUPS["media"][1] and DONE["games"] == "played" and TODO_STATUS["games"] == "to play"
    media = {p["title"]: p for p in groups["media"]["posts"]}
    assert media["Hades"]["type"] == "games" and media["Hades"]["kind"] == "Videogames"
    assert media["Hades"]["done"] == "played" and media["Hades"]["statuses"][0] == "to play"
    assert media["Alien"]["kind"] == "Movies"
    media_index = next(g for g in index["groups"] if g["id"] == "media")
    assert media_index["count"] == 3 and media_index["todo"] == 2  # Hades and Alien; Celeste is played


def test_media_kind_for_games_ignores_the_kind_field():
    assert media_kind("games", "series") == "Videogames"


def test_leave_alone_and_hidden_games_boxes_stay_off_the_phone(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    alone, hidden = D.create_box(conn, "GameInspoAlone", "games"), D.create_box(conn, "GameHidden", "games")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], alone)
    D.add_to_box(conn, ids["DEF456"], hidden)
    save_card(conn, ids["ABC123"], fields={"title": "SecretGameA", "status": "to play"})
    save_card(conn, ids["DEF456"], fields={"title": "SecretGameB", "status": "to play"})
    index, groups = build(conn, tmp_path)
    text = json.dumps([index, groups])
    assert "SecretGame" not in text and "GameInspoAlone" not in text and "GameHidden" not in text


def test_same_game_title_is_a_duplicate_key():
    assert dupes.keys_for({"title": "Hades"}, {"games"}) == {"title:games:hades"}


# --- covers from IGDB (no network: every request is a fake) ---------------------------------------------------------

import urllib.error  # noqa: E402

from sorter import pictures as PX  # noqa: E402
from sorter import settings as ST  # noqa: E402


def igdb(hits, calls=None, games_error=None):
    def post(url, body, headers):
        if calls is not None:
            calls.append((url, body, headers))
        if url.startswith(PX.IGDB_TOKEN):
            return {"access_token": "TOK", "expires_in": 5000000}
        if games_error:
            raise urllib.error.HTTPError(url, games_error, "no", {}, None)
        assert headers == {"Client-ID": "CID", "Authorization": "Bearer TOK"}
        return hits
    return post


def test_game_cover_picks_same_title_and_year(monkeypatch):
    monkeypatch.setattr(PX, "_igdb_tokens", {})
    calls = []
    hits = [{"name": "Hades II", "cover": {"image_id": "two"}},
            {"name": "Hades", "first_release_date": 1500000000, "cover": {"image_id": "old"}},  # 2017
            {"name": "Hades", "first_release_date": 1600000000, "cover": {"image_id": "co39vc"}}]  # 2020
    url = PX.game_cover('Hades"', "2020", "CID", "SECRET", igdb(hits, calls))
    assert url == "https://images.igdb.com/igdb/image/upload/t_cover_big/co39vc.jpg"
    assert "client_secret=SECRET" in calls[0][0] and calls[1][0] == PX.IGDB_GAMES
    assert calls[1][1] == b'search "Hades"; fields name,first_release_date,cover.image_id; limit 10;'
    PX.game_cover("Hades", "", "CID", "SECRET", igdb(hits, calls))
    assert len(calls) == 3  # the token is kept, not asked for again


def test_game_cover_none_without_codes_or_hits(monkeypatch):
    monkeypatch.setattr(PX, "_igdb_tokens", {})
    assert PX.game_cover("Hades", "", "", "", igdb([])) is None
    assert PX.game_cover("Hades", "", "CID", "SECRET", igdb([{"name": "Hades"}])) is None  # no cover


def test_refused_codes_stop_the_run_and_keep_games_for_later(tmp_path, export_data, monkeypatch):
    monkeypatch.setattr(PX, "_igdb_tokens", {})
    conn, ids = lib(tmp_path, export_data)
    games = D.create_box(conn, "Videogames", "games")
    D.add_to_box(conn, ids["ABC123"], games)
    save_card(conn, ids["ABC123"], fields={"title": "Hades"})
    ST.save(tmp_path, igdb_client_id="CID", igdb_client_secret="WRONG")
    r = PX.fetch_all(conn, data_dir=tmp_path, post=igdb([], games_error=401), download=lambda u, o: True)
    assert r["saved"] == 0 and "IGDB refused" in r["error"]
    asked = []
    ok = igdb([{"name": "Hades", "cover": {"image_id": "c1"}}], asked)

    def download(url, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return True
    assert PX.fetch_all(conn, data_dir=tmp_path, post=ok, download=download)["saved"] == 1  # tried again


def test_fetch_all_games_wait_for_codes_and_skip_leave_alone_and_hidden(tmp_path, export_data, monkeypatch):
    monkeypatch.setattr(PX, "_igdb_tokens", {})
    monkeypatch.delenv("IGDB_CLIENT_ID", raising=False)
    monkeypatch.delenv("IGDB_CLIENT_SECRET", raising=False)
    conn, ids = lib(tmp_path, export_data)
    games = D.create_box(conn, "Videogames", "games")
    alone, hidden = D.create_box(conn, "GameInspo", "games"), D.create_box(conn, "GamePrivate", "games")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], games)
    D.add_to_box(conn, ids["DEF456"], alone)
    D.add_to_box(conn, ids["GHI789"], hidden)
    for sc, title in (("ABC123", "Hades"), ("DEF456", "SecretA"), ("GHI789", "SecretB")):
        save_card(conn, ids[sc], fields={"title": title})
    calls, saved = [], []
    post = igdb([{"name": "Hades", "cover": {"image_id": "c1"}}], calls)

    def download(url, out):
        saved.append((url, out.name))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return True
    assert PX.fetch_all(conn, data_dir=tmp_path, post=post, download=download)["saved"] == 0 and calls == []
    ST.save(tmp_path, igdb_client_id="CID", igdb_client_secret="SECRET")
    r = PX.fetch_all(conn, data_dir=tmp_path, post=post, download=download)
    assert r["saved"] == 1 and saved == [("https://images.igdb.com/igdb/image/upload/t_cover_big/c1.jpg", "ABC123.webp")]
    assert all(b"Secret" not in body for _, body, _ in calls)


def test_igdb_codes_from_settings_page_or_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("IGDB_CLIENT_ID", raising=False)
    monkeypatch.delenv("IGDB_CLIENT_SECRET", raising=False)
    assert ST.igdb_codes(tmp_path) == ("", "")
    monkeypatch.setenv("IGDB_CLIENT_ID", "env-id")
    monkeypatch.setenv("IGDB_CLIENT_SECRET", "env-secret")
    assert ST.igdb_codes(tmp_path) == ("env-id", "env-secret")


def test_settings_page_saves_igdb_codes(tmp_path, monkeypatch):
    from tests.test_piece3_safety import app
    monkeypatch.delenv("IGDB_CLIENT_ID", raising=False)
    monkeypatch.delenv("IGDB_CLIENT_SECRET", raising=False)
    c = app(tmp_path, monkeypatch)
    assert "IGDB Client ID" in c.get("/settings").text
    c.post("/settings/save", data={"price_input": "0.1", "price_output": "0.5", "price_search": "0.01",
                                   "tmdb_region": "IT", "igdb_client_id": " cid ", "igdb_client_secret": " sec "})
    assert ST.igdb_codes(tmp_path) == ("cid", "sec")
