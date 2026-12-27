import json
import re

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


def test_every_tile_goes_up(tmp_path, export_data):
    # Stock photos only (no saves in them): the widget shows a few, the dashboard Home uses all of them.
    from sorter.publish.phone import GROUPS
    logic = (S.APP_DIR / "logic.js").read_text(encoding="utf-8")
    home = {v for block in re.findall(r"const TILE_OF_(?:NAME|TYPE) = \{(.*?)\};", logic, re.S)
            for v in re.findall(r':\s*"(\w+)"', block)}
    assert {"videogames", "books", "ai", "places"} <= home
    conn, ids = lib(tmp_path, export_data)
    D.add_to_box(conn, ids["ABC123"], D.create_box(conn, "Trips", "places"))
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out, now=1)
    assert sorted(p.stem for p in (out / "tiles").iterdir()) == sorted(home | set(GROUPS))
    for g in home | set(GROUPS):
        assert 1000 < (out / f"tiles/{g}.jpg").stat().st_size <= 60 * 1024


def test_phone_widget_setting(tmp_path):
    from sorter.publish.phone import widget_choice
    from sorter.publish.snapshot import load_settings
    (tmp_path / "publish.json").write_text(json.dumps({"phone_widget": ["food", "bogus", "places", "food"]}))
    assert widget_choice(load_settings(tmp_path).get("phone_widget")) == ["food", "places"]
    (tmp_path / "publish.json").write_text("{}")
    assert widget_choice(load_settings(tmp_path).get("phone_widget")) == ["media", "places", "food"]


def test_dashboard_gets_the_fetched_covers(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    films = D.create_box(conn, "Watch", "films_tv")
    alone, hidden = D.create_box(conn, "Inspo", "films_tv"), D.create_box(conn, "Private", "films_tv")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    for sc in ("ABC123", "DEF456", "GHI789"):
        D.add_to_box(conn, ids[sc], films)
    D.add_to_box(conn, ids["DEF456"], alone)
    D.add_to_box(conn, ids["GHI789"], hidden)
    (tmp_path / "pics").mkdir()
    for sc in ("ABC123", "DEF456", "GHI789"):
        (tmp_path / "pics" / f"{sc}.webp").write_bytes(b"RIFFcover")
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out)
    posts = {p["sc"]: p for p in json.loads((out / "data" / "index.json").read_text(encoding="utf-8"))["posts"]}
    cv = posts["ABC123"]["cv"]
    assert re.fullmatch(r"ABC123-c\d+", cv) and (out / "thumbs" / f"{cv}.webp").read_bytes() == b"RIFFcover"
    assert all("cv" not in p for sc, p in posts.items() if sc != "ABC123")  # also in a Leave alone or hidden box: skipped
    assert not list((out / "thumbs").glob("DEF456-c*")) and not list((out / "thumbs").glob("GHI789-c*"))
