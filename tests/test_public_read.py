"""Opening the posts captions can't settle without any login: the login is never read, Leave alone and hidden boxes
are never opened, the pace is slower than with the login, and it stops at the first refusal. Never live Instagram."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from sorter import db as D, fetch as F, pipeline as P, public_read as PB, settings as ST
from sorter.export_parser import ExportData, SavedPost
from sorter.extract import Extraction
from sorter.importer import import_export
from sorter.runner import Runner
from sorter.web import create_app
from tests.test_caption_first import PLACE, ids
from tests.test_public_test import PHOTOS, REEL, Ydl, tools

CLOSED = Exception("ERROR: [Instagram] X: Instagram sent an empty media response.")
REFUSED = Exception("HTTP Error 429: Too Many Requests")


@pytest.fixture(autouse=True)
def no_login_no_gap(monkeypatch, tmp_path):
    monkeypatch.delenv("SORTER_INSTAGRAM_LOGIN", raising=False)
    monkeypatch.setenv("SORTER_FETCH_GAP", "0")
    monkeypatch.setenv("SORTER_COOKIES", "/somewhere/cookies.txt")
    monkeypatch.setattr("sorter.public_read.gap_s", lambda: 0.0)
    monkeypatch.setattr("sorter.config.data_dir", lambda: tmp_path)
    monkeypatch.setattr("sorter.sync.load_cookies", lambda: pytest.fail("the browser login was read"))


def lib(tmp_path, n=3):
    """n posts P0 (newest) .. whose captions were read and were not enough."""
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, ExportData([SavedPost(f"P{i}", f"https://www.instagram.com/p/P{i}/", "a", 100 - i,
                                              caption="Wait for it", kind="reel") for i in range(n)], []))
    P._ensure_caption_reads(conn)
    with conn:
        conn.executemany("INSERT INTO caption_reads VALUES (?, 'video', 0)", [(i,) for i in ids(conn).values()])
    return conn


def runner(tmp_path, answers, extract=None):
    t, seen = tools(), []

    def ask(req):
        seen.append(str(req["messages"]))
        return extract or PLACE
    st = P.Stages(fetch=lambda *a, **k: pytest.fail("the login reader was used"), extract=ask,
                  fetch_comments=lambda c: pytest.fail("the login was used for comments"),
                  transcribe=t["transcribe"], keyframes=t["keyframes"], ocr=t["ocr"],
                  media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t")
    r = Runner(tmp_path / "lib.db", st, threading.Lock())
    y = Ydl(answers)
    r._reader = PB.PublicReader(ydl_factory=y, download=t["download"])
    return r, y, seen


def finish(r):
    end = time.time() + 20
    while r.status()["running"] and time.time() < end:
        time.sleep(0.02)
    assert not r.status()["running"]


def go(r, **kw):
    assert r.start(public=True, **kw)
    finish(r)
    return r.status()


def status(conn):
    return dict(conn.execute("SELECT p.shortcode, a.status FROM analysis a JOIN posts p ON p.id = a.post_id"))


def test_speech_text_and_comments_reach_claude_without_a_login(tmp_path):
    conn = lib(tmp_path, 2)
    r, y, seen = runner(tmp_path, [REEL, PHOTOS])
    st = go(r)
    assert status(conn) == {"P0": "done", "P1": "done"} and st["done"] == 2 and st["failed"] == 0
    assert "hello" in seen[0] and "200 g flour" in seen[0] and "where?" in seen[0]
    assert not {"cookiefile", "cookiesfrombrowser", "username"} & set(y.opts)
    assert "opened without a login are read" in st["message"]
    assert PB.queue(conn) == [] and not ST.login_on(tmp_path)


def test_a_post_that_wont_say_is_not_looked_up_again_for_comments(tmp_path):
    lib(tmp_path, 1)
    quiet = dict(REEL, comments=[])
    r, y, _ = runner(tmp_path, [quiet], extract=Extraction(suggested_type="places", named_in_post=False))
    assert go(r)["done"] == 1 and len(y.asked) == 1


@pytest.mark.parametrize("switch", [D.set_leave_alone, D.set_hidden])
def test_leave_alone_and_hidden_posts_are_never_opened(tmp_path, switch):
    conn = lib(tmp_path)
    i, quiet, other = ids(conn), D.create_box(conn, "Quiet ideas"), D.create_box(conn, "Lamps")
    D.add_to_box(conn, i["P0"], quiet)
    D.add_to_box(conn, i["P1"], quiet)
    D.add_to_box(conn, i["P1"], other)  # in another box too: still not opened
    switch(conn, quiet, True)
    r, y, seen = runner(tmp_path, [REEL])
    go(r)
    assert y.asked == ["https://www.instagram.com/p/P2/"] and len(seen) == 1


def test_a_box_set_to_leave_alone_during_the_run_is_left_alone(tmp_path):
    conn = lib(tmp_path)
    i, box = ids(conn), D.create_box(conn, "Quiet ideas")
    D.add_to_box(conn, i["P1"], box)
    r, y, _ = runner(tmp_path, [REEL, REEL])
    real = y.extract_info

    def first_then_switch(url, **kw):
        if not y.asked:
            c = D.connect(tmp_path / "lib.db")
            D.set_leave_alone(c, box, True)
            c.close()
        return real(url, **kw)
    y.extract_info = first_then_switch
    go(r)
    assert y.asked == ["https://www.instagram.com/p/P0/", "https://www.instagram.com/p/P2/"]


def test_the_first_refusal_stops_the_run_and_keeps_what_was_read(tmp_path):
    conn = lib(tmp_path)
    r, y, _ = runner(tmp_path, [REEL, REFUSED, REEL])
    st = go(r)
    assert len(y.asked) == 2 and "Instagram refused" in st["message"] and F.cooldown()[0] > 23 * 3600
    assert status(conn) == {"P0": "done"}  # the refused post is not marked as failed
    r2, y2, _ = runner(tmp_path, [REEL])   # pressed again too early: nothing is asked
    assert "until" in go(r2)["message"] and y2.asked == []


def test_a_refused_file_download_stops_too(tmp_path):
    lib(tmp_path, 2)
    r, y, _ = runner(tmp_path, [REEL, REEL])

    def refuse(url, out):
        raise OSError("HTTP Error 429: Too Many Requests")
    r._reader._download = refuse
    assert "Instagram refused" in go(r)["message"] and len(y.asked) == 1


def test_a_closed_post_is_kept_and_not_tried_again_unless_you_ask(tmp_path):
    conn = lib(tmp_path)
    r, y, _ = runner(tmp_path, [CLOSED, REEL, REEL])
    st = go(r)
    assert (st["done"], st["failed"]) == (2, 1) and status(conn)["P0"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE gone = 1 OR empty_at IS NOT NULL").fetchone()[0] == 0
    assert PB.queue(conn) == [] and len(PB.queue(conn, retry_failed=True)) == 1
    r2, y2, _ = runner(tmp_path, [REEL])
    assert go(r2, retry_failed=True)["done"] == 1


def test_a_post_with_no_file_is_not_filed_from_the_caption(tmp_path):
    conn = lib(tmp_path, 1)
    r, _, seen = runner(tmp_path, [{"description": "Wait for it", "formats": []}])
    go(r)
    assert status(conn) == {"P0": "failed"} and seen == []


def test_many_closed_in_a_row_pause_the_run_and_stay_unread(tmp_path):
    conn = lib(tmp_path, 10)
    r, y, _ = runner(tmp_path, [REEL] + [CLOSED] * 9)
    st = go(r)
    assert len(y.asked) == 7 and "6 posts in a row" in st["message"]
    assert status(conn) == {"P0": "done"} and len(PB.queue(conn)) == 9


# -- pace --------------------------------------------------------------------------------------------------
def test_the_limits_are_lower_than_with_the_login(monkeypatch):
    assert F.public_limits() == (100, 1000) and F.usual_limits() == (180, 2500)
    monkeypatch.setenv("SORTER_HOURLY_REQUESTS", "60")
    assert F.public_limits() == (60, 1000)
    monkeypatch.delenv("SORTER_HOURLY_REQUESTS")
    F.BUDGET.add(98)
    assert F.BUDGET.wait_seconds(F.public_limits()) > 0 and F.BUDGET.wait_seconds() == 0


def test_posts_are_spread_evenly(monkeypatch, tmp_path):
    monkeypatch.setattr("sorter.public_read.gap_s", lambda: 108.0)
    now = [1000.0]
    rd = PB.PublicReader(ydl_factory=Ydl([REEL]), download=tools()["download"], clock=lambda: now[0])
    assert rd.rest() == 0
    rd.fetch("P0", "u", tmp_path / "w")
    assert 108 <= rd.rest() <= 135
    now[0] += 136
    assert rd.rest() == 0


def test_the_time_shown_includes_the_daily_limit(monkeypatch):
    monkeypatch.setattr("sorter.public_read.gap_s", lambda: 108.0)
    assert PB.time_text(1200) == "about 3 days" and PB.time_text(100) == "about 3 hours"
    assert PB.time_text(3) == "less than an hour"


def test_a_login_that_turns_up_stops_everything(tmp_path):
    class C:
        name = "sessionid"
    lib(tmp_path, 1)
    r, y, _ = runner(tmp_path, [REEL])
    y.cookiejar = [C()]
    assert "must not use one" in go(r)["message"] and y.asked == []


# -- restart and pages -------------------------------------------------------------------------------------
def test_a_run_you_started_carries_on_after_a_restart_without_the_login(tmp_path):
    conn = lib(tmp_path, 1)
    r, y, _ = runner(tmp_path, [REEL])
    r.state_path.write_text(json.dumps({"wanted": True, "public": True}))
    assert r.resume_if_wanted()
    finish(r)
    assert status(conn) == {"P0": "done"} and not json.loads(r.state_path.read_text())["wanted"]


def test_home_shows_count_cost_and_time_and_opens_nothing_by_itself(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    started = []
    monkeypatch.setattr("sorter.runner.Runner.start", lambda self, **kw: started.append(kw))
    conn = lib(tmp_path)
    P._record(conn, ids(conn)["P0"], status="failed", error="x")
    c = TestClient(create_app(tmp_path / "lib.db", auto_understand=True), base_url="http://127.0.0.1:8765")
    html = c.get("/").text
    assert "Open 2 posts without your login (up to about $0.00)" in html and "Also try the 1 that" in html
    assert started == []
    c.post("/understand/public")
    c.post("/understand/public", data={"retry": "1"})
    assert started == [{"retry_failed": False, "public": True}, {"retry_failed": True, "public": True}]


def test_home_says_when_instagram_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    lib(tmp_path)
    F.start_cooldown("HTTP Error 429")
    c = TestClient(create_app(tmp_path / "lib.db"), base_url="http://127.0.0.1:8765")
    assert "Instagram refused a request" in c.get("/").text


def test_home_says_when_nothing_is_running(tmp_path, monkeypatch):
    """After a restart the last message is gone, and a still progress bar alone looks like a stuck run."""
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    conn = lib(tmp_path)
    c = TestClient(create_app(tmp_path / "lib.db"), base_url="http://127.0.0.1:8765")
    assert "Nothing is being read right now" in c.get("/").text
    for pid in ids(conn).values():
        P._record(conn, pid, status="done")
    assert "Nothing is being read right now" not in c.get("/").text
