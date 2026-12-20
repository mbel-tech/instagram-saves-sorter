import zipfile

from fastapi.testclient import TestClient

from sorter.db import connect, list_collections
from sorter.export_parser import CollectionEntry, ExportData
from sorter.importer import import_export
from sorter.web import create_app
from tests.test_export_parser import make_export_zip


def client_with(tmp_path, data=None):
    db = tmp_path / "lib.db"
    if data is not None:
        import_export(connect(db), data)
    return TestClient(create_app(db), base_url="http://127.0.0.1:8765"), db


def test_home_lists_collections_and_inbox(tmp_path, export_data):
    c, _ = client_with(tmp_path, export_data)
    r = c.get("/")
    assert r.status_code == 200
    assert "Workouts" in r.text and "Cafés" in r.text and "To sort (1)" in r.text


def test_inbox_page_shows_uncollected_post(tmp_path, export_data):
    c, _ = client_with(tmp_path, export_data)
    r = c.get("/inbox")
    assert "inkby_mia" in r.text
    assert "https://www.instagram.com/p/GHI789/" in r.text


def test_collection_page(tmp_path, export_data):
    c, db = client_with(tmp_path, export_data)
    wid = next(x["id"] for x in list_collections(connect(db)) if x["name"] == "Workouts")
    r = c.get(f"/collections/{wid}")
    assert r.status_code == 200 and "coach_anna" in r.text
    assert c.get("/collections/9999").status_code == 404


def test_set_type_valid_and_invalid(tmp_path, export_data):
    c, db = client_with(tmp_path, export_data)
    wid = next(x["id"] for x in list_collections(connect(db)) if x["name"] == "Workouts")
    r = c.post(f"/collections/{wid}/type", data={"type": "workouts"}, follow_redirects=False)
    assert r.status_code == 303
    assert next(x["type"] for x in list_collections(connect(db)) if x["id"] == wid) == "workouts"
    assert c.post(f"/collections/{wid}/type", data={"type": "banana"}).status_code == 400


def test_upload_zip_imports(tmp_path):
    c, _ = client_with(tmp_path)
    z = make_export_zip(tmp_path / "export.zip")
    with open(z, "rb") as f:
        r = c.post("/import", files={"export": ("export.zip", f, "application/zip")})
    assert r.status_code == 200
    assert "3 new posts" in r.text


def test_upload_wrong_file_400(tmp_path):
    c, _ = client_with(tmp_path)
    p = tmp_path / "bad.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("liked_posts.json", "{}")
    with open(p, "rb") as f:
        r = c.post("/import", files={"export": ("bad.zip", f, "application/zip")})
    assert r.status_code == 400


def test_escapes_html_in_names(tmp_path):
    c, _ = client_with(tmp_path, ExportData([], [CollectionEntry("<script>x</script>", None, [])]))
    r = c.get("/")
    assert "<script>x</script>" not in r.text and "&lt;script&gt;" in r.text


# --- Final review fixes ---
def test_foreign_host_rejected(tmp_path, export_data):
    c, _ = client_with(tmp_path, export_data)
    assert c.get("/", headers={"host": "evil.example"}).status_code == 400


def test_cross_origin_post_rejected(tmp_path, export_data):
    c, db = client_with(tmp_path, export_data)
    wid = list_collections(connect(db))[0]["id"]
    r = c.post(f"/collections/{wid}/type", data={"type": "places"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = c.post(f"/collections/{wid}/type", data={"type": "places"}, headers={"origin": "http://127.0.0.1:8765"}, follow_redirects=False)
    assert r.status_code == 303


def test_millisecond_timestamp_renders(tmp_path):
    from sorter.export_parser import SavedPost
    c, _ = client_with(tmp_path, ExportData([SavedPost("MS1", "https://www.instagram.com/p/MS1/", "a", 1700000000000)], []))
    r = c.get("/inbox")
    assert r.status_code == 200 and "2023-11-14" in r.text


def test_import_result_shows_skipped(tmp_path):
    import json as _json
    c, _ = client_with(tmp_path)
    p = tmp_path / "x.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("saved_posts.json", _json.dumps({"saved_saved_media": [{"title": "no url"}]}))
    with open(p, "rb") as f:
        r = c.post("/import", files={"export": ("x.zip", f, "application/zip")})
    assert "1 rows skipped" in r.text


def test_furniture_type_accepted(tmp_path, export_data):
    c, db = client_with(tmp_path, export_data)
    wid = list_collections(connect(db))[0]["id"]
    r = c.post(f"/collections/{wid}/type", data={"type": "furniture"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Furniture" in c.get("/").text
