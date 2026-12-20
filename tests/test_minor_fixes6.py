"""Deferred review minors from piece 5."""
import json
import threading
import time

from fastapi.testclient import TestClient

from sorter import db as D, pipeline as P
from sorter.runner import Runner
from sorter.web import create_app
from tests.test_runner import lib, ok, wait_idle


def test_start_during_the_last_moments_of_a_run_is_not_lost(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    gate = threading.Event()
    seen = []

    def slow(c, pid, s, lock=None):
        seen.append(pid)
        gate.wait(5)
        return ok(c, pid, s)
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=slow)
    r.start()
    time.sleep(0.05)
    assert r.start() is False  # a run is going: remembered, not dropped
    conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES ('LATE1', 'u', 1)")
    conn.commit()
    gate.set()
    wait_idle(r)
    late = conn.execute("SELECT id FROM posts WHERE shortcode='LATE1'").fetchone()[0]
    assert late in seen


def test_box_under_a_hidden_parent_says_so(tmp_path, monkeypatch, export_data):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    dbp, conn = lib(tmp_path, export_data)
    parent = D.list_collections(conn)[0]["id"]
    sub = D.create_subbox(conn, parent, "Inner")
    (tmp_path / "publish.json").write_text(json.dumps({"hidden_boxes": [parent]}))
    c = TestClient(create_app(dbp), base_url="http://127.0.0.1:8765")
    page = c.get(f"/collections/{sub}").text
    assert "A box above this one is kept off the phone" in page


def test_preview_button_rebuilds_the_site(tmp_path, monkeypatch, export_data):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    dbp, conn = lib(tmp_path, export_data)
    c = TestClient(create_app(dbp), base_url="http://127.0.0.1:8765")
    assert 'action="/publish/build"' in c.get("/settings").text
    r = c.post("/publish/build", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/dashboard/"
    assert (tmp_path / "site" / "data" / "index.json").exists()
