"""The test without an Instagram account: never a login, never Leave alone or hidden boxes, never a library
change, and a stop at the first refusal. No test talks to Instagram."""
import random
from pathlib import Path

import pytest
from PIL import Image

from sorter import db as D, fetch as F, public_test as T
from sorter.importer import import_export


@pytest.fixture(autouse=True)
def no_gap(monkeypatch):
    monkeypatch.setenv("SORTER_FETCH_GAP", "0")


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "library.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def codes(posts):
    return {p["shortcode"] for p in posts}


def posts_of(n, kind="reel"):
    return [{"id": i, "shortcode": f"P{i}", "url": f"https://www.instagram.com/{kind}/P{i}/"} for i in range(n)]


REEL = {"description": "Pasta", "comment_count": 40, "comments": [{"text": "yum"}, {"text": " "}, {"text": "where?"}],
        "formats": [{"url": "https://x/hd", "width": 1080, "height": 1920},
                    {"url": "https://x/sd", "width": 720, "height": 1280},
                    {"url": "https://x/silent", "width": 480, "height": 800, "acodec": "none"}]}
PHOTOS = {"_type": "playlist", "description": "Chairs", "comment_count": 0, "entries": [
    {"thumbnails": [{"url": "https://x/small"}, {"url": "https://x/big"}]}, {"thumbnails": [{"url": "https://x/two"}]}]}


class Ydl:
    """Answers each post from a list; an exception is raised."""
    def __init__(self, answers):
        self.answers, self.asked, self.opts, self.cookiejar = list(answers), [], None, []

    def __call__(self, opts):
        self.opts = opts
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=True, process=True):
        assert not download and not process
        self.asked.append(url)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def tools(got=None):
    def download(url, out):
        if got is not None:
            got.append(url)
        if out.suffix == ".jpg":
            Image.new("RGB", (40, 40), "red").save(out)
        else:
            out.write_bytes(b"video")
        return out
    return {"download": download, "transcribe": lambda v: "hello", "keyframes": lambda v: [Image.new("RGB", (9, 9))],
            "ocr": lambda ims: "200 g flour"}


# -- which posts ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("switch", [D.set_leave_alone, D.set_hidden])
def test_leave_alone_and_hidden_boxes_are_never_picked(tmp_path, export_data, switch):
    conn, ids, boxes = lib(tmp_path, export_data)
    assert {"ABC123", "DEF456"} <= codes(T.pick(conn))
    switch(conn, boxes["Workouts"], True)
    left = codes(T.pick(conn))
    assert "ABC123" not in left          # only in Workouts
    assert "DEF456" not in left          # in Workouts and in another box too: still not opened
    assert "GHI789" in left


def test_sub_boxes_of_a_leave_alone_box_are_never_picked(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    sub = D.create_subbox(conn, boxes["Workouts"], "Legs")
    D.add_to_box(conn, ids["GHI789"], sub)
    D.set_leave_alone(conn, boxes["Workouts"], True)
    assert "GHI789" not in codes(T.pick(conn))


def test_gone_posts_are_not_picked(tmp_path, export_data):
    conn, ids, _ = lib(tmp_path, export_data)
    with conn:
        conn.execute("UPDATE posts SET gone = 1 WHERE id = ?", (ids["GHI789"],))
    assert "GHI789" not in codes(T.pick(conn))


def test_reels_and_photo_posts_are_mixed(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        for i in range(60):
            kind = "reel" if i % 2 else "p"
            conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES (?, ?, 'a', 0, 0)",
                         (f"S{i}", f"https://www.instagram.com/{kind}/S{i}/"))
    got = T.pick(conn, 20, random.Random(1))
    assert len(codes(got)) == 20 and sum(T.is_reel(p["url"]) for p in got) == 12


# -- no login ---------------------------------------------------------------------------------------------
def test_no_login_is_ever_passed_on(monkeypatch):
    monkeypatch.setenv("SORTER_COOKIES", "/somewhere/cookies.txt")
    monkeypatch.setattr("sorter.sync.load_cookies", lambda: pytest.fail("read the browser login"))
    y = Ydl([REEL])
    T.run(None, posts_of(1), ydl_factory=y, **tools())
    assert not {"cookiefile", "cookiesfrombrowser", "username", "password", "usenetrc"} & set(y.opts)


def test_stops_if_a_login_turns_up():
    class C:
        name = "sessionid"
    y = Ydl([REEL])
    y.cookiejar = [C()]
    with pytest.raises(RuntimeError, match="login"):
        T.run(None, posts_of(1), ydl_factory=y, **tools())
    assert y.asked == []


# -- what is counted --------------------------------------------------------------------------------------
def test_counts_what_a_reel_and_a_photo_post_give():
    got = []
    posts = posts_of(1) + [{"id": 9, "shortcode": "PH", "url": "https://www.instagram.com/p/PH/"}]
    res = T.run(None, posts, ydl_factory=Ydl([REEL, PHOTOS]), **tools(got))
    assert got == ["https://x/sd", "https://x/big", "https://x/two"]  # 720p with sound; the largest picture
    reel, photo = res.looks
    assert reel.video and reel.speech and reel.screen and reel.comments == 2 and reel.comments_total == 40
    assert photo.photos == 2 and photo.screen and not photo.video and not photo.speech
    text = T.report(res)
    assert "Opened: 2 of 2" in text and "Speech heard: 1 of 1 videos" in text
    assert "Comments: 1 of 1 posts that have any, 2 of 40 comments in all" in text


def test_a_missing_speech_library_is_said_once_and_the_rest_still_counts():
    def broken(v):
        raise F.MissingExtra("faster_whisper is not installed.")
    res = T.run(None, posts_of(2), ydl_factory=Ydl([REEL, REEL]), **{**tools(), "transcribe": broken})
    assert [x.screen for x in res.looks] == [True, True]
    assert res.notes == ["Speech could not be tried: faster_whisper is not installed."]


# -- pace and stops ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("msg", ["HTTP Error 429: Too Many Requests", "HTTP Error 403: Forbidden",
                                 "The webpage request was redirected to the login page. You have exceeded the "
                                 "rate-limit for accessing posts anonymously"])
