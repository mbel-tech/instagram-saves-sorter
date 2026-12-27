"""Statuses for every type, filters and saved searches, the Google My Maps export, closed places."""
import json

from fastapi.testclient import TestClient

from sorter import checks as CK
from sorter import db as D
from sorter import finder as FD
from sorter.cards import get_card, save_card
from sorter.types import STATUSES, TYPES
from sorter.web import create_app


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Altri posti', 'places', 'instagram')").lastrowid
        shop = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Shopping', 'shopping', 'user')").lastrowid
    return conn, places, shop


def post(conn, code, box, fields, saved=1_766_000_000, stype="places"):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES (?, ?, 'me', 1, ?)",
                           (code, f"https://www.instagram.com/p/{code}/", saved)).lastrowid
        if box:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, box))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', ?)", (pid, stype))
    save_card(conn, pid, fields=fields)
    return pid


def client(tmp_path):
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")


def test_every_type_with_things_to_do_has_statuses():
    assert STATUSES["places"][0] == "want to go" and "closed" in STATUSES["places"]
    assert STATUSES["shopping"] == STATUSES["furniture"] == ("still want", "bought", "dropped")
    assert STATUSES["workouts"] == ("to try", "tried", "in my routine")
    assert STATUSES["tattoo_artists"] == ("to contact", "booked", "done")
    for t in STATUSES:
        assert "status" in [f.key for f in TYPES[t].fields]


def test_status_is_never_guessed_by_ai():
    from sorter.extract import NOT_GUESSED
    assert "status" in NOT_GUESSED


def test_one_click_status_on_post_and_box_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, shop = setup(tmp_path)
    pid = post(conn, "a", places, {"name": "Bar Basso", "city": "Milan"})
    c = client(tmp_path)
    page = c.get(f"/posts/{pid}").text
    assert 'value="want to go"' in page and 'form="status-form"' in page
    box = c.get(f"/collections/{places}").text
    assert box.count('action="/posts/%d/status"' % pid) == 1 and "not for me" in box
    c.post(f"/posts/{pid}/status", data={"status": "been"})
    card = get_card(conn, pid)
    assert card["fields"]["status"] == "been" and card["sources"]["status"] == "you"
    assert 'class="chip on" aria-pressed="true">been' in c.get(f"/collections/{places}").text
    assert c.post(f"/posts/{pid}/status", data={"status": "bought"}).status_code == 400


def test_mark_a_closed_place_closed(tmp_path):
    conn, places, _ = setup(tmp_path)
    pid = post(conn, "a", places, {"name": "Bar Basso", "city": "Milan"})
    with conn:
        conn.execute('INSERT INTO flags (post_id, "check", field, detail, created_at) VALUES (?, \'may_be_closed\', \'\', \'{}\', 1)', (pid,))
    fid = conn.execute("SELECT id FROM flags").fetchone()[0]
    CK.mark_closed(conn, fid)
    assert get_card(conn, pid)["fields"]["status"] == "closed"
    assert conn.execute("SELECT status FROM flags").fetchone()[0] == "resolved"


def test_filters_beside_search(tmp_path):
    conn, places, shop = setup(tmp_path)
    a = post(conn, "a", places, {"name": "Bar Basso", "city": "Milan", "status": "want to go"})
    b = post(conn, "b", places, {"name": "Bar Luce", "city": "Milano", "status": "been"}, saved=1_700_000_000)
    s = post(conn, "s", shop, {"product": "Lamp bar", "status": "still want"}, stype="shopping")
    loose = post(conn, "l", None, {"name": "Bar Loose", "city": "Milan"})
    ids = lambda r: {x["id"] for x in r[0]}
    assert ids(FD.find(conn, {"q": "bar"})) == {a, b, s, loose}
    assert ids(FD.find(conn, {"q": "bar", "type": "places"})) == {a, b, loose}
    assert ids(FD.find(conn, {"type": "shopping"})) == {s}
    assert ids(FD.find(conn, {"box": str(places)})) == {a, b}
    assert ids(FD.find(conn, {"city": "milan"})) == {a, loose}
    assert ids(FD.find(conn, {"status": "Want to go"})) == {a}
    assert ids(FD.find(conn, {"year": "2023"})) == {b}
    assert FD.find(conn, {}) == ([], 0)
    opts = FD.options(conn)
    assert "Milan" in opts["cities"] and "2023" in opts["years"] and "still want" in opts["statuses"]


def test_saved_searches_survive_in_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, _ = setup(tmp_path)
    post(conn, "a", places, {"name": "Bar Basso", "city": "Milan", "status": "want to go"})
    c = client(tmp_path)
    page = c.get("/search", params={"city": "Milan", "status": "want to go"}).text
    assert "1 found" in page and "Save this search" in page
    c.post("/search/save", data={"name": "Milan wishlist", "city": "Milan", "status": "want to go"})
    assert FD.saved(tmp_path) == [{"name": "Milan wishlist", "params": {"city": "Milan", "status": "want to go"}}]
    assert "Milan wishlist" in c.get("/search").text
    assert json.loads((tmp_path / "settings.json").read_text())["saved_searches"][0]["name"] == "Milan wishlist"
    c.post("/search/forget", data={"name": "Milan wishlist"})
    assert FD.saved(tmp_path) == []
    assert c.post("/search/save", data={"name": "Nothing"}).status_code == 400


def test_export_for_google_my_maps(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, _ = setup(tmp_path)
    post(conn, "a", places, {"name": "Bar <Basso>", "city": "Milan", "lat": "45.4797", "lon": "9.2210", "status": "been"})
    post(conn, "b", places, {"name": "Lulu", "city": "Lisbon", "lat": "38.7", "lon": "-9.1"})
    post(conn, "c", places, {"name": "No pin", "city": "Milan"})
    c = client(tmp_path)
    r = c.get(f"/collections/{places}/export.kml")
    assert r.status_code == 200 and "kml" in r.headers["content-type"]
    body = r.text
    assert body.count("<Placemark>") == 2 and "Bar &lt;Basso&gt;" in body and "9.221000,45.479700,0" in body
    assert "Status: been" in body and "instagram.com/p/a/" in body and r.headers["x-places-without-pin"] == "1"
    only = c.get(f"/collections/{places}/export.kml", params={"city": "milan"}).text
    assert only.count("<Placemark>") == 1
    assert "Export pins for Google My Maps" in c.get(f"/collections/{places}").text
