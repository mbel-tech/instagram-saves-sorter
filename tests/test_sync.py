import json

import pytest

from sorter import db as D
from sorter import sync as S


def media(code, user="ana", cids=None, kind="clips"):
    m = {"code": code, "user": {"username": user}, "product_type": kind, "media_type": 2 if kind == "clips" else 1}
    if cids is not None:
        m["saved_collection_ids"] = cids
    return {"media": m}


class Fake:
    """Answers GETs from a script of (path-prefix, status, body, location)."""
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, headers, method="GET"):
        self.calls.append((method, url, headers))
        for i, (prefix, status, body, loc) in enumerate(self.answers):
            if prefix in url:
                self.answers.pop(i)
                return status, loc, body if isinstance(body, bytes) else json.dumps(body).encode()
        raise AssertionError(f"unexpected request {url}")


def page(items, more=False, next_id=None):
    return {"status": "ok", "items": items, "more_available": more, "next_max_id": next_id}


def ok(prefix, body):
    return (prefix, 200, body, "")


@pytest.fixture
def conn(tmp_path):
    return D.connect(tmp_path / "library.db")


def client(fake, sleeps=None):
    return S.Client(fake, csrftoken="tok", sleep=(sleeps.append if sleeps is not None else lambda s: None),
                    rand=lambda a, b: a)


def known_codes(conn, *codes):
    for c in codes:
        conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES (?,?,?,?,?)",
                     (c, f"https://www.instagram.com/p/{c}/", "x", 1, 1))
    conn.commit()