def test_the_first_refusal_stops_the_test_and_starts_the_long_stop(msg):
    y = Ydl([REEL, Exception(msg), REEL])
    res = T.run(None, posts_of(3), ydl_factory=y, **tools())
    assert len(y.asked) == 2 and "refused" in res.stopped
    assert F.cooldown()[0] > 23 * 3600


def test_nothing_is_asked_during_an_earlier_stop():
    F.start_cooldown("earlier")
    y = Ydl([REEL])
    res = T.run(None, posts_of(1), ydl_factory=y, **tools())
    assert y.asked == [] and res.stopped


def test_a_closed_post_is_counted_and_the_test_goes_on():
    res = T.run(None, posts_of(2), ydl_factory=Ydl([Exception("ERROR: [Instagram] P0: empty media response"), REEL]),
                **tools())
    assert [x.opened for x in res.looks] == [False, True] and not res.stopped
    assert "1 x [Instagram] <post>: empty media response" in T.report(res)
    assert F.cooldown()[0] == 0


def test_many_closed_posts_in_a_row_end_the_test():
    y = Ydl([Exception("empty media response")] * 20)
    res = T.run(None, posts_of(20), ydl_factory=y, **tools())
    assert len(y.asked) == T.STOP_AFTER_CLOSED and res.stopped


def test_requests_count_against_the_saved_budget(monkeypatch):
    T.run(None, posts_of(2), ydl_factory=Ydl([REEL, REEL]), **tools())
    assert F.BUDGET.used()[0] == 2 * T.REQUESTS_PER_POST
    monkeypatch.setenv("SORTER_HOURLY_REQUESTS", "6")
    y = Ydl([REEL])
    assert "used up" in T.run(None, posts_of(1), ydl_factory=y, **tools()).stopped and y.asked == []


# -- the command ------------------------------------------------------------------------------------------
def snapshot(conn):
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE '%fts%'")]
    return {n: [tuple(r) for r in conn.execute(f"SELECT * FROM {n}")] for n in names}


def test_the_command_changes_nothing_in_the_library_and_saves_the_counts(tmp_path, export_data, monkeypatch):
    conn, *_ = lib(tmp_path, export_data)
    D.hidden_boxes(conn)
    monkeypatch.setattr("sorter.config.data_dir", lambda: tmp_path)
    monkeypatch.setattr("sorter.config.db_path", lambda: tmp_path / "library.db")
    before, said = snapshot(conn), []
    assert T.main(20, say=said.append, ydl_factory=Ydl([REEL] * 20), **tools()) == 0
    assert snapshot(conn) == before
    assert "Opened:" in (tmp_path / "public-test.txt").read_text(encoding="utf-8")
    assert not (tmp_path / "reader.lock").exists()
    assert not list(Path(tmp_path).glob("**/*.mp4"))


def test_the_command_waits_for_the_reader(tmp_path, export_data, monkeypatch):
    lib(tmp_path, export_data)
    monkeypatch.setattr("sorter.config.data_dir", lambda: tmp_path)
    monkeypatch.setattr("sorter.config.db_path", lambda: tmp_path / "library.db")
    (tmp_path / "reader.lock").write_text("0")
    y, said = Ydl([REEL]), []
    assert T.main(20, say=said.append, ydl_factory=y, **tools()) == 1
    assert y.asked == [] and "reading posts right now" in said[0]
