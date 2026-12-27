"""Export pins for Google My Maps: a box with its sub-boxes, split places, the 2,000-pin limit, Leave alone and hidden."""
import io
import zipfile

from fastapi.testclient import TestClient

from sorter import db as D
from sorter import kml as K
from sorter import split as SP
from sorter.cards import save_card
from sorter.web import create_app


def box(conn, name, parent=None, kind="places"):
    with conn:
        return conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES (?, ?, 'instagram', ?)",
                            (name, kind, parent)).lastrowid


def post(conn, code, boxes, fields):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES (?, ?, 'me', 1, 1)",
                           (code, f"https://www.instagram.com/p/{code}/")).lastrowid
        for b in boxes:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, b))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (pid,))
    save_card(conn, pid, fields=fields)
    return pid


def pin(name, lat="41.39", lon="2.17", **more):
    return {"name": name, "lat": lat, "lon": lon, **more}


def library(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    altri = box(conn, "Altri posti")
    barca = box(conn, "Barcellonazione", altri)
    dreamhouse = box(conn, "Dream house", altri)
    stuff = box(conn, "Stuff", altri)
    D.set_leave_alone(conn, dreamhouse, True)
    D.set_hidden(conn, stuff, True)
    return conn, altri, barca, dreamhouse, stuff


def client(tmp_path):
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")


def test_box_export_has_sub_boxes_and_says_which_box(tmp_path):
    conn, altri, barca, *_ = library(tmp_path)
    post(conn, "a", [altri], pin("Bar Basso", "45.48", "9.22", city="Milan"))
    post(conn, "b", [barca], pin("El Xampanyet", city="Barcelona"))
    r = client(tmp_path).get(f"/collections/{altri}/export.kml")
    assert r.status_code == 200 and "kml" in r.headers["content-type"]
    assert r.text.count("<Placemark>") == 2 and r.headers["x-pins"] == "2"
    assert "Box: Altri posti › Barcellonazione" in r.text and "El Xampanyet" in r.text
    only = client(tmp_path).get(f"/collections/{barca}/export.kml").text
    assert only.count("<Placemark>") == 1 and "Bar Basso" not in only


def test_split_places_each_get_a_pin(tmp_path):
    conn, altri, barca, *_ = library(tmp_path)
    pid = post(conn, "s", [altri], {"name": "Five bars in Barcelona"})
    SP.save(conn, pid, [{"kind": "places", "name": "Bar Uno", "city": "Barcelona"},
                        {"kind": "places", "name": "Bar Dos", "city": "Barcelona"}])
    with conn:
        conn.execute("UPDATE post_things SET box_id = ?, lat = 41.38, lon = 2.18 WHERE post_id = ?", (barca, pid))
    body = client(tmp_path).get(f"/collections/{altri}/export.kml").text
    assert "Bar Uno" in body and "Bar Dos" in body and body.count("<Placemark>") == 2
    assert "Box: Altri posti › Barcellonazione" in body


def test_leave_alone_and_hidden_are_never_exported_or_offered(tmp_path):
    conn, altri, barca, dreamhouse, stuff = library(tmp_path)
    post(conn, "ok", [barca], pin("Fine"))
    post(conn, "alone", [dreamhouse], pin("Dreamhouse secret"))
    post(conn, "hid", [stuff], pin("Stuff secret"))
    post(conn, "both", [barca, dreamhouse], pin("Also on a board"))   # in a Leave alone box too: left out
    post(conn, "both2", [barca, stuff], pin("Also hidden"))
    c = client(tmp_path)
    body = c.get(f"/collections/{altri}/export.kml").text
    assert "Fine" in body and body.count("<Placemark>") == 1
    for secret in ("Dreamhouse", "Stuff", "Also on a board", "Also hidden"):
        assert secret not in body
    assert c.get(f"/collections/{dreamhouse}/export.kml").status_code == 404
    assert c.get(f"/collections/{stuff}/export.kml").status_code == 404
    assert "Export pins for Google My Maps" in c.get(f"/collections/{altri}").text
    assert "Export pins for Google My Maps" not in c.get(f"/collections/{dreamhouse}").text
    assert "Export pins for Google My Maps" not in c.get(f"/collections/{stuff}").text
    assert K.box_pins(conn, dreamhouse) == ([], 0) and K.box_pins(conn, stuff) == ([], 0)


def test_places_without_pin_are_counted_not_exported(tmp_path):
    conn, altri, *_ = library(tmp_path)
    post(conn, "a", [altri], pin("Has pin"))
    post(conn, "b", [altri], {"name": "No pin yet", "city": "Oslo"})
    r = client(tmp_path).get(f"/collections/{altri}/export.kml")
    assert r.text.count("<Placemark>") == 1 and r.headers["x-places-without-pin"] == "1"


def test_over_2000_pins_comes_as_a_zip_of_files_my_maps_accepts():
    pins = [{"name": f"P{i}", "lat": 41.0, "lon": 2.0, "box": "Altri posti", "description": ""} for i in range(4100)]
    files = K.files_for("Altri posti", pins)
    assert len(files) == 3 and [f.count("<Placemark>") for f in files] == [2000, 2000, 100]
    assert "Altri posti (1 of 3)" in files[0]
    assert all(len(f.encode("utf-8")) < 5_000_000 for f in files)
    assert len(K.files_for("Small", pins[:5])) == 1


def test_big_box_download_is_a_zip(tmp_path, monkeypatch):
    conn, altri, *_ = library(tmp_path)
    for i in range(5):
        post(conn, f"p{i}", [altri], pin(f"Place {i}"))
    monkeypatch.setattr(K, "MAX_ROWS", 2)
    r = client(tmp_path).get(f"/collections/{altri}/export.kml")
    assert r.headers["content-type"] == "application/zip" and ".zip" in r.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert len(names) == 3 and all(n.endswith(".kml") for n in names)
