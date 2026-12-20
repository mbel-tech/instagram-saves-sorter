"""Review fixes: when the background reader stops, what it retries, Stop that sticks, safe site swap."""
import json
import os
import sqlite3
import threading
import time

import pytest

from sorter import db as D, extract as X, pipeline as P
from sorter.fetch import Fetched
from sorter.importer import import_export
from sorter.publish import site as S
from sorter.runner import Runner
from tests.test_runner import lib, ok, wait_idle


def test_claude_overload_credit_and_network_errors_are_fatal_for_the_run():
    class RateLimitError(Exception):
        pass

    class Boom:
        class messages:
            @staticmethod
            def create(**kw):
                raise RateLimitError("429 too many requests")
    with pytest.raises(X.ClaudeUnavailable):
        X.extract({}, client=Boom())

    class Credit:
        class messages:
            @staticmethod
            def create(**kw):
                class BadRequestError(Exception):
                    pass
                raise BadRequestError("Your credit balance is too low to access the Anthropic API")
    with pytest.raises(X.ClaudeUnavailable):
        X.extract({}, client=Credit())


def test_three_failures_in_a_row_of_any_kind_stop_the_run(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    for i in range(5):
        conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, 'u', 1)", (f"EXTRA{i}",))
    conn.commit()
    calls = []
    bad = lambda c, p, s: calls.append(p) or {"ok": False, "error": "Claude's answer was cut off."}
    s = P.run_batch(conn, P.Stages(), limit=None, understand=bad, log=lambda m: None)
    assert len(calls) == 3 and s["stopped"] == "repeated"


def test_empty_download_is_not_a_login_failure(tmp_path, export_data):
    from tests.test_pipeline import EX, stages
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    pid = conn.execute("SELECT id FROM posts WHERE shortcode='GHI789'").fetchone()[0]
    st = stages(tmp_path, EX)
    st.fetch = lambda code, url, dest: Fetched()
    out = P.understand_post(conn, pid, st)
    assert out["ok"] is False and out["fetch_failed"] is False


def test_runner_skips_posts_that_failed_before_unless_asked(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    gone = conn.execute("SELECT id FROM posts WHERE shortcode='GHI789'").fetchone()[0]
    conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'failed')", (gone,))
    conn.commit()
    seen = []
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=lambda c, p, s, lock=None: seen.append(p) or ok(c, p, s))
    r.start()
    wait_idle(r)
    assert gone not in seen and len(seen) == 2
    st = r.status()
    assert "All posts are read" in st["message"]
    assert P.unread_count(conn) == 0 and P.failed_count(conn) == 1
    r.start(retry_failed=True)
    wait_idle(r)
    assert seen[-1] == gone


def test_stop_forgets_the_run_at_once_and_says_so(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    gate = threading.Event()
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=lambda c, p, s, lock=None: gate.wait(5) and ok(c, p, s))
    r.start()
    time.sleep(0.05)
    r.stop()
    assert json.loads((tmp_path / "understand.json").read_text())["wanted"] is False
    assert "Stopping after this post" in r.status()["message"]
    gate.set()
    wait_idle(r)


def test_locked_library_fails_one_post_not_the_run(tmp_path, export_data):
    dbp, conn = lib(tmp_path, export_data)
    n = []

    def locked_once(c, p, s, lock=None):
        n.append(p)
        if len(n) == 1:
            raise sqlite3.OperationalError("database is locked")
        return ok(c, p, s)
    r = Runner(dbp, P.Stages(), threading.Lock(), understand=locked_once)
    r.start()
    wait_idle(r)
    assert r.status()["done"] == 2 and r.status()["failed"] == 1 and "All posts are read" in r.status()["message"]


def test_connect_waits_for_locks_and_uses_wal(tmp_path):
    conn = D.connect(tmp_path / "x.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000


def test_site_swap_retries_and_rolls_back_on_windows_lock(tmp_path, export_data, monkeypatch):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out)
    real = os.replace
    fails = {"n": 0}

    def flaky(a, b):
        if str(a).endswith("site") and fails["n"] < 2:
            fails["n"] += 1
            raise PermissionError("in use")
        return real(a, b)
    monkeypatch.setattr(S.os, "replace", flaky)
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    S.write_site(conn, tmp_path, out)  # two failures, then it works
    assert (out / "index.html").exists() and not (tmp_path / "site.old").exists()

    def always(a, b):
        if str(a).endswith("site.tmp"):
            raise PermissionError("in use")
        return real(a, b)
    monkeypatch.setattr(S.os, "replace", always)
    with pytest.raises(ValueError, match="Close any window"):
        S.write_site(conn, tmp_path, out)
    assert (out / "index.html").exists()  # the old site is put back


def test_home_shows_failed_separately_with_retry(tmp_path, export_data, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    dbp, conn = lib(tmp_path, export_data)
    gone = conn.execute("SELECT id FROM posts WHERE shortcode='GHI789'").fetchone()[0]
    conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'failed')", (gone,))
    conn.commit()
    c = TestClient(create_app(dbp, auto_understand=False), base_url="http://127.0.0.1:8765")
    home = c.get("/").text
    assert "2 posts not read yet" in home and "1 could not be read" in home and "Retry failed" in home
    st = c.get("/understand/status").json()
    assert st["left"] == 2 and st["failed_total"] == 1
    monkeypatch.setattr("sorter.pipeline.understand_post", ok)
    assert c.post("/understand/retry-failed", follow_redirects=False).status_code == 303
    for _ in range(250):
        if not c.get("/understand/status").json()["running"]:
            break
        time.sleep(0.02)
    assert c.get("/understand/status").json()["failed_total"] == 0


def test_ics_escapes_lone_carriage_returns():
    import subprocess
    js = ("import {toIcs} from './sorter/dashboard/logic.js';"
          "const s = toIcs({title:'a\\rX-EVIL:1', start:'2027-01-03', end:null, place:'', city:''}, 'x');"
          "process.stdout.write(JSON.stringify(s))")
    out = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, check=True).stdout
    import re
    assert re.search(r"\r(?!\n)", json.loads(out)) is None  # a lone CR would start a new calendar line
