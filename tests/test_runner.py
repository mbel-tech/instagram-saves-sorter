"""Reading every post in the background: start, progress, stop, resume after a restart, slow pace."""
import json
import threading
import time

from fastapi.testclient import TestClient

from sorter import db as D, pipeline as P
from sorter.importer import import_export
from sorter.runner import Runner
from sorter.web import create_app


def ok(conn, pid, stages, lock=None):
    with conn:
        conn.execute("INSERT OR REPLACE INTO analysis (post_id, status) VALUES (?, 'done')", (pid,))
    return {"ok": True, "error": ""}


def lib(tmp_path, export_data):
    dbp = tmp_path / "lib.db"
    conn = D.connect(dbp)
    import_export(conn, export_data)
    return dbp, conn


def wait_idle(r, secs=5):
    end = time.time() + secs
    while r.status()["running"] and time.time() < end:
        time.sleep(0.02)
    assert not r.status()["running"]


def test_run_batch_no_limit_reads_all_and_pauses(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    for i in range(5):
        conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, 'u', 1)", (f"EXTRA{i}",))
    conn.commit()
    pauses = []
    s = P.run_batch(conn, P.Stages(), limit=None, understand=ok, log=lambda m: None,
                    pause_every=3, pause_s=60, wait=lambda s: pauses.append(s) or False)
    assert s["done"] == 8 and s["stopped"] == ""
    assert pauses == [60, 60]  # a break after every 3 posts, none after the last


def test_run_batch_stops_when_asked(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    n = []
    s = P.run_batch(conn, P.Stages(), limit=None, understand=lambda *a: n.append(1) or ok(*a),
                    log=lambda m: None, should_stop=lambda: len(n) >= 1)
    assert len(n) == 1 and s["stopped"] == "stopped"


def test_runner_reads_everything_then_forgets_the_run(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=ok)
    assert r.start() is True
    wait_idle(r)
    st = r.status()
    assert st["done"] == 3 and st["failed"] == 0 and "All posts are read" in st["message"]
    assert json.loads((tmp_path / "understand.json").read_text())["wanted"] is False
    assert P.batch_queue(conn) == []


def test_runner_stops_on_sign_in_error_with_message(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    bad = lambda c, p, s, lock=None: {"ok": False, "error": "Claude could not sign you in", "fatal": True}
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=bad)
    r.start()
    wait_idle(r)
    st = r.status()
    assert st["failed"] == 1 and "Claude could not sign you in" in st["message"]
    assert json.loads((tmp_path / "understand.json").read_text())["wanted"] is False


def test_runner_failed_posts_are_not_retried_forever(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    calls = []

    def flaky(c, pid, s, lock=None):
        calls.append(pid)
        with c:
            c.execute("INSERT OR REPLACE INTO analysis (post_id, status) VALUES (?, 'failed')", (pid,))
        return {"ok": False, "error": "odd post"}
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=flaky)
    r.start()
    wait_idle(r)
    assert sorted(calls) == sorted(set(calls)) and len(calls) == 3


def test_runner_resumes_after_restart_and_stop_forgets(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    (tmp_path / "understand.json").write_text(json.dumps({"wanted": True}))
    gate = threading.Event()

    def slow(c, pid, s, lock=None):
        gate.wait(5)
        return ok(c, pid, s)
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=slow)
    assert r.resume_if_wanted() is True and r.status()["running"]
    assert r.start() is False  # already running
    r.stop()
    gate.set()
    wait_idle(r)
    assert r.status()["done"] <= 1 and "Stopped" in r.status()["message"]
    assert json.loads((tmp_path / "understand.json").read_text())["wanted"] is False
    assert Runner(dbp, P.Stages(), threading.Lock(), understand=ok).resume_if_wanted() is False


def test_runner_shares_the_one_post_at_a_time_lock(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    busy = threading.Lock()
    seen = []
    r = Runner(dbp, P.Stages(), busy, understand=lambda c, p, s, lock=None: seen.append(busy.locked()) or ok(c, p, s))
    r.start()
    wait_idle(r)
    assert seen and all(seen)


def test_web_button_status_and_auto_start_after_import(tmp_path, export_data, monkeypatch):
    dbp, conn = lib(tmp_path, export_data)
    monkeypatch.setattr("sorter.pipeline.understand_post", ok)
    c = TestClient(create_app(dbp, auto_understand=False), base_url="http://127.0.0.1:8765")
    home = c.get("/").text
    assert "Understand all" in home and "3 posts not read yet" in home
    assert c.post("/understand/all", follow_redirects=False).status_code == 303
    for _ in range(250):
        if not c.get("/understand/status").json()["running"]:
            break
        time.sleep(0.02)
    st = c.get("/understand/status").json()
    assert st["done"] == 3 and st["left"] == 0
    assert c.post("/understand/stop", follow_redirects=False).status_code == 303
    assert c.post("/understand/all", headers={"origin": "https://evil.example"}).status_code == 403


def test_import_starts_reading_in_the_background(tmp_path, monkeypatch):
    from tests.test_web import make_export_zip
    monkeypatch.setattr("sorter.pipeline.understand_post", ok)
    dbp = tmp_path / "lib.db"
    c = TestClient(create_app(dbp, auto_understand=True), base_url="http://127.0.0.1:8765")
    z = make_export_zip(tmp_path / "export.zip")
    with open(z, "rb") as f:
        r = c.post("/import", files={"export": ("export.zip", f, "application/zip")})
    assert "has started in the background" in r.text
    for _ in range(250):
        if not c.get("/understand/status").json()["running"]:
            break
        time.sleep(0.02)
    st = c.get("/understand/status").json()
    assert st["done"] >= 1 and st["left"] == 0 and "All posts are read" in st["message"]


def test_only_one_reader_across_windows(tmp_path):
    import threading
    from sorter import pipeline as PL
    from sorter.runner import Runner
    from sorter import db as D
    D.connect(tmp_path / "library.db")
    (tmp_path / "reader.lock").write_text("1")
    r = Runner(tmp_path / "library.db", PL.Stages(), threading.Lock(), understand=lambda *a: {"ok": True})
    r.start(); r.wait(5)
    assert "already reading" in r.status()["message"]
