"""Caption first, comments only when needed, photo posts straight to the photo reader, request budget,
read order, and Claude's spending limit."""
import pytest

from sorter import db as D, extract as X, fetch as F, pipeline as P
from sorter.export_parser import ExportData, SavedPost
from sorter.extract import Extraction
from sorter.fetch import Fetched
from sorter.importer import import_export


def lib(tmp_path, *posts):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, ExportData(list(posts), []))
    return conn


def ids(conn):
    return {r[1]: r[0] for r in conn.execute("SELECT id, shortcode FROM posts")}


def stages(tmp_path, answers, *, fetch=None, comments=None, seen=None):
    seen = seen if seen is not None else {"requests": [], "fetch": [], "comments": 0}

    def extract_fn(req):
        seen["requests"].append(req)
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(a, Exception):
            raise a
        return a

    def fetch_fn(code, url, dest, **kw):
        seen["fetch"].append((code, kw))
        dest.mkdir(parents=True, exist_ok=True)
        return Fetched(caption="from instagram", comments=[] if not kw.get("comments") else (comments or []))

    def fetch_comments(code):
        seen["comments"] += 1
        return comments or []

    return P.Stages(fetch=fetch or fetch_fn, transcribe=lambda v: "", keyframes=lambda v: [],
                    ocr=lambda ims: "", extract=extract_fn, fetch_comments=fetch_comments,
                    media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t"), seen


PLACE = Extraction(suggested_type="places", summary="A café.", tags="cafe, oslo",
                   fields={"name": "Kaffebar", "city": "Oslo"})


def test_caption_alone_files_the_post_without_instagram(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "cafe", 1, caption="Kaffebar in Oslo, best cardamom bun",
                                   hashtags="oslo", kind="reel"))
    st, seen = stages(tmp_path, [PLACE])
    r = P.caption_pass(conn, st, workers=2)
    assert r["settled"] == 1 and seen["fetch"] == []
    req = seen["requests"][0]
    assert "needs" in req["output_config"]["format"]["schema"]["properties"]
    assert "<hashtags>oslo</hashtags>" in req["messages"][0]["content"][-1]["text"]
    pid = ids(conn)["AAA111"]
    assert conn.execute("SELECT status FROM analysis WHERE post_id=?", (pid,)).fetchone()[0] == "done"
    assert P.batch_queue(conn) == [] and P.caption_queue(conn) == []


def test_caption_that_needs_more_goes_to_the_full_read(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1, caption="Wait for it 🤯", kind="reel"),
               SavedPost("BBB222", "u", "a", 2, caption="Guess where", kind="p"))
    vague = Extraction(suggested_type="places", fields={"city": "Rome"})  # no name: code won't settle it
    hidden = Extraction(suggested_type="places", fields={"name": "x"}, named_in_post=False)
    st, seen = stages(tmp_path, [vague, hidden])
    P.caption_pass(conn, st, workers=1)
    assert sorted(P.batch_queue(conn)) == sorted(ids(conn).values())
    n = ids(conn)  # newest save (BBB222, a photo link) is read first
    assert P.caption_needs(conn, n["BBB222"]) == ["photos"]
    assert P.caption_needs(conn, n["AAA111"]) == ["comments"]


def test_comments_only_when_asked_or_when_the_post_wont_say(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1, kind="reel"))
    pid = ids(conn)["AAA111"]
    hidden = Extraction(suggested_type="places", fields={}, named_in_post=False,
                        comment_answers=[{"answer": "Kaffebar", "comment_ids": ["1", "2"]}])
    st, seen = stages(tmp_path, [hidden, hidden], comments=[{"id": "1", "text": "Kaffebar"},
                                                             {"id": "2", "text": "kaffebar!"}])
    assert P.understand_post(conn, pid, st)["ok"]
    assert seen["fetch"][0][1] == {"kind": "reel", "comments": False}  # no comments up front
    assert seen["comments"] == 1 and len(seen["requests"]) == 2  # asked once, then Claude again


def test_named_post_never_asks_for_comments(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1))
    st, seen = stages(tmp_path, [PLACE])
    assert P.understand_post(conn, ids(conn)["AAA111"], st)["ok"]
    assert seen["comments"] == 0 and len(seen["requests"]) == 1


def test_photo_link_goes_straight_to_the_photo_reader(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(F, "wait_turn", lambda: None)
    monkeypatch.setattr(F, "fetch_photos", lambda code, dest, **kw: called.append(kw) or Fetched(caption="x"))
    monkeypatch.setattr(F, "need", lambda m, extra="ai": pytest.fail("yt-dlp must not be loaded"))
    got = F.fetch_post("BBB222", "u", tmp_path, kind="p", comments=False)
    assert got.caption == "x" and called == [{"comments": False}]


def test_photo_reader_push_back_does_not_fall_through_to_ytdlp(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "wait_turn", lambda: None)

    def blocked(code, dest, **kw):
        raise F.LoginTrouble("Instagram said 429")
    monkeypatch.setattr(F, "fetch_photos", blocked)
    monkeypatch.setattr(F, "need", lambda m, extra="ai": pytest.fail("no yt-dlp after a push-back"))
    with pytest.raises(F.LoginTrouble):
        F.fetch_post("BBB222", "u", tmp_path, kind="p")


def test_request_budget_rests_when_the_hour_is_spent(monkeypatch):
    now = [1000.0]
    b = F.RequestBudget(clock=lambda: now[0])
    monkeypatch.setenv("SORTER_HOURLY_REQUESTS", "10")
    b.add(7)
    assert b.wait_seconds() == 0
    b.add(1)
    assert 3599 <= b.wait_seconds() <= 3600
    now[0] += 3600
    assert b.wait_seconds() == 0


def test_spending_limit_pauses_at_once_and_leaves_posts_unread(tmp_path):
    class Boom(Exception):
        pass

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                raise Boom("400 You have reached your specified API usage limits. You will regain access ...")
    with pytest.raises(X.ClaudeUnavailable, match="spending limit"):
        X.call({"model": "m"}, Client())
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1), SavedPost("BBB222", "u", "a", 2))
    st, _ = stages(tmp_path, [X.ClaudeUnavailable(X.SPEND_LIMIT)])
    s = P.run_batch(conn, st, limit=None, log=lambda m: None)
    assert s["stopped"] == "fatal" and s["failed"] == 1  # stopped on the first post
    assert P.failed_count(conn) == 0 and P.unread_count(conn) == 2


