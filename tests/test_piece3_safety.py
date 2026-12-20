"""Safety net: backups, restore, gone posts, Claude credits, the status line, Settings, Update, shortcuts."""
import sqlite3
import subprocess
import time
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from sorter import backup as B
from sorter import db as D
from sorter import pipeline as PL
from sorter import settings as ST
from sorter import shortcut as SH
from sorter import status as STS
from sorter import updater as UP
from sorter import usage as U
from sorter.importer import import_export
from sorter.web import create_app


def lib(tmp_path, export_data=None):
    dbp = tmp_path / "library.db"
    conn = D.connect(dbp)
    if export_data is not None:
        import_export(conn, export_data)
    return dbp, conn


def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")


# -- backups -----------------------------------------------------------------------------------------------
def test_backup_is_a_working_copy(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    made = B.make_backup(dbp, "import")
    assert made.parent == tmp_path / "backups" and made.name.endswith("-import.db")
    copy = sqlite3.connect(made)
    assert copy.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == len(export_data.posts)


def test_no_library_no_backup(tmp_path):
    assert B.make_backup(tmp_path / "library.db") is None


def test_keeps_newest_seven_and_one_per_month(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    stamps = [datetime(2026, m, d, 12).timestamp() for m, d in
              [(9, 1), (9, 20), (10, 3), (10, 30), (11, 2), (12, 1), (12, 2), (12, 3), (12, 4), (12, 5), (12, 6),
               (12, 7), (12, 8)]]
    for t in stamps:
        B.make_backup(dbp, conn=conn, now=t)
    names = [p.name[8:16] for p in B.list_backups(tmp_path)]
    assert names[:7] == ["20261208", "20261207", "20261206", "20261205", "20261204", "20261203", "20261202"]
    assert set(names[7:]) == {"20261102", "20261030", "20260920"}  # newest of November, October, September


def test_second_folder_gets_a_copy(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    other = tmp_path / "onedrive"
    ST.save(tmp_path, backup_dir=str(other))
    made = B.make_backup(dbp, "by-hand")
    assert (other / made.name).exists()


def test_daily_backup_only_when_due(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    first = B.backup_if_due(dbp, now=time.time())
    assert first is not None
    assert B.backup_if_due(dbp, now=time.time() + 3600) is None
    assert B.backup_if_due(dbp, now=time.time() + 25 * 3600) is not None


def test_upgrading_an_old_library_backs_it_up_first(tmp_path):
    dbp = tmp_path / "library.db"
    old = sqlite3.connect(dbp)
    old.executescript(D.SCHEMA_V1 + D.MIGRATE_V2 + D.MIGRATE_V3 + D.MIGRATE_V4 + D.MIGRATE_V5 +
                      "PRAGMA user_version = 5;")
    old.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES ('abc', 'u', 1)")
    old.commit()
    old.close()
    conn = D.connect(dbp)
    found = B.list_backups(tmp_path)
    assert len(found) == 1 and "before-upgrade" in found[0].name
    saved = sqlite3.connect(found[0])
    assert saved.execute("PRAGMA user_version").fetchone()[0] == 5
    assert conn.execute("PRAGMA user_version").fetchone()[0] == D.SCHEMA_VERSION


def test_a_new_library_is_not_backed_up(tmp_path):
    D.connect(tmp_path / "library.db")
    assert B.list_backups(tmp_path) == []


def test_restore_puts_backup_back_and_keeps_a_safety_copy(tmp_path, export_data, monkeypatch):
    monkeypatch.setattr(B, "_app_running", lambda: False)
    dbp, conn = lib(tmp_path, export_data)
    saved = B.make_backup(dbp, "by-hand", now=time.time() - 60)
    with conn:
        conn.execute("DELETE FROM post_collections")
        conn.execute("DELETE FROM posts")
    conn.close()
    safety = B.restore(dbp, saved)
    assert "before-restore" in safety.name
    again = sqlite3.connect(dbp)
    assert again.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == len(export_data.posts)


def test_restore_refuses_while_open_or_reading(tmp_path, export_data, monkeypatch):
    dbp, conn = lib(tmp_path, export_data)
    saved = B.make_backup(dbp)
    monkeypatch.setattr(B, "_app_running", lambda: True)
    with pytest.raises(RuntimeError, match="open"):
        B.restore(dbp, saved)
    monkeypatch.setattr(B, "_app_running", lambda: False)
    (tmp_path / "reader.lock").write_text("1")
    with pytest.raises(RuntimeError, match="being read"):
        B.restore(dbp, saved)


def test_restore_refuses_a_file_that_is_not_a_library(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 100)
    with pytest.raises(ValueError):
        B.restore(dbp, junk)


def test_import_and_weekly_check_back_up_first(tmp_path, export_data, monkeypatch):
    from sorter import sync as S
    dbp, conn = lib(tmp_path, export_data)
    monkeypatch.setattr(S, "_run", lambda *a: S.SyncResult("ok", message="No new saves."))
    S.resume(tmp_path)
    S.run_sync(conn, tmp_path)
    assert any("weekly-check" in p.name for p in B.list_backups(tmp_path))


# -- gone posts --------------------------------------------------------------------------------------------
def test_gone_after_two_empty_answers_a_week_apart(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    pid = conn.execute("SELECT id FROM posts LIMIT 1").fetchone()[0]
    t0 = 1_700_000_000
    assert PL.mark_empty(conn, pid, now=t0) is False
    assert PL.mark_empty(conn, pid, now=t0 + 3 * 86400) is False  # too soon: still just waiting
    assert PL.mark_empty(conn, pid, now=t0 + 8 * 86400) is True
    assert conn.execute("SELECT gone FROM posts WHERE id = ?", (pid,)).fetchone()[0] == 1


def test_queue_skips_gone_and_waiting_posts_until_due(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    a, b = [r[0] for r in conn.execute("SELECT id FROM posts ORDER BY id LIMIT 2")]
    now = int(time.time())
    with conn:
        conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'failed'), (?, 'failed')", (a, b))
        conn.execute("UPDATE posts SET gone = 1, empty_at = ? WHERE id = ?", (now - 30 * 86400, a))
        conn.execute("UPDATE posts SET empty_at = ? WHERE id = ?", (now - 86400, b))
    q = PL.batch_queue(conn, retry_failed=True)
    assert a not in q and b not in q
    assert PL.failed_count(conn) == 0  # neither counts as failed
    with conn:
        conn.execute("UPDATE posts SET empty_at = ? WHERE id = ?", (now - 8 * 86400, b))
    assert b in PL.batch_queue(conn, retry_failed=False)  # the second try comes with the normal run
    assert PL.second_tries_due(conn) == 1


def test_empty_answer_marks_post_and_a_good_read_clears_it(tmp_path, export_data):
    from sorter import fetch as F
    from sorter import extract as X
    dbp, conn = lib(tmp_path, export_data)
    pid = conn.execute("SELECT id FROM posts LIMIT 1").fetchone()[0]

    def empty(code, url, work):
        return F.Fetched()
    st = PL.Stages(fetch=empty, media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t")
    out = PL.understand_post(conn, pid, st)
    assert out["gone"] and conn.execute("SELECT empty_at FROM posts WHERE id = ?", (pid,)).fetchone()[0]

    st2 = PL.Stages(fetch=lambda c, u, w: F.Fetched(caption="Bar Basso, Milan"), ocr=lambda imgs: "",
                    extract=lambda req: X.Extraction(suggested_type="places", box="", summary="A bar",
                                                     tags="bar", fields={"name": "Bar Basso"}),
                    media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t")
    assert PL.understand_post(conn, pid, st2)["ok"]
    assert tuple(conn.execute("SELECT empty_at, gone FROM posts WHERE id = ?", (pid,)).fetchone()) == (None, 0)


def test_gone_page_and_chip(tmp_path, export_data, monkeypatch):
    c = app(tmp_path, monkeypatch)
    conn = D.connect(tmp_path / "library.db")
    import_export(conn, export_data)
    pid = conn.execute("SELECT id FROM posts LIMIT 1").fetchone()[0]
    with conn:
        conn.execute("UPDATE posts SET gone = 1, empty_at = 1 WHERE id = ?", (pid,))
    assert "No longer on Instagram (1)" in c.get("/").text
    assert f"/posts/{pid}" in c.get("/gone").text
    assert "No longer on Instagram" in c.get(f"/posts/{pid}").text


# -- Claude credits ----------------------------------------------------------------------------------------
def test_usage_is_recorded_per_day_and_priced(tmp_path):
    dbp, conn = lib(tmp_path)
    today = date.today().isoformat()
    U.record("claude-haiku-5-5", SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0,
                                                 server_tool_use=SimpleNamespace(web_search_requests=2)),
             db_path=dbp, day=today)
    U.record("claude-haiku-5-5", {"input_tokens": 1_000_000, "output_tokens": 0}, db_path=dbp, day=today)
    t = U.month_total(conn, ST.load(tmp_path))
    assert t["input_tokens"] == 1_001_000 and t["output_tokens"] == 200 and t["searches"] == 2
    assert t["requests"] == 2
    assert t["cost"] == pytest.approx(1.001 * 0.10 + 0.0002 * 0.50 + 2 * 0.01)


def test_usage_off_until_enabled_and_never_raises(tmp_path):
    U.enable(None)
    U.record("m", {"input_tokens": 5})  # nowhere to write: silently nothing
    U.record("m", {"input_tokens": 5}, db_path=tmp_path / "missing" / "x.db")  # broken path: still no error


def test_every_claude_call_is_counted(tmp_path):
    from sorter import extract as X
    dbp, conn = lib(tmp_path)
    U.enable(dbp)
    try:
        fake = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: SimpleNamespace(
            usage=SimpleNamespace(input_tokens=10, output_tokens=3), stop_reason="end_turn", content=[])))
        X.call({"model": "claude-haiku-5-5"}, client=fake)
    finally:
        U.enable(None)
    assert tuple(conn.execute("SELECT input_tokens, output_tokens FROM claude_usage").fetchone()) == (10, 3)


def test_settings_reject_bad_prices(tmp_path):
    (tmp_path / "settings.json").write_text('{"price_input": "lots", "price_output": -1, "backup_dir": "x"}')
    st = ST.load(tmp_path)
    assert st["price_input"] == 0.10 and st["price_output"] == 0.50 and st["backup_dir"] == "x"


# -- status line -------------------------------------------------------------------------------------------
def test_hours_left_from_the_pace_of_recent_posts(tmp_path, export_data):
    dbp, conn = lib(tmp_path)
    with conn:
        for i in range(6):
            pid = conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, 'u', 1)", (f"p{i}",)).lastrowid
            conn.execute("INSERT INTO analysis (post_id, status, analysed_at) VALUES (?, 'done', ?)", (pid, 1000 + i * 30))
    assert STS.hours_left(conn, 3600) == "about 30 hours left"
    assert STS.hours_left(conn, 10) == "about 5 minutes left"
    assert STS.hours_left(conn, 0) == ""


def test_status_lines_go_red_for_problems(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    lines = {l["what"]: l for l in STS.lines(conn, tmp_path, run={}, sync={"paused": False}, schedule_on=None)}
    assert lines["Claude"]["ok"] is True and lines["Backup"]["ok"] is False
    D.set_state(conn, "claude_problem", "Claude could not sign you in.")
    B.make_backup(dbp)
    lines = {l["what"]: l for l in STS.lines(conn, tmp_path, run={}, sync={"paused": True, "message": "Log in."},
                                              schedule_on=True)}
    assert lines["Claude"]["ok"] is False and "sign you in" in lines["Claude"]["text"]
    assert lines["Instagram"]["ok"] is False and "Log in." in lines["Instagram"]["text"]
    assert lines["Backup"]["ok"] is True
    assert lines["Weekly check"]["ok"] is False  # on, but it never ran


def test_home_shows_status_and_credits_and_settings_holds_the_rest(tmp_path, monkeypatch):
    c = app(tmp_path, monkeypatch)
    home = c.get("/").text
    assert 'class="status"' in home and "Claude is working." in home and "Claude this month" in home
    assert 'action="/import"' not in home
    s = c.get("/settings").text
    assert 'action="/import"' in s and 'action="/publish"' in s and "Back up now" in s


def test_settings_save_and_back_up_now(tmp_path, monkeypatch):
    c = app(tmp_path, monkeypatch)
    r = c.post("/settings/save", data={"backup_dir": "", "price_input": "0,2", "price_output": "$1",
                                       "price_search": "0.01"}, follow_redirects=False)
    assert r.status_code == 303
    assert ST.load(tmp_path)["price_input"] == 0.2 and ST.load(tmp_path)["price_output"] == 1.0
    assert c.post("/settings/save", data={"price_input": "x", "price_output": "1", "price_search": "1"}).status_code == 400
    c.post("/settings/backup")
    assert any("by-hand" in p.name for p in B.list_backups(tmp_path))


# -- update ------------------------------------------------------------------------------------------------
class FakeGit:
    """Plays git and pip: answers from a script, records every call."""

    def __init__(self, root, *, dirty="", pull_rc=0, heads=("aaa", "bbb"), new_pyproject=None, pip_rc=0, check_rc=0):
        self.root, self.calls = root, []
        self.dirty, self.pull_rc, self.heads = dirty, pull_rc, list(heads)
        self.new_pyproject, self.pip_rc, self.check_rc = new_pyproject, pip_rc, check_rc

    def __call__(self, args, **kw):
        self.calls.append(args)
        out = SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[:2] == ["git", "status"]:
            out.stdout = self.dirty
        elif args[:2] == ["git", "rev-parse"]:
            out.stdout = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
        elif args[:2] == ["git", "pull"]:
            out.returncode = self.pull_rc
            out.stderr = "fatal: Not possible to fast-forward" if self.pull_rc else ""
            if not self.pull_rc and self.new_pyproject is not None:
                (self.root / "pyproject.toml").write_text(self.new_pyproject)
        elif args[:2] == ["git", "reset"]:
            (self.root / "pyproject.toml").write_text("old")
        elif args[:2] == ["git", "log"]:
            out.stdout = "one\ntwo"
        elif "pip" in args:
            out.returncode = self.pip_rc
            out.stderr = "ERROR: no matching distribution" if self.pip_rc else ""
        elif "-c" in args:
            out.returncode = self.check_rc
        return out


def repo(tmp_path):
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "pyproject.toml").write_text("old")
    return tmp_path


def test_update_refuses_hand_edited_files(tmp_path):
    g = FakeGit(repo(tmp_path), dirty=" M sorter/web.py\n")
    r = UP.update(runner=g, root=tmp_path)
    assert not r.ok and "edited by hand" in r.message
    assert not any(c[:2] == ["git", "pull"] for c in g.calls)


def test_update_already_current(tmp_path):
    g = FakeGit(repo(tmp_path), heads=("aaa",))
    assert UP.update(runner=g, root=tmp_path).message == "Already up to date."


def test_update_success_reinstalls_when_dependencies_change(tmp_path):
    g = FakeGit(repo(tmp_path), new_pyproject="new")
    r = UP.update(runner=g, root=tmp_path)
    assert r.ok and r.changed and "2 changes" in r.message
    assert any("pip" in c for c in g.calls)


def test_update_failure_goes_back_to_the_old_version(tmp_path):
    g = FakeGit(repo(tmp_path), new_pyproject="new", pip_rc=1)
    r = UP.update(runner=g, root=tmp_path)
    assert not r.ok and "Nothing changed" in r.message
    assert ["git", "reset", "--keep", "aaa"] in g.calls
    g = FakeGit(repo(tmp_path), check_rc=1)
    r = UP.update(runner=g, root=tmp_path)
    assert not r.ok and "would not start" in r.message


def test_update_pull_conflict_changes_nothing(tmp_path):
    g = FakeGit(repo(tmp_path), pull_rc=1)
    r = UP.update(runner=g, root=tmp_path)
    assert not r.ok and not r.changed and "nothing changed" in r.message


def test_not_a_clone(tmp_path):
    assert "not a git clone" in UP.update(runner=FakeGit(tmp_path), root=tmp_path).message


def test_runner_stop_for_update_keeps_reading_wanted(tmp_path, export_data):
    import threading
    from sorter.runner import Runner
    dbp, conn = lib(tmp_path, export_data)
    gate = threading.Event()

    def slow(c, pid, stages, lock=None):
        gate.wait(5)
        with c:
            c.execute("INSERT OR REPLACE INTO analysis (post_id, status) VALUES (?, 'done')", (pid,))
        return {"ok": True, "error": ""}
    r = Runner(dbp, PL.Stages(), threading.Lock(), understand=slow)
    r.start()
    time.sleep(0.1)
    r.stop(keep_wanted=True)
    gate.set()
    r.wait(5)
    assert r._wanted() is True  # the restarted sorter carries on reading


# -- shortcut ----------------------------------------------------------------------------------------------
def test_shortcut_powershell_and_startup_choice(tmp_path):
    calls = []

    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    desk, start = tmp_path / "Desktop", tmp_path / "Startup"
    made = SH.make(True, runner=run, platform="win32", python=r"C:\Py\python.exe", where=(desk, start))
    assert len(made) == 2 and "WScript.Shell" in calls[0][-1] and "-m sorter --open" in calls[0][-1]
    (start / SH.NAME).write_text("x")
    SH.make(False, runner=run, platform="win32", where=(desk, start))
    assert not (start / SH.NAME).exists()  # saying no turns start-with-Windows off again
    with pytest.raises(RuntimeError):
        SH.make(False, platform="linux")


def test_quotes_in_paths_are_safe():
    s = SH.script(Path("C:/Users/O'Brien/Desktop/x.lnk"), "C:/py/python.exe", Path("C:/s"))
    assert "O''Brien" in s


# -- command line ------------------------------------------------------------------------------------------
def test_cli_backup_and_restore_list(tmp_path, export_data, monkeypatch, capsys):
    from sorter.__main__ import main
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    lib(tmp_path, export_data)
    main(["backup"])
    assert "Backed up to" in capsys.readouterr().out
    main(["restore", "--list"])
    assert "by-hand" in capsys.readouterr().out


def test_tmdb_key_from_settings_or_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    assert ST.tmdb_key(tmp_path) == ""
    monkeypatch.setenv("TMDB_API_KEY", "env-key")
    assert ST.tmdb_key(tmp_path) == "env-key"
    c = app(tmp_path, monkeypatch)
    c.post("/settings/save", data={"price_input": "0.1", "price_output": "0.5", "price_search": "0.01",
                                   "tmdb_api_key": " abc ", "tmdb_region": "no"})
    assert ST.tmdb_key(tmp_path) == "abc" and ST.load(tmp_path)["tmdb_region"] == "NO"
    assert c.post("/settings/save", data={"price_input": "0.1", "price_output": "0.5", "price_search": "0.01",
                                          "tmdb_region": "Italy"}).status_code == 400


def test_progress_counts_only_posts_that_get_read(tmp_path):
    dbp, conn = lib(tmp_path)
    with conn:
        box = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Places', 'places', 'user')").lastrowid
        alone = conn.execute("INSERT INTO collections (name, source, leave_alone) VALUES ('Inspo', 'instagram', 1)").lastrowid
        ids = [conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, 'u', 1)", (f"p{i}",)).lastrowid
               for i in range(6)]
        conn.execute("INSERT INTO post_collections (post_id, collection_id) VALUES (?, ?), (?, ?)", (ids[0], box, ids[5], alone))
        conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'done'), (?, 'done'), (?, 'failed')", ids[:3])
        conn.execute("UPDATE posts SET gone = 1 WHERE id = ?", (ids[4],))
    p = STS.progress(conn)
    p.pop("flagged", None)  # Needs a look count, once that exists
    assert p == {"total": 4, "read": 2, "failed": 1, "in_box": 1, "to_sort": 1, "percent": 50.0}


def test_progress_bar_on_home_and_in_status_json(tmp_path, monkeypatch):
    c = app(tmp_path, monkeypatch)
    conn = D.connect(tmp_path / "library.db")
    with conn:
        conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES ('a', 'u', 1), ('b', 'u', 1)")
        conn.execute("INSERT INTO analysis (post_id, status) VALUES (1, 'done')")
    assert 'role="progressbar"' in c.get("/").text and "1 of 2 read (50.0%)" in c.get("/").text
    assert c.get("/understand/status").json()["progress"]["percent"] == 50.0