def test_reads_only_the_saved_feed_and_stops_at_first_page_that_is_all_known(conn, tmp_path):
    known_codes(conn, "OLD1", "OLD2")
    fake = Fake([ok("max_id=p2", page([media("OLD1", cids=[]), media("OLD2", cids=[])], more=True, next_id="p3")),
                 ok("feed/saved/posts", page([media("NEW1", cids=[]), media("NEW2", cids=[], kind="feed")],
                                             more=True, next_id="p2"))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "ok" and r.new_posts == 2 and r.pages == 2
    assert len(fake.calls) == 2  # 2 feed pages; never page 3
    assert all("feed/saved/posts" in u for _, u, _ in fake.calls)  # no collections list, no collection feeds
    assert conn.execute("SELECT url FROM posts WHERE shortcode='NEW1'").fetchone()[0] == \
        "https://www.instagram.com/reel/NEW1/"
    assert conn.execute("SELECT url FROM posts WHERE shortcode='NEW2'").fetchone()[0] == \
        "https://www.instagram.com/p/NEW2/"


def _box(conn, name, *codes, leave_alone=False):
    from sorter import importer as I
    from sorter.export_parser import CollectionEntry, ExportData, SavedPost
    I.import_export(conn, ExportData([], [CollectionEntry(name, None, [SavedPost(c, f"https://www.instagram.com/p/{c}/",
                                                                                 "x", 1) for c in codes])]))
    if leave_alone:
        conn.execute("UPDATE collections SET leave_alone = 1 WHERE name = ?", (name,))
        conn.commit()


def _in_boxes(conn, code):
    return {r[0] for r in conn.execute(
        "SELECT c.name FROM post_collections pc JOIN collections c ON c.id = pc.collection_id "
        "JOIN posts p ON p.id = pc.post_id WHERE p.shortcode = ?", (code,))}


def test_learns_which_collection_id_is_which_box_from_posts_you_have(conn, tmp_path):
    """The feed gives collection ids, not names. Posts you already have tell which id is which box."""
    _box(conn, "Milanazione", "OLDM")
    _box(conn, "Altri posti", "OLDA", "OLDBOTH")
    _box(conn, "Milanazione", "OLDBOTH")
    fake = Fake([ok("feed/saved/posts", page([media("NEW1", cids=["12"]), media("NEW2", cids=["11", "12"]),
                                              media("NEW3", cids=[]), media("OLDM", cids=["12"]),
                                              media("OLDBOTH", cids=["11", "12"])]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "ok" and r.new_posts == 3 and len(fake.calls) == 1
    assert _in_boxes(conn, "NEW1") == {"Milanazione"}
    assert _in_boxes(conn, "NEW2") == {"Milanazione", "Altri posti"}
    assert _in_boxes(conn, "NEW3") == set()  # To sort
    assert S.load_state(tmp_path)["ids"] == {"12": "Milanazione", "11": "Altri posti"}


def test_a_save_in_a_collection_it_cant_name_yet_waits(conn, tmp_path):
    """It could be a Leave alone or hidden box: it must never land in To sort, where the AI would read it."""
    fake = Fake([ok("feed/saved/posts", page([media("FREE", cids=[]), media("SECRET", cids=["99"]),
                                              media("UNSAID")]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "ok" and r.new_posts == 1
    assert {row[0] for row in conn.execute("SELECT shortcode FROM posts")} == {"FREE"}
    assert "2 new saves are in an Instagram collection the sorter can't name yet" in r.message
    assert set(S.load_state(tmp_path)["held"]) == {"SECRET", "UNSAID"}


def test_a_waiting_save_comes_in_once_its_box_is_learned(conn, tmp_path):
    _box(conn, "Poster inspo", "OLDK", leave_alone=True)
    S.run_sync(conn, tmp_path, client=client(Fake([ok("feed/saved/posts", page([media("NEWK", cids=["77"])]))])))
    assert conn.execute("SELECT 1 FROM posts WHERE shortcode='NEWK'").fetchone() is None
    # next week the feed shows an old Poster inspo post with the same id: now the sorter knows id 77
    fake = Fake([ok("feed/saved/posts", page([media("OLDK", cids=["77"])]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.new_posts == 1 and _in_boxes(conn, "NEWK") == {"Poster inspo"}  # its own box, never To sort
    assert S.load_state(tmp_path)["held"] == {}


def test_waiting_saves_count_as_known_so_the_check_stops(conn, tmp_path):
    S.run_sync(conn, tmp_path, client=client(Fake([ok("feed/saved/posts", page([media("X", cids=["99"])]))])))
    fake = Fake([ok("feed/saved/posts", page([media("X", cids=["99"])], more=True, next_id="p2"))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert len(fake.calls) == 1 and r.new_posts == 0


def test_an_unclear_id_is_not_guessed(conn, tmp_path):
    _box(conn, "Altri posti", "OLDBOTH")
    _box(conn, "Milanazione", "OLDBOTH")
    fake = Fake([ok("feed/saved/posts", page([media("NEW", cids=["11"]), media("OLDBOTH", cids=["11", "12"])]))])
    S.run_sync(conn, tmp_path, client=client(fake))
    assert S.load_state(tmp_path)["ids"] == {} and "NEW" in S.load_state(tmp_path)["held"]


def test_only_get_requests_with_browser_headers(conn, tmp_path):
    fake = Fake([ok("feed/saved/posts", page([media("A1", cids=[])]))])
    S.run_sync(conn, tmp_path, client=client(fake))
    assert {m for m, _, _ in fake.calls} == {"GET"}
    h = fake.calls[0][2]
    assert h["X-IG-App-ID"] == S.APP_ID and h["X-CSRFToken"] == "tok"
    assert all(u.startswith("https://www.instagram.com/api/v1/") for _, u, _ in fake.calls)


def test_transport_refuses_anything_but_get():
    t = S.urllib_transport(cookiejar=None, opener=object())
    with pytest.raises(AssertionError):
        t("https://www.instagram.com/api/v1/x", {}, method="POST")


def test_hard_cap_of_five_pages(conn, tmp_path):
    answers = []
    for i in range(8):
        answers.append(ok("feed/saved/posts", page([media(f"N{i}a", cids=[]), media(f"N{i}b", cids=[])],
                                                   more=True, next_id=f"p{i + 1}")))
    fake = Fake(answers)
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.pages == S.MAX_PAGES == 5 and r.new_posts == 10 and len(fake.calls) == 5


def test_waits_between_requests(conn, tmp_path):
    sleeps = []
    fake = Fake([ok("max_id=p2", page([media("A2", cids=[])])),
                 ok("feed/saved/posts", page([media("A1", cids=[])], more=True, next_id="p2"))])
    S.run_sync(conn, tmp_path, client=client(fake, sleeps))
    assert sleeps == [S.GAP[0]]  # one gap between two requests, none before the first


@pytest.mark.parametrize("answer", [
    ("feed/saved/posts", 429, {"status": "fail"}, ""),
    ("feed/saved/posts", 401, {"status": "fail"}, ""),
    ("feed/saved/posts", 403, {"status": "fail"}, ""),
    ("feed/saved/posts", 302, b"", "https://www.instagram.com/accounts/login/?next=/"),
    ("feed/saved/posts", 302, b"", "https://www.instagram.com/challenge/?next=/"),
    ("feed/saved/posts", 400, {"message": "checkpoint_required", "status": "fail"}, ""),
    ("feed/saved/posts", 200, {"message": "challenge_required", "status": "fail"}, ""),
    ("feed/saved/posts", 200, b"<html><head><title>Login \xe2\x80\xa2 Instagram</title></head></html>", ""),
    ("feed/saved/posts", 200, {"items": "weird", "status": "ok"}, ""),
])
def test_any_sign_of_trouble_pauses_and_stays_paused(conn, tmp_path, answer):
    fake = Fake([answer])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "paused" and "Firefox" in r.message
    assert S.load_state(tmp_path)["paused"] is True
    # next week: no request at all until you press Resume
    fake2 = Fake([])
    r2 = S.run_sync(conn, tmp_path, client=client(fake2))
    assert r2.status == "paused" and fake2.calls == []
    S.resume(tmp_path)
    assert S.load_state(tmp_path)["paused"] is False


def test_trouble_on_a_later_page_keeps_what_was_read_before(conn, tmp_path):
    fake = Fake([("max_id=p2", 429, {"status": "fail"}, ""),
                 ok("feed/saved/posts", page([media("NEW1", cids=[])], more=True, next_id="p2"))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "paused" and r.new_posts == 1


def test_network_error_is_not_a_pause(conn, tmp_path):
    def broken(url, headers, method="GET"):
        raise OSError("no internet")
    r = S.run_sync(conn, tmp_path, client=client(broken))
    assert r.status == "error" and not S.load_state(tmp_path)["paused"]


def test_request_budget_is_never_exceeded(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "MAX_REQUESTS", 3)
    answers = [ok("feed/saved/posts", page([media(f"N{i}", cids=[])], more=True, next_id=f"p{i + 1}"))
               for i in range(5)]
    fake = Fake(answers)
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert len(fake.calls) == 3
    assert r.status == "ok" and "early" in r.message


def test_bad_shortcodes_are_skipped(conn, tmp_path):
    fake = Fake([ok("feed/saved/posts", page([media("../etc", cids=[]), {"media": {}}, media("GOOD", cids=[])]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.new_posts == 1


def test_runs_are_logged(conn, tmp_path):
    fake = Fake([ok("feed/saved/posts", page([media("A1", cids=[])]))])
    S.run_sync(conn, tmp_path, client=client(fake))
    last = S.last_run(conn)
    assert last["status"] == "ok" and last["new_posts"] == 1 and last["finished_at"]


def test_one_sync_at_a_time(conn, tmp_path):
    (tmp_path / "sync.lock").write_text("x")
    r = S.run_sync(conn, tmp_path, client=client(Fake([])))
    assert r.status == "busy"


# -- review fixes ------------------------------------------------------------------------------------------
def test_items_that_no_longer_parse_pause_instead_of_no_new_saves(conn, tmp_path):
    fake = Fake([ok("feed/saved/posts", page([{"post": {"code": "NEW1"}}, {"post": {"code": "NEW2"}}]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "paused" and S.load_state(tmp_path)["paused"]


def test_unexpected_exception_pauses_and_finishes_the_log_row(conn, tmp_path):
    bad = {"media": {"code": "NEW1", "user": "not-a-dict", "product_type": "clips"}}
    fake = Fake([ok("feed/saved/posts", page([bad]))])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "paused"
    assert S.last_run(conn)["status"] == "paused" and S.last_run(conn)["finished_at"]


def test_incomplete_read_is_an_error_not_a_crash(conn, tmp_path):
    import http.client

    def broken(url, headers, method="GET"):
        raise http.client.IncompleteRead(b"")
    r = S.run_sync(conn, tmp_path, client=client(broken))
    assert r.status == "error" and S.last_run(conn)["status"] == "error"


def test_unreadable_pause_state_counts_as_paused(tmp_path):
    (tmp_path / "sync.json").write_text("{not json", encoding="utf-8")
    assert S.load_state(tmp_path)["paused"] is True
    assert S.load_state(tmp_path / "nowhere")["paused"] is False


def test_old_state_file_without_held_list_still_works(conn, tmp_path):
    (tmp_path / "sync.json").write_text(json.dumps({"paused": False, "message": "", "counts": {"11": 5}}))
    r = S.run_sync(conn, tmp_path, client=client(Fake([ok("feed/saved/posts", page([media("A1", cids=[])]))])))
    assert r.status == "ok" and S.load_state(tmp_path)["held"] == {}


@pytest.mark.parametrize("answer, words", [
    (("feed/saved/posts", 404, b"<html><title>Page not found</title></html>", ""), "error 404"),
    (("feed/saved/posts", 500, b"<html><title>Error</title></html>", ""), "problem on its side"),
    (("feed/saved/posts", 200, b"<!DOCTYPE html><html><title>Instagram</title></html>", ""), 'page title "Instagram"'),
])
def test_a_web_page_that_is_not_a_login_page_says_what_it_was(conn, tmp_path, answer, words):
    """Logged in, but Instagram sent a web page: the message names the step and what came back, not a login."""
    fake = Fake([answer])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert r.status == "paused" and S.load_state(tmp_path)["paused"] is True
    assert words in r.message and "your saved feed" in r.message
    assert "login page" not in r.message and "Firefox" not in r.message and "not about your login" in r.message
    assert len(fake.calls) == 1  # stopped at once: no retry


def test_a_login_page_still_asks_to_log_in(conn, tmp_path):
    fake = Fake([("feed/saved/posts", 200, b"<html><title>Accedi \xe2\x80\xa2 Instagram</title></html>", "")])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert "login page" in r.message and "your saved feed" in r.message and "Firefox" in r.message


def test_a_web_page_for_a_post_does_not_mark_it_gone():
    """The photo reader marks a post gone on 404 words; an unknown web page must stay a login-type stop."""
    from sorter import fetch as F
    msg = str(S._web_page(404, "/api/v1/media/1/info/", "text/html", b"<title>x</title>")).lower()
    assert not any(t in msg for t in F.GONE)


def test_the_weekly_check_writes_to_the_log(conn, tmp_path, caplog):
    import logging
    from sorter.log import LOG
    LOG.propagate = True
    try:
        fake = Fake([("feed/saved/posts", 200, b"<html><title>Instagram</title></html>", "")])
        with caplog.at_level(logging.INFO, logger="sorter"):
            S.run_sync(conn, tmp_path, client=client(fake))
    finally:
        LOG.propagate = False
    text = caplog.text
    assert "/api/v1/feed/saved/posts/" in text and "status 200" in text and "weekly check: paused" in text


def test_you_can_teach_a_collection_by_pasting_its_address(conn, tmp_path):
    _box(conn, "Altri posti", "OLDA")
    msg = S.teach(conn, tmp_path, "https://www.instagram.com/the.blonde.thoreau/saved/altri-posti/18037490605750450/")
    assert "Altri posti is collection 18037490605750450" in msg
    assert S.load_state(tmp_path)["ids"] == {"18037490605750450": "Altri posti"}
    r = S.run_sync(conn, tmp_path, client=client(Fake([ok("feed/saved/posts",
                                                             page([media("NEW", cids=["18037490605750450"])]))])))
    assert r.new_posts == 1 and _in_boxes(conn, "NEW") == {"Altri posti"}


def test_teaching_a_wrong_address_changes_nothing(conn, tmp_path):
    _box(conn, "Altri posti", "OLDA")
    assert "isn't a collection address" in S.teach(conn, tmp_path, "https://www.instagram.com/p/ABC/")
    assert "No box matches" in S.teach(conn, tmp_path, "https://www.instagram.com/u/saved/nope/123456/")
    assert S.load_state(tmp_path)["ids"] == {}


def test_teaching_keeps_a_pause(conn, tmp_path):
    _box(conn, "Altri posti", "OLDA")
    S._save_state(tmp_path, True, "Paused: x")
    S.teach(conn, tmp_path, "https://www.instagram.com/u/saved/altri-posti/123456/")
    assert S.load_state(tmp_path)["paused"] is True
