"""With "Instagram login" off (the default) the sorter reads captions only: no download, no comments, no weekly
check, and nothing is spent before you press the button."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from sorter import config, db as D, fetch as F, pipeline as P, public_test as T, settings as ST, sync as S
from sorter.export_parser import ExportData, SavedPost
from sorter.extract import Extraction
from sorter.importer import import_export
from sorter.runner import Runner
from sorter.web import create_app
from tests.test_caption_first import PLACE, ids, stages


@pytest.fixture(autouse=True)
def login_off(monkeypatch, tmp_path):
    monkeypatch.delenv("SORTER_INSTAGRAM_LOGIN", raising=False)
    monkeypatch.setattr("sorter.config.data_dir", lambda: tmp_path)
    monkeypatch.setattr("sorter.sync.load_cookies", lambda: pytest.fail("the browser login was read"))


VAGUE = Extraction(suggested_type="places", fields={"city": "Rome"}, needs=["video"])


def lib(tmp_path):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, ExportData([SavedPost("AAA111", "u", "a", 3, caption="Kaffebar in Oslo", kind="reel"),
                                    SavedPost("BBB222", "u", "a", 2, caption="Wait for it", kind="reel"),
                                    SavedPost("CCC333", "u", "a", 1, kind="p")], []))
    return conn


def finish(r):
    end = time.time() + 10
    while r.status()["running"] and time.time() < end:
        time.sleep(0.02)
    assert not r.status()["running"]


def by_caption(tmp_path):
    st, seen = stages(tmp_path, [PLACE])
    st.extract = lambda req: (seen["requests"].append(req),
                              PLACE if "Kaffebar" in str(req["messages"]) else VAGUE)[1]
    return st, seen


def test_off_by_default_and_only_a_real_true_turns_it_on(tmp_path):
    assert ST.login_on(tmp_path) is False
    ST.save(tmp_path, instagram_login="yes")
    assert ST.login_on(tmp_path) is False
    ST.save(tmp_path, instagram_login=True)
    assert ST.login_on(tmp_path) is True


def test_the_run_reads_captions_and_never_downloads(tmp_path):
    conn = lib(tmp_path)
    st, seen = by_caption(tmp_path)
    r = Runner(tmp_path / "lib.db", st, threading.Lock())
    r.start()
    finish(r)
    assert len(seen["requests"]) == 2 and seen["fetch"] == [] and seen["comments"] == 0
    assert "1 posts done from the caption" in r.status()["message"] and "2 posts still need" in r.status()["message"]
    i = ids(conn)
    assert P.needs_instagram(conn) == [(i["BBB222"], ["video"]), (i["CCC333"], ["none"])]
    r.start()  # pressing it again pays for nothing twice
    finish(r)
    assert len(seen["requests"]) == 2 and seen["fetch"] == []


@pytest.mark.parametrize("switch", [D.set_leave_alone, D.set_hidden])
def test_leave_alone_and_hidden_posts_are_not_read_counted_or_listed(tmp_path, switch):
    conn = lib(tmp_path)
    i = ids(conn)
    box = D.create_box(conn, "Quiet ideas")
    for code in ("AAA111", "CCC333"):
        D.add_to_box(conn, i[code], box)
    switch(conn, box, True)
    st, seen = by_caption(tmp_path)
    assert P.caption_queue(conn) == [i["BBB222"]]
    P.caption_pass(conn, st, workers=1)
    assert len(seen["requests"]) == 1 and "Kaffebar" not in str(seen["requests"])
    assert P.needs_instagram(conn) == [(i["BBB222"], ["video"])]


def test_every_way_to_use_the_login_is_refused(tmp_path):
    conn = lib(tmp_path)
    for call in (lambda: F.fetch_post("AAA111", "u", tmp_path / "x"), lambda: F.fetch_comments("AAA111"),
                 lambda: F.fetch_photos("AAA111", tmp_path / "x")):
        with pytest.raises(F.LoginTrouble, match="is off"):
            call()
    res = S.run_sync(conn, tmp_path)
    assert res.status == "off" and res.requests == 0
    out = P.understand_post(conn, ids(conn)["AAA111"], P.Stages(media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t"))
    assert not out["ok"] and "is off" in out["error"]
    assert D.get_state(conn, "instagram_problem") is None and P.unread_count(conn) == 3  # nothing is marked failed


def test_the_test_without_a_login_still_works(tmp_path, monkeypatch):
    from tests.test_public_test import REEL, Ydl, posts_of, tools
    monkeypatch.setenv("SORTER_FETCH_GAP", "0")
    assert T.run(None, posts_of(1), ydl_factory=Ydl([REEL]), **tools()).looks[0].opened


def test_the_test_tells_reels_from_the_export(tmp_path):
    assert {p["shortcode"]: p["reel"] for p in T.pick(lib(tmp_path))} == \
        {"AAA111": True, "BBB222": True, "CCC333": False}


def test_a_run_wanted_before_the_switch_does_not_spend_at_start_up(tmp_path):
    lib(tmp_path)
    r = Runner(tmp_path / "lib.db", by_caption(tmp_path)[0], threading.Lock())
    r.state_path.write_text(json.dumps({"wanted": True}))
    assert r.resume_if_wanted() is False
    r.state_path.write_text(json.dumps({"wanted": True, "captions_only": True}))  # a captions run you started
    assert r.resume_if_wanted() is True
    finish(r)


# -- the pages ---------------------------------------------------------------------------------------------
def web(tmp_path):
    conn = lib(tmp_path)
    st, seen = by_caption(tmp_path)
    return conn, TestClient(create_app(tmp_path / "lib.db", stages=st, auto_understand=True),
                            base_url="http://127.0.0.1:8765"), seen


def test_home_shows_the_cost_before_anything_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    conn, c, seen = web(tmp_path)
    html = c.get("/").text
    assert "Read 2 captions (up to about $0.00)" in html and "Understand all</button>" not in html
    assert "Instagram login is off" in html and seen["requests"] == []
    c.post("/understand/all")
    end = time.time() + 10
    while c.get("/understand/status").json()["running"] and time.time() < end:
        time.sleep(0.05)
    assert len(seen["requests"]) == 2 and seen["fetch"] == []
    assert "2 posts still need Instagram" in c.get("/").text
    page = c.get("/needs-instagram").text
    assert "The video has to be watched or heard (1)" in page and "No caption in your export (1)" in page


def test_an_import_does_not_start_spending(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    monkeypatch.setattr("sorter.web.read_export", lambda p: ExportData([SavedPost("DDD444", "u", "a", 1,
                                                                                 caption="New")], []))
    conn, c, seen = web(tmp_path)
    r = c.post("/import", files={"export": ("e.zip", b"x")})
    assert "Nothing is being read yet" in r.text and seen["requests"] == []
    assert "Read 3 captions" in c.get("/").text


def test_home_asks_for_the_export_when_there_are_no_captions(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    conn, c, _ = web(tmp_path)
    with conn:
        conn.execute("DELETE FROM export_meta")
    assert "The sorter has no captions yet." in c.get("/").text


def test_the_settings_switch(tmp_path, monkeypatch):
    monkeypatch.setattr("sorter.pictures.fetch_all", lambda *a, **k: {"saved": 0, "tried": 0, "error": ""})
    _, c, seen = web(tmp_path)
    html = c.get("/settings").text
    assert "Turn it on" in html and "Check for new saves now" not in html
    c.post("/settings/instagram", data={"state": "on"})
    assert ST.login_on(tmp_path) and "Check for new saves now" in c.get("/settings").text
    assert "Understand all</button>" in c.get("/").text
    c.post("/settings/instagram", data={"state": "off"})
    assert not ST.login_on(tmp_path) and seen["fetch"] == []