def test_old_claude_failures_are_unread_again(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1))
    pid = ids(conn)["AAA111"]
    with conn:
        conn.execute("INSERT INTO analysis (post_id, status, error) VALUES (?, 'failed', ?)",
                     (pid, "Claude could not be reached (BadRequestError): 400 You have reached your specified "
                           "API usage limits."))
    assert P.forget_claude_failures(conn) == 1 and P.unread_count(conn) == 1


def test_read_order(tmp_path):
    # shortcodes chosen so posting dates run the other way from saving dates
    old_post, new_post = "B1234567890", "DhKeMgPvezH"
    assert P.posted_at(old_post) < P.posted_at(new_post)
    conn = lib(tmp_path, SavedPost(new_post, "u", "a", 100), SavedPost(old_post, "u", "a", 200))
    n = ids(conn)
    assert P.batch_queue(conn) == [n[old_post], n[new_post]]  # default: newest saves first
    P.set_read_order(conn, "saved_asc", False)
    assert P.batch_queue(conn) == [n[new_post], n[old_post]]
    P.set_read_order(conn, "posted_desc", False)
    assert P.batch_queue(conn) == [n[new_post], n[old_post]]
    P.set_read_order(conn, "posted_asc", False)
    assert P.batch_queue(conn) == [n[old_post], n[new_post]]
    P.set_read_order(conn, "nonsense", True)
    assert P.read_order(conn) == ("saved_desc", True)


def test_changing_order_mid_run_rebuilds_the_queue(tmp_path):
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1), SavedPost("BBB222", "u", "a", 2),
               SavedPost("CCC333", "u", "a", 3))
    seen = []

    def one(c, pid, st):
        seen.append(pid)
        P.set_read_order(c, "saved_asc", False)
        return {"ok": True, "error": ""}
    s = P.run_batch(conn, P.Stages(), limit=None, understand=one, log=lambda m: None)
    assert s["stopped"] == "reorder" and len(seen) == 1


def test_home_page_order_picker(tmp_path):
    from tests.test_web import client_with
    c, db = client_with(tmp_path)
    page = c.get("/").text
    assert "Read in this order" in page and 'value="saved_desc" checked' in page
    r = c.post("/understand/order", data={"order": "posted_asc", "inbox_first": "1"},
               headers={"origin": "http://127.0.0.1:8765"}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get("/").text
    assert 'value="posted_asc" checked' in page and 'name="inbox_first" value="1" checked' in page


def test_runner_reads_captions_first_then_only_the_rest(tmp_path, monkeypatch):
    import threading
    from sorter.runner import Runner
    monkeypatch.setenv("SORTER_CHECK_PLACES", "0")
    monkeypatch.setenv("SORTER_AUTO_TAG", "0")
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1, caption="Kaffebar, Oslo"),
               SavedPost("BBB222", "u", "a", 2))
    st, _ = stages(tmp_path, [PLACE])
    full = []

    def understand(c, pid, stages_):
        full.append(pid)
        with c:
            c.execute("INSERT OR REPLACE INTO analysis (post_id, status) VALUES (?, 'done')", (pid,))
        return {"ok": True, "error": ""}
    r = Runner(tmp_path / "lib.db", st, threading.Lock(), understand=understand)
    r.start()
    r.wait(10)
    assert full == [ids(conn)["BBB222"]]  # the caption-filed post never went to Instagram
    assert r.status()["done"] == 2 and r.status()["message"].startswith("All posts are read")


def test_posts_added_mid_run_go_to_the_top_of_the_queue(tmp_path):
    """Check for new posts while reading: the new saves are read next (newest saves first), not after the backlog."""
    conn = lib(tmp_path, SavedPost("AAA111", "u", "a", 1), SavedPost("BBB222", "u", "a", 2),
               SavedPost("CCC333", "u", "a", 3))
    seen = []

    def one(c, pid, st):
        seen.append(D.get_post(c, pid)["shortcode"])
        if len(seen) == 1:
            import_export(c, ExportData([SavedPost("NEW999", "u", "a", 99)], []))
        return {"ok": True, "error": ""}
    s = P.run_batch(conn, P.Stages(), limit=None, understand=one, log=lambda m: None)
    assert s["stopped"] == "reorder" and seen == ["CCC333"]
    s = P.run_batch(conn, P.Stages(), limit=None, understand=one, log=lambda m: None, exclude=set())
    assert seen[1] == "NEW999" and s["stopped"] == ""
