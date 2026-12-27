"""After the 2026-12-21 account lock: one browser identity, a request count that survives restarts, and a
long stop after any push-back that nothing can cut short. No test talks to Instagram."""
import json

import pytest

from sorter import browser_id as BI
from sorter import db as D
from sorter import fetch as F
from sorter import sync as S
from tests.test_fetch import FakeClient, fake_download, fake_factory
from tests.test_sync import Fake, client, media, ok, page


@pytest.fixture(autouse=True)
def no_gap(monkeypatch):
    monkeypatch.setenv("SORTER_FETCH_GAP", "0")


# -- the request count survives a restart ------------------------------------------------------------------
def test_requests_counted_before_a_restart_still_count_after_it(tmp_path):
    now = [1_000_000.0]
    path = tmp_path / "pace.json"
    before = F.RequestBudget(clock=lambda: now[0], path=path)
    before.add(178)
    after = F.RequestBudget(clock=lambda: now[0], path=path)  # a new start of the sorter
    assert after.used() == (178, 178)
    assert after.wait_seconds() > 0  # the hour is spent, even though this start has asked nothing yet
    now[0] += 3601
    assert after.wait_seconds() == 0 and after.used() == (0, 178)


def test_the_daily_limit_holds_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DAILY_REQUESTS", "100")
    now = [1_000_000.0]
    path = tmp_path / "pace.json"
    for _ in range(4):  # four restarts, each reading for a while
        F.RequestBudget(clock=lambda: now[0], path=path).add(25)
        now[0] += 3 * 3600
    assert F.RequestBudget(clock=lambda: now[0], path=path).wait_seconds() > 0


def test_the_app_budget_is_kept_in_the_pace_file(tmp_path):
    F.BUDGET.add(2)
    data = json.loads((tmp_path / "instagram-pace.json").read_text(encoding="utf-8"))
    assert len(data["times"]) == 2


def test_an_unreadable_pace_file_starts_empty_instead_of_crashing(tmp_path):
    path = tmp_path / "pace.json"
    path.write_text("{not json", encoding="utf-8")
    b = F.RequestBudget(path=path)
    assert b.used() == (0, 0)
    b.add(1)
    assert b.used() == (1, 1)


