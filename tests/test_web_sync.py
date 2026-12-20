import time

from fastapi.testclient import TestClient

from sorter import sync as S
from sorter.web import create_app


def app(tmp_path, monkeypatch, auto=False):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    return TestClient(create_app(tmp_path / "library.db", auto_understand=auto), base_url="http://127.0.0.1")


def test_home_shows_not_checked_and_button(tmp_path, monkeypatch):
    c = app(tmp_path, monkeypatch)
    r = c.get("/settings")
    assert "Not checked yet" in r.text and "Check for new saves now" in r.text


def test_check_now_runs_sync_in_background_and_shows_result(tmp_path, monkeypatch):
    calls = []

    def fake(conn, data_dir, lock=None):
        calls.append(data_dir)
        with conn:
            conn.execute("INSERT INTO sync_runs (started_at, finished_at, status, new_posts, message) "
                         "VALUES (1, 2, 'ok', 0, 'No new saves.')")
        return S.SyncResult("ok", message="No new saves.")
    monkeypatch.setattr(S, "run_sync", fake)
    c = app(tmp_path, monkeypatch)
    r = c.post("/sync/run", follow_redirects=False)
    assert r.status_code == 303
    for _ in range(50):
        if not c.get("/sync/status").json()["running"]:
            break
        time.sleep(0.02)
    assert calls == [tmp_path]
    assert "No new saves." in c.get("/settings").text


def test_new_posts_start_the_ai_step(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "run_sync", lambda conn, d, lock=None: S.SyncResult("ok", new_posts=2))
    started = []
    from sorter import runner as R
    monkeypatch.setattr(R.Runner, "start", lambda self, retry_failed=False: started.append(1) or True)
    monkeypatch.setattr(R.Runner, "resume_if_wanted", lambda self: False)
    c = app(tmp_path, monkeypatch, auto=True)
    c.post("/sync/run")
    for _ in range(50):
        if started:
            break
        time.sleep(0.02)
    assert started


def test_paused_shows_resume_and_resume_clears(tmp_path, monkeypatch):
    S._save_state(tmp_path, True, "Paused: Instagram said 429.")
    monkeypatch.setattr(S, "run_sync", lambda conn, d, lock=None: S.SyncResult("ok"))
    c = app(tmp_path, monkeypatch)
    r = c.get("/")
    assert "Instagram said 429" in r.text and 'action="/sync/resume"' in r.text
    assert "Check for new saves now" not in r.text
    c.post("/sync/resume")
    assert S.load_state(tmp_path)["paused"] is False


def test_cross_site_post_refused(tmp_path, monkeypatch):
    c = app(tmp_path, monkeypatch)
    assert c.post("/sync/run", headers={"Origin": "https://evil.example"}).status_code == 403
