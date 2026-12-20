import json

import pytest
from fastapi.testclient import TestClient

from sorter import db as D
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish import site as S


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    (tmp_path / "thumbs").mkdir()
    (tmp_path / "thumbs" / "ABC123.webp").write_bytes(b"RIFFwebp")
    return conn, ids


def test_writes_layout(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    out = tmp_path / "site"
    s = S.write_site(conn, tmp_path, out, now=1_700_000_000)
    for name in ("index.html", "app.css", "app.js", "logic.js", "sw.js", "placeholder.svg", "_headers",
                 "leaflet/leaflet.js", "leaflet/images/marker-icon.png", "data/index.json"):
        assert (out / name).exists(), name
    assert json.loads((out / "data/index.json").read_text(encoding="utf-8"))["v"] == 1
    assert (out / "data/cards" / f"{ids['ABC123']}.json").exists()
    assert "1700000000" in (out / "sw.js").read_text(encoding="utf-8")
    assert s.posts == 3 and s.cards == 3 and s.thumbs == 1 and s.missing_thumbs == 2 and s.files > 10


def test_republish_removes_stale_cards_and_thumbs(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out)
    assert (out / "thumbs/ABC123.webp").exists()
    workouts = [x["id"] for x in D.list_collections(conn) if x["name"] == "Workouts"][0]
    (tmp_path / "publish.json").write_text(json.dumps({"hidden_boxes": [workouts]}), encoding="utf-8")
    S.write_site(conn, tmp_path, out)
    assert not (out / "thumbs/ABC123.webp").exists()
    assert not (out / "data/cards" / f"{ids['ABC123']}.json").exists()
    assert not (tmp_path / "site.tmp").exists()


def test_headers_noindex(tmp_path, export_data):
    conn, _ = lib(tmp_path, export_data)
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out)
    assert "X-Robots-Tag: noindex" in (out / "_headers").read_text(encoding="utf-8")
    assert '<meta name="robots" content="noindex,nofollow">' in (out / "index.html").read_text(encoding="utf-8")


def test_too_many_files_raises(tmp_path, export_data, monkeypatch):
    conn, _ = lib(tmp_path, export_data)
    monkeypatch.setattr(S, "MAX_FILES", 5)
    with pytest.raises(ValueError, match="20,000"):
        S.write_site(conn, tmp_path, tmp_path / "site")
    assert not (tmp_path / "site").exists()


def test_dashboard_route_serves_index(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, _ = lib(tmp_path, export_data)
    from sorter.web import create_app
    c = TestClient(create_app(tmp_path / "lib.db"), base_url="http://127.0.0.1:8765")
    r = c.get("/dashboard/")
    assert r.status_code == 200 and '<meta name="robots"' in r.text
    assert c.get("/dashboard/data/index.json").json()["v"] == 1
    assert c.get("/dashboard/../lib.db").status_code == 404
    r = c.post("/publish/build", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/"


# --- phone redesign: box files, tiles and the self-contained view page ------------------------------------------

def test_site_has_phone_files(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    D.add_to_box(conn, ids["ABC123"], D.create_box(conn, "Trips", "places"))
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out, now=1_700_000_000)
    index = json.loads((out / "data/phone/index.json").read_text(encoding="utf-8"))
    assert index["v"] == 2 and index["widget"] == ["places"]
    assert (out / "data/phone/places.json").exists()
    view = (out / "phone/view.html").read_text(encoding="utf-8")
    assert "/*__SAVES_DATA__*/null" in view and "L.map" in view and "SavesView" in view
    assert "<script src=" not in view and "<link " not in view


def test_tiles_only_for_widget_groups(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    D.add_to_box(conn, ids["ABC123"], D.create_box(conn, "Trips", "places"))
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out, now=1)
    assert (out / "tiles/places.jpg").stat().st_size > 1000
    assert not (out / "tiles/food.jpg").exists() and not (out / "tiles/media.jpg").exists()


def test_phone_widget_setting(tmp_path):
    from sorter.publish.phone import widget_choice
    from sorter.publish.snapshot import load_settings
    (tmp_path / "publish.json").write_text(json.dumps({"phone_widget": ["food", "bogus", "places", "food"]}))
    assert widget_choice(load_settings(tmp_path).get("phone_widget")) == ["food", "places"]
    (tmp_path / "publish.json").write_text("{}")
    assert widget_choice(load_settings(tmp_path).get("phone_widget")) == ["media", "places", "food"]
