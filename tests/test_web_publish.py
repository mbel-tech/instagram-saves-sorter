"""Choose which boxes go to the phone dashboard, and build it from the PC app."""
import json

from fastapi.testclient import TestClient

from sorter import db as D
from sorter.importer import import_export
from sorter.web import create_app


def app(tmp_path, monkeypatch, export_data):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    dbp = tmp_path / "library.db"
    conn = D.connect(dbp)
    import_export(conn, export_data)
    c = TestClient(create_app(dbp), base_url="http://127.0.0.1:8765")
    box = D.list_collections(conn)[0]["id"]
    return c, conn, box


def settings(tmp_path):
    return json.loads((tmp_path / "publish.json").read_text(encoding="utf-8"))


def test_toggle_box_on_phone_keeps_other_keys(tmp_path, monkeypatch, export_data):
    c, conn, box = app(tmp_path, monkeypatch, export_data)
    (tmp_path / "publish.json").write_text(json.dumps({"project": "my-saves", "hidden_boxes": []}))
    page = c.get(f"/collections/{box}").text
    assert "Show on phone dashboard" in page and "checked" in page
    r = c.post(f"/collections/{box}/publish", data={"show": ""}, follow_redirects=False)
    assert r.status_code == 303
    assert settings(tmp_path) == {"project": "my-saves", "hidden_boxes": [box]}
    assert "checked" not in c.get(f"/collections/{box}").text.split("Show on phone dashboard")[0][-200:]
    c.post(f"/collections/{box}/publish", data={"show": ""})
    assert settings(tmp_path)["hidden_boxes"] == [box]  # no doubles
    c.post(f"/collections/{box}/publish", data={"show": "on"})
    assert settings(tmp_path) == {"project": "my-saves", "hidden_boxes": []}


def test_hidden_box_left_out_of_the_built_site(tmp_path, monkeypatch, export_data):
    c, conn, box = app(tmp_path, monkeypatch, export_data)
    c.post(f"/collections/{box}/publish", data={"show": ""})
    r = c.post("/publish")
    assert r.status_code == 200 and "posts" in r.text and "/dashboard/" in r.text
    index = json.loads((tmp_path / "site" / "data" / "index.json").read_text(encoding="utf-8"))
    assert box not in [b["id"] for b in index["boxes"]]


def test_publish_bad_box_and_foreign_origin(tmp_path, monkeypatch, export_data):
    c, conn, box = app(tmp_path, monkeypatch, export_data)
    assert c.post("/collections/99999/publish", data={"show": ""}).status_code == 404
    assert c.post(f"/collections/{box}/publish", data={"show": ""},
                  headers={"origin": "https://evil.example"}).status_code == 403
    assert c.post("/publish", headers={"origin": "https://evil.example"}).status_code == 403
    assert not (tmp_path / "publish.json").exists()


def test_home_has_publish_button(tmp_path, monkeypatch, export_data):
    c, conn, box = app(tmp_path, monkeypatch, export_data)
    assert 'action="/publish"' in c.get("/settings").text