def test_the_weekly_check_counts_against_the_same_budget(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    fake = Fake([ok("feed/saved/posts", page([media("NEW1", cids=[])]))])
    S.run_sync(conn, tmp_path, client=client(fake))
    assert F.BUDGET.used()[0] == 1


def test_the_weekly_check_stops_early_when_the_reader_used_the_hour(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_HOURLY_REQUESTS", "10")
    F.BUDGET.add(9)
    conn = D.connect(tmp_path / "library.db")
    answers = [ok("feed/saved/posts", page([media(f"N{i}", cids=[])], more=True, next_id=f"p{i + 1}"))
               for i in range(5)]
    fake = Fake(answers)
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert len(fake.calls) == 1 and r.status == "ok" and "early" in r.message


def test_photo_reads_count_each_request_once(tmp_path):
    F.fetch_photos("DgsY62kg1dX", tmp_path, client=_Counting({"caption": {"text": "x"}}), download=fake_download)
    assert F.BUDGET.used()[0] == 2  # the post and its comments, counted by the client


class _Counting(FakeClient):
    def json(self, path, params=None, *, list_key="items"):
        F.BUDGET.add(1)  # as the real client does
        return super().json(path, params, list_key=list_key)


# -- the long stop after a push-back -----------------------------------------------------------------------
def test_a_push_back_from_yt_dlp_starts_a_stop_that_a_restart_keeps(tmp_path):
    err = Exception("ERROR: [Instagram] X: Unable to download webpage: HTTP Error 429: Too Many Requests")
    with pytest.raises(F.LoginTrouble, match="24 h"):
        F._fetch_post("X", "u", tmp_path, ydl_factory=fake_factory({}, err, []))
    left, why = F.cooldown()
    assert 23 * 3600 < left <= 24 * 3600 and "429" in why
    with pytest.raises(F.LoginTrouble, match="asks Instagram nothing until"):
        F.wait_turn()  # no request at all, from any part of the sorter, until the stop ends


def test_a_photo_reader_refusal_starts_the_stop(tmp_path):
    with pytest.raises(F.LoginTrouble):
        F.fetch_photos("DgsY62kg1dX", tmp_path, client=FakeClient({}, paused=True), download=fake_download)
    assert F.cooldown()[0] > 0


def test_an_unknown_address_stops_the_run_but_not_for_a_day(tmp_path):
    class Moved(FakeClient):
        def json(self, path, params=None, *, list_key="items"):
            raise S.Odd("Instagram has no page at the address for a post (error 404).")
    with pytest.raises(F.LoginTrouble):
        F.fetch_photos("DgsY62kg1dX", tmp_path, client=Moved({}), download=fake_download)
    assert F.cooldown() == (0.0, "")


def test_the_weekly_check_sends_nothing_during_the_stop(tmp_path):
    F.start_cooldown("Instagram said 429")
    conn = D.connect(tmp_path / "library.db")
    fake = Fake([])
    r = S.run_sync(conn, tmp_path, client=client(fake))
    assert fake.calls == [] and r.status == "paused" and "nothing until" in r.message


def test_a_weekly_check_refusal_starts_the_stop_for_the_reader_too(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    S.run_sync(conn, tmp_path, client=client(Fake([("feed/saved/posts", 429, {"status": "fail"}, "")])))
    assert F.cooldown()[0] > 0
    with pytest.raises(F.LoginTrouble):
        F.wait_turn()


def test_the_stop_ends_by_itself(tmp_path):
    now = [1_000_000.0]
    F.start_cooldown("429", clock=lambda: now[0])
    assert F.cooldown(clock=lambda: now[0])[0] > 0
    now[0] += 24 * 3600 + 1
    assert F.cooldown(clock=lambda: now[0]) == (0.0, "")


def test_a_new_push_back_never_shortens_a_running_stop(tmp_path, monkeypatch):
    F.start_cooldown("first")
    long_left = F.cooldown()[0]
    monkeypatch.setenv("SORTER_PUSHBACK_HOURS", "1")
    F.start_cooldown("second")
    assert F.cooldown()[0] >= long_left - 5


def test_a_post_stopped_by_a_push_back_stays_unread_not_failed(tmp_path):
    from sorter import pipeline as PL
    conn = D.connect(tmp_path / "library.db")
    conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES (?,?,?,?,?)",
                 ("ABC", "https://www.instagram.com/reel/ABC/", "x", 1, 1))
    conn.commit()
    pid = conn.execute("SELECT id FROM posts").fetchone()[0]
    post = D.get_post(conn, pid)
    r = PL._fail(conn, pid, post, F.LoginTrouble("Instagram pushed back"), fetched=False, lock=PL.contextlib.nullcontext())
    assert r["fatal"]
    assert conn.execute("SELECT COUNT(*) FROM analysis WHERE post_id = ? AND status = 'failed'",
                        (pid,)).fetchone()[0] == 0


# -- one browser identity ----------------------------------------------------------------------------------
def _profile(root, name, version="146.0.1_20261201000000/20261201000000", langs=None, mtime=None):
    import os
    d = root / name
    d.mkdir(parents=True)
    (d / "cookies.sqlite").write_bytes(b"x")
    (d / "compatibility.ini").write_text(f"[Compatibility]\nLastVersion={version}\nLastOSABI=WINNT_x86_64-msvc\n",
                                         encoding="utf-8")
    if langs is not None:
        (d / "prefs.js").write_text(f'user_pref("intl.accept_languages", "{langs}");\n', encoding="utf-8")
    if mtime:
        os.utime(d / "cookies.sqlite", (mtime, mtime))
    return d


def test_the_browser_name_is_your_real_firefox_version(tmp_path, monkeypatch):
    monkeypatch.delenv("SORTER_BROWSER", raising=False)
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path / "data"))
    _profile(tmp_path, "old.default", version="120.0_1", mtime=1_000)
    _profile(tmp_path, "abc.default-release", langs="it-IT, it, en-US, en", mtime=2_000)
    me = BI.identity(platform="win32", roots=[tmp_path])
    assert me["User-Agent"] == "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) Gecko/20100101 Firefox/146.0"
    assert me["Accept-Language"] == "it-IT,it;q=0.8,en-US;q=0.5,en;q=0.3"  # as Firefox itself sends it


def test_no_firefox_profile_falls_back_to_the_old_name(tmp_path, monkeypatch):
    monkeypatch.delenv("SORTER_BROWSER", raising=False)
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path / "data"))
    me = BI.identity(roots=[tmp_path / "nothing"])
    assert me == {"User-Agent": BI.FALLBACK_UA, "Accept-Language": BI.FALLBACK_LANG}


def test_firefox_language_list_of_two_matches_firefox(tmp_path):
    d = _profile(tmp_path, "p", langs="en-US, en")
    assert BI.accept_language(d) == "en-US,en;q=0.5"


def test_every_request_with_your_login_uses_the_same_browser_name(tmp_path, monkeypatch):
    me = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) Gecko/20100101 Firefox/146.0",
          "Accept-Language": "it-IT,it;q=0.5"}
    monkeypatch.setattr(BI, "identity", lambda *a, **k: dict(me))
    # the saved feed and photo reader
    headers = S.Client(lambda *a, **k: None, "tok").headers()
    assert headers["User-Agent"] == me["User-Agent"] and headers["Accept-Language"] == me["Accept-Language"]
    # yt-dlp for reels
    assert F.ydl_options(tmp_path)["http_headers"] == me
    # pictures from Instagram's image servers
    seen = {}

    class Opener:
        def open(self, req, timeout=None):
            seen.update(req.headers)
            raise OSError("stop here")
    with pytest.raises(OSError):
        F._download("https://scontent-x.cdninstagram.com/v/a.jpg", tmp_path / "a.jpg", opener=Opener())
    assert seen["User-agent"] == me["User-Agent"]
