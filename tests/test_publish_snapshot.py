import json
import sqlite3

from sorter import db as D
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.snapshot import build_snapshot, load_settings


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def places_tree(conn, ids):
    places = D.create_box(conn, "Places", "places")
    norway = D.create_subbox(conn, places, "Norway")
    bergen = D.create_subbox(conn, norway, "Bergen")
    D.add_to_box(conn, ids["DEF456"], bergen)
    return places, norway, bergen


def snap(conn, hidden=()):
    return build_snapshot(conn, hidden_boxes=list(hidden), now=1_700_000_000)


def test_index_lists_visible_boxes_with_nested_counts(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    places, norway, bergen = places_tree(conn, ids)
    s = snap(conn)
    boxes = {b["id"]: b for b in s.index["boxes"]}
    assert s.index["v"] == 1 and s.index["updated_at"] == 1_700_000_000
    assert boxes[places]["count"] == 1 and boxes[bergen]["parent"] == norway and boxes[places]["type"] == "places"
    workouts = [b for b in s.index["boxes"] if b["name"] == "Workouts"][0]
    assert workouts["count"] == 2


def test_hidden_box_and_descendants_excluded(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    places, norway, bergen = places_tree(conn, ids)
    inbox = ids["GHI789"]
    D.add_to_box(conn, inbox, bergen)  # only in a hidden box now
    conn.execute("INSERT INTO events (post_id, title, kind, start_date) VALUES (?, 'x', 'market', '2027-01-01')", (inbox,))
    conn.commit()
    s = snap(conn, hidden=[places])
    assert not {places, norway, bergen} & {b["id"] for b in s.index["boxes"]}
    assert inbox not in [p["id"] for p in s.index["posts"]] and inbox not in s.cards
    assert s.index["events"] == [] and "GHI789" not in s.thumbs


def test_post_in_hidden_and_visible_box(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    places, norway, bergen = places_tree(conn, ids)  # DEF456 is also in Workouts and Cafés
    s = snap(conn, hidden=[places])
    post = [p for p in s.index["posts"] if p["sc"] == "DEF456"][0]
    assert bergen not in post["boxes"] and len(post["boxes"]) == 2
    assert {b["id"] for b in s.cards[post["id"]]["boxes"]} == set(post["boxes"])


def test_title_fallbacks_and_inbox(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    save_card(conn, ids["DEF456"], fields={"name": "Café Løv"})
    posts = {p["sc"]: p for p in snap(conn).index["posts"]}
    assert posts["DEF456"]["title"] == "Café Løv" and posts["ABC123"]["title"] == "@coach_anna"
    assert posts["GHI789"]["boxes"] == []


def test_search_text_has_notes_not_transcript(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    save_card(conn, ids["ABC123"], notes="Great Squats", transcript="secretword", tags="legs")
    p = [p for p in snap(conn).index["posts"] if p["sc"] == "ABC123"][0]
    assert "great squats" in p["s"] and "legs" in p["s"] and "secretword" not in p["s"]


def test_events_absent_table_ok(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    conn.execute("DROP TABLE events")
    conn.execute("DROP TABLE merges")
    assert snap(conn).index["events"] == []


def test_events_from_table(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    conn.execute("""INSERT INTO events (post_id, title, kind, place, city, country, start_date, end_date, lat, lon)
                    VALUES (?, 'Guest spot', 'guest_spot', 'Nord', 'Oslo', 'NO', '2027-01-03', NULL, 59.9, 10.7)""", (pid,))
    conn.commit()
    s = snap(conn)
    ev = {"post": pid, "title": "Guest spot", "kind": "guest_spot", "place": "Nord", "city": "Oslo", "country": "NO",
          "start": "2027-01-03", "end": None, "lat": 59.9, "lon": 10.7}
    assert s.index["events"] == [ev] and s.cards[pid]["events"] == [ev]


def test_lat_lon_floats_and_invalid_dropped(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    save_card(conn, ids["ABC123"], fields={"lat": "60.39", "lon": "5,32"})
    save_card(conn, ids["DEF456"], fields={"lat": "abc", "lon": "200"})
    posts = {p["sc"]: p for p in snap(conn).index["posts"]}
    assert posts["ABC123"]["f"]["lat"] == 60.39 and posts["ABC123"]["f"]["lon"] == 5.32
    assert "lat" not in posts["DEF456"]["f"] and "lon" not in posts["DEF456"]["f"]


def test_merged_posts_excluded(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    conn.execute("INSERT INTO merges (post_id, into_id) VALUES (?, ?)", (ids["GHI789"], ids["ABC123"]))
    conn.commit()
    s = snap(conn)
    assert "GHI789" not in [p["sc"] for p in s.index["posts"]] and "GHI789" not in s.thumbs


def test_status_and_colors_in_index(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    save_card(conn, ids["ABC123"], fields={"title": "Dune", "status": "to watch", "colors": "#112233", "year": "2021"})
    p = [p for p in snap(conn).index["posts"] if p["sc"] == "ABC123"][0]
    assert p["f"]["status"] == "to watch" and p["f"]["colors"] == "#112233"


def test_any_registered_type_published(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    D.create_box(conn, "Watch", "films_tv")
    t = snap(conn).index["types"]
    assert t["films_tv"]["label"] == "Films and TV" and t["films_tv"]["group_by"] == ["kind", "genre", "status"]
    assert t["places"]["map"] and t["tattoo_artists"]["map"] and not t["workouts"]["map"]
    assert {"key": "where_to_watch", "label": "Where to watch"} in t["films_tv"]["fields"]


def test_load_settings_missing_or_bad_file(tmp_path):
    assert load_settings(tmp_path) == {"hidden_boxes": []}
    (tmp_path / "publish.json").write_text("{nope", encoding="utf-8")
    assert load_settings(tmp_path) == {"hidden_boxes": []}
    (tmp_path / "publish.json").write_text(json.dumps({"hidden_boxes": [3, "x"], "cloudflare_project": "p"}))
    assert load_settings(tmp_path) == {"hidden_boxes": [3], "cloudflare_project": "p"}
