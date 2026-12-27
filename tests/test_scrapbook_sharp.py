"""An older save you cut in the scrapbook is reopened once, without a login, for its sharp photo. Never live Instagram."""
import threading

import pytest

Image = pytest.importorskip("PIL.Image")
from PIL import ImageDraw

from sorter import db as D, fetch as F, pipeline as P, public_read as PB, scrapbook as SB
from sorter.runner import Runner
from tests.test_public_test import Ydl

CUT = "c1:1250:100,100,400,400"


def picture(size=(1080, 1350), color="white"):
    im = Image.new("RGB", size, "black")
    ImageDraw.Draw(im).rectangle((0, 0, size[0], size[1] // 2), fill=color)
    return im


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("SORTER_FETCH_GAP", "0")
    monkeypatch.setattr("sorter.public_read.gap_s", lambda: 0.0)


class Reader:
    """Stands in for PublicReader: gives one photo, or raises."""

    def __init__(self, give=None, wait=0.0):
        self.give, self.wait, self.asked = give if give is not None else picture(), wait, []

    def rest(self):
        return self.wait

    def close(self):
        pass

    def fetch(self, code, url, dest):
        self.asked.append(code)
        if isinstance(self.give, Exception):
            raise self.give
        self.give.save(dest / "0.jpg")
        return F.Fetched(caption="", comments=[], video=None, images=[dest / "0.jpg"], thumb_src=dest / "0.jpg")


def lib(tmp_path, n=1, cut=True):
    conn = D.connect(tmp_path / "library.db")
    box = D.create_box(conn, "Places", "places")
    ids = []
    for i in range(n):
        with conn:
            pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES (?, ?, 'a', 1, 1)",
                               (f"P{i}", f"https://www.instagram.com/p/P{i}/")).lastrowid
        D.add_to_box(conn, pid, box)
        (tmp_path / "thumbs").mkdir(exist_ok=True)
        picture((320, 400)).save(tmp_path / "thumbs" / f"P{i}.webp")
        assert SB.apply_tap(conn, pid, CUT if cut else "in", 1_790_000_000) == "applied"
        ids.append(pid)
    return conn, ids, box


def ask(tmp_path, reader, keyframes=lambda v: []):
    return SB.fetch_big(tmp_path / "library.db", tmp_path, reader, keyframes)


def big(tmp_path, code="P0"):
    return tmp_path / "big" / f"{code}.webp"


def test_a_cut_save_gets_its_sharp_photo_once(tmp_path):
    conn, _, _ = lib(tmp_path)
    r = Reader()
    assert ask(tmp_path, r) is True and ask(tmp_path, r) is False
    assert r.asked == ["P0"] and Image.open(big(tmp_path)).size == (1080, 1350)
    assert D.get_state(conn, SB.WAITING)["value"] == "1"  # a reason to publish


def test_an_uncut_save_is_never_reopened(tmp_path):
    lib(tmp_path, cut=False)
    r = Reader()
    assert ask(tmp_path, r) is False and r.asked == []


@pytest.mark.parametrize("close", [D.set_leave_alone, D.set_hidden])
def test_a_box_closed_later_is_never_reopened(tmp_path, close):
    conn, ids, _ = lib(tmp_path)
    other = D.create_box(conn, "Private", "none")
    D.add_to_box(conn, ids[0], other)
    close(conn, other, True)
    r = Reader()
    assert ask(tmp_path, r) is False and r.asked == []


@pytest.mark.parametrize("other", [picture((1080, 1080)), picture(color="black")])
def test_another_picture_is_not_kept(tmp_path, other):
    lib(tmp_path)
    r = Reader(other)  # another shape, or the same shape showing something else
    ask(tmp_path, r)
    assert not big(tmp_path).exists() and ask(tmp_path, r) is False and len(r.asked) == 1


def test_a_reel_uses_the_frame_that_matches(tmp_path):
    lib(tmp_path)
    r = Reader()
    r.fetch = lambda code, url, dest: F.Fetched(caption="", comments=[], video=dest / "0.mp4", images=[], thumb_src=None)
    ask(tmp_path, r, keyframes=lambda v: [picture(color="black"), picture()])
    assert Image.open(big(tmp_path)).getpixel((500, 100))[0] > 200


def test_a_closed_post_is_not_asked_again(tmp_path):
    lib(tmp_path)
    r = Reader(F.FetchError("did not open"))
    assert ask(tmp_path, r) is True and ask(tmp_path, r) is False and len(r.asked) == 1


def test_the_real_reader_counts_requests_and_a_refusal_stops_everything(tmp_path):
    lib(tmp_path, n=2)
    y = Ydl([Exception("HTTP Error 429: Too Many Requests")])
    r = PB.PublicReader(ydl_factory=y, download=lambda *a: pytest.fail("nothing to download"))
    assert ask(tmp_path, r) is True
    assert F.cooldown()[0] > 23 * 3600
    assert ask(tmp_path, r) is False  # P1 waits for the stop to end
    assert F.BUDGET.used()[0] == 4 and len(y.asked) == 1  # one new visit and one post


def test_it_waits_when_the_budget_is_spent(tmp_path):
    lib(tmp_path)
    r = Reader(wait=60)
    assert ask(tmp_path, r) is False and r.asked == []


def _runner(tmp_path):
    st = P.Stages(fetch=lambda *a, **k: pytest.fail("the login reader was used"), keyframes=lambda v: [],
                  media_dir=tmp_path / "m", thumbs_dir=tmp_path / "thumbs")
    r = Runner(tmp_path / "library.db", st, threading.Lock())
    r._reader = Reader()
    return r


def test_the_runner_does_it_when_idle_and_lets_go_of_the_lock(tmp_path):
    lib(tmp_path, n=2)
    r = _runner(tmp_path)
    assert r.sharpen_one() and r.sharpen_one() and not r.sharpen_one()
    assert r._reader.asked == ["P0", "P1"] and not (tmp_path / "reader.lock").exists()


def test_not_while_something_is_being_read(tmp_path):
    lib(tmp_path)
    r = _runner(tmp_path)
    r._st["running"] = True
    assert not r.sharpen_one()
    r._st["running"] = False
    (tmp_path / "reader.lock").write_text("another window")
    assert not r.sharpen_one() and r._reader.asked == []


def test_between_two_posts_of_a_no_login_run(tmp_path):
    lib(tmp_path)
    r = _runner(tmp_path)
    r._reader.wait = 5
    assert r._rest_or_sharpen(r._reader) == 5 and r._reader.asked == []
    r._reader.wait = 0.0
    assert r._rest_or_sharpen(r._reader) == 0 and r._reader.asked == ["P0"]


def test_no_internet_gets_another_try_the_next_day(tmp_path, monkeypatch):
    import time
    lib(tmp_path)
    r = Reader(F.FetchError("P0 did not open without a login. (Failed to resolve 'www.instagram.com')"))
    assert ask(tmp_path, r) is True and ask(tmp_path, r) is False
    later = time.time() + 86400 + 60
    monkeypatch.setattr(SB.time, "time", lambda: later)
    r.give = picture()
    assert ask(tmp_path, r) is True and big(tmp_path).exists()


def test_a_box_kept_off_the_phone_is_not_reopened(tmp_path):
    import json
    _, _, box = lib(tmp_path)
    (tmp_path / "publish.json").write_text(json.dumps({"hidden_boxes": [box]}))
    r = Reader()
    assert ask(tmp_path, r) is False and r.asked == []


def test_the_phone_is_told_when_no_sharp_photo_will_come(tmp_path):
    from sorter.publish.snapshot import build_snapshot
    conn, _, _ = lib(tmp_path)
    see = lambda: SB.phone_data(conn, build_snapshot(conn, hidden_boxes=[], now=1), tmp_path / "big")["scraps"][0]
    assert "soft" not in see()
    ask(tmp_path, Reader(F.FetchError("did not open")))
    assert see()["soft"] == 1


def test_a_problem_with_the_photo_never_stops_the_run(tmp_path, monkeypatch):
    lib(tmp_path)
    r = _runner(tmp_path)
    monkeypatch.setattr(SB, "fetch_big", lambda *a: (_ for _ in ()).throw(RuntimeError("database is locked")))
    assert r._rest_or_sharpen(r._reader) == 0
