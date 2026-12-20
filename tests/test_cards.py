from sorter import db as D
from sorter.cards import get_card, group_values, save_card, search
from sorter.importer import import_export
from sorter.types import TYPES


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "l.db")
    import_export(conn, export_data)
    return conn


def pid(conn, code):
    return conn.execute("SELECT id FROM posts WHERE shortcode = ?", (code,)).fetchone()[0]


def test_types_registry():
    assert set(TYPES) == {"workouts", "places", "shopping", "resources", "tattoo_artists", "furniture", "films_tv", "books", "games", "podcasts", "diy", "recipes", "palettes", "none"}
    assert [f.key for f in TYPES["places"].fields][:4] == ["name", "category", "address", "city"]
    assert TYPES["places"].group_by == ["country", "city", "status"]


def test_round_trip_and_partial_update(tmp_path, export_data):
    conn = lib(tmp_path, export_data)
    p = pid(conn, "DEF456")
    assert get_card(conn, p)["fields"] == {}
    save_card(conn, p, summary="Cosy cafe", fields={"city": "Bergen", "name": "Lulu"})
    save_card(conn, p, notes="go on a Sunday", fields={"city": "Bergen", "name": "Lulu", "category": "cafe"})
    c = get_card(conn, p)
    assert c["summary"] == "Cosy cafe" and c["notes"] == "go on a Sunday"
    assert c["fields"]["category"] == "cafe"


def test_search_finds_everything(tmp_path, export_data):
    conn = lib(tmp_path, export_data)
    p = pid(conn, "DEF456")
    save_card(conn, p, notes="sunday brunch", tags="coffee, brunch", fields={"city": "Bergen"})
    for q in ["sunday", "coffee", "bergen", "cafe_lulu", "Bergen brunch"]:
        assert [r["id"] for r in search(conn, q)] == [p], q
    assert [r["id"] for r in search(conn, "coach_anna")] == [pid(conn, "ABC123")]


def test_search_special_characters(tmp_path, export_data):
    conn = lib(tmp_path, export_data)
    assert search(conn, 'a"b* -c: OR (') == []
    assert search(conn, "   ") == []


def test_search_diacritics(tmp_path, export_data):
    conn = lib(tmp_path, export_data)
    p = pid(conn, "DEF456")
    save_card(conn, p, fields={"name": "Café Lulu"})
    assert [r["id"] for r in search(conn, "cafe")] == [p]


def test_group_values_merges_case(tmp_path, export_data):
    conn = lib(tmp_path, export_data)
    cafes = next(c["id"] for c in D.list_collections(conn) if c["name"] == "Workouts")
    save_card(conn, pid(conn, "ABC123"), fields={"city": "bergen"})
    save_card(conn, pid(conn, "DEF456"), fields={"city": "Bergen "})
    assert group_values(conn, cafes, "city") == [("Bergen", 2)] or group_values(conn, cafes, "city") == [("bergen", 2)]
