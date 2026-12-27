"""The scrapbook: which saves enter, on which day, what the phone may change, and what never takes part."""
from datetime import datetime, timedelta, timezone

import pytest

from sorter import db as D
from sorter import scrapbook as SB
from sorter import taps as TP
from sorter.cards import get_card, save_card

# 23:58 and 00:03 in Oslo (UTC+1 in December), 2026-12-20/21
LATE = int(datetime(2026, 12, 20, 22, 58, tzinfo=timezone.utc).timestamp())


def setup(tmp_path, type_="places", name="Places", status="want to go"):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        box = conn.execute("INSERT INTO collections (name, type, source) VALUES (?, ?, 'user')", (name, type_)).lastrowid
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) "
                           "VALUES ('abc', 'u', 'a', 1, 1)").lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, box))
    save_card(conn, pid, fields={"name": "Luini", "status": status})
    return conn, pid, box


def tap(conn, pid, value, at=LATE, kind="scrap"):
    return TP.apply(conn, {"k": kind, "p": pid, "t": at, "v": value})


@pytest.mark.parametrize("type_,status", [("places", "been"), ("places", "loved"), ("films_tv", "watched"),
                                          ("books", "read"), ("games", "played"), ("podcasts", "listened"),
                                          ("recipes", "cooked"), ("diy", "made it"), ("tattoo_artists", "done"),
                                          ("shopping", "bought")])
def test_a_done_status_makes_a_scrap_on_the_day_of_the_tap(tmp_path, type_, status):
    conn, pid, _ = setup(tmp_path, type_, type_, "")
    conn.execute("UPDATE cards SET updated_at = 1")
    assert tap(conn, pid, status, kind="status") == "applied"
    s = SB.get(conn, pid)
    assert (s["day"], s["at"], s["how"], s["word"]) == ("2026-12-20", LATE, "auto", status)


@pytest.mark.parametrize("type_,status", [("films_tv", "to watch"), ("books", "reading"), ("workouts", "tried"),
                                          ("resources", "useful"), ("places", "closed")])
def test_other_statuses_do_not(tmp_path, type_, status):
    conn, pid, _ = setup(tmp_path, type_, type_, "")
    assert tap(conn, pid, status, kind="status") == "applied"
    assert SB.get(conn, pid) is None


def test_been_then_loved_keeps_the_day(tmp_path):
    conn, pid, _ = setup(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    SB.on_status(conn, pid, "loved", LATE + 86400 * 3)
    s = SB.get(conn, pid)
    assert s["day"] == "2026-12-20" and s["at"] == LATE and s["word"] == "loved"


def test_undoing_the_status_removes_only_an_untouched_scrap(tmp_path):
    conn, pid, _ = setup(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    SB.on_status(conn, pid, "want to go", LATE + 5)
    assert SB.get(conn, pid) is None
    SB.on_status(conn, pid, "been", LATE)
    assert tap(conn, pid, "ln:best panzerotti") == "applied"
    SB.on_status(conn, pid, "", LATE + 5)
    assert SB.get(conn, pid)["line"] == "best panzerotti"


def test_taken_out_stays_out_until_you_tape_it_in(tmp_path):
    conn, pid, _ = setup(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    assert tap(conn, pid, "out") == "applied"
    SB.on_status(conn, pid, "", LATE + 5)
    SB.on_status(conn, pid, "loved", LATE + 9)
    assert SB.get(conn, pid)["removed"] == 1
    assert tap(conn, pid, "st:heart") == "taken out"
    assert tap(conn, pid, "in", LATE + 86400) == "applied"
    s = SB.get(conn, pid)
    assert s["removed"] == 0 and s["day"] == "2026-12-21"


@pytest.mark.parametrize("type_,name,word", [("shopping", "Shopping", "wishlist"), ("furniture", "Home", "wishlist"),
                                             ("none", "Art inspiration", "art"), ("resources", "Repos", "saved")])
def test_taped_in_by_hand(tmp_path, type_, name, word):
    conn, pid, _ = setup(tmp_path, type_, name, "")
    assert tap(conn, pid, "in") == "applied"
    s = SB.get(conn, pid)
    assert s["how"] == "hand" and s["word"] == word
    SB.on_status(conn, pid, "", LATE + 5)
    assert SB.get(conn, pid) is not None  # you put it in: only you take it out


def test_sticker_line_and_day(tmp_path):
    conn, pid, _ = setup(tmp_path)
    assert tap(conn, pid, "st:heart") == "applied"  # a field on a save not in yet tapes it in
    assert tap(conn, pid, "ln:  two   spaces ") == "applied"
    assert tap(conn, pid, "day:2026-12-19") == "applied"
    s = SB.get(conn, pid)
    assert (s["sticker"], s["line"], s["day"], s["at"]) == ("heart", "two spaces", "2026-12-19", 0)
    assert tap(conn, pid, "st:") == "applied" and tap(conn, pid, "ln:") == "applied"
    s = SB.get(conn, pid)
    assert s["sticker"] == "" and s["line"] == ""


def test_stamps_and_a_rough_cut_exclude_each_other(tmp_path):
    conn, pid, _ = setup(tmp_path)
    assert tap(conn, pid, "c1:1250:100,200,300,240") == "applied"
    assert tap(conn, pid, "c3:1250:0,0,1000,1000") == "applied"
    assert set(SB.get(conn, pid)["cuts"]) == {"c1", "c3"}
    assert tap(conn, pid, "c3:") == "applied"
    assert set(SB.get(conn, pid)["cuts"]) == {"c1"}
    assert tap(conn, pid, "cr:1250:" + "00ff80" * 4) == "applied"
    assert set(SB.get(conn, pid)["cuts"]) == {"cr"}
    assert tap(conn, pid, "c2:1250:1,1,50,50") == "applied"
    assert set(SB.get(conn, pid)["cuts"]) == {"c2"}
    assert tap(conn, pid, "cw") == "applied"
    assert SB.get(conn, pid)["cuts"] == {}


def test_bad_values_are_refused(tmp_path):
    conn, pid, _ = setup(tmp_path)
    tomorrow = (datetime.now() + timedelta(days=2)).date().isoformat()
    for v in ("", "st:poop", "ln:" + "x" * 121, "day:2026-13-40", "day:0001-01-01", "day:" + tomorrow, "day:",
              "c4:1250:1,1,50,50", "c1:1250:900,0,200,200", "c1:1250:0,0,5,5", "c1:1:0,0,50,50", "c1:nope",
              "cr:1250:" + "00ff" * 25, "cr:1250:00ff00ff", "cr:1250:zzzz" * 3, "drop"):
        assert tap(conn, pid, v) != "applied", v
    assert SB.get(conn, pid) is None  # a refused tap leaves nothing behind
    assert len("cr:10000:" + "00ff" * 24) <= 200


@pytest.mark.parametrize("close", [D.set_leave_alone, D.set_hidden])
def test_closed_boxes_never_take_part(tmp_path, close):
    conn, pid, _ = setup(tmp_path)
    with conn:
        other = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Private', 'none', 'user')").lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, other))
    close(conn, other, True)
    SB.on_status(conn, pid, "been", LATE)
    assert SB.apply_tap(conn, pid, "in", LATE) == "left alone"
    assert tap(conn, pid, "in") == "left alone" and tap(conn, pid, "been", kind="status") == "left alone"
    assert SB.get(conn, pid) is None


def test_a_status_set_on_the_pc_counts_too(tmp_path):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    conn, pid, _ = setup(tmp_path)
    client = TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1")
    assert client.post(f"/posts/{pid}/status", data={"status": "been"}, follow_redirects=False).status_code < 400
    assert get_card(conn, pid)["fields"]["status"] == "been" and SB.get(conn, pid)["word"] == "been"
    client.post(f"/posts/{pid}/status", data={"status": ""}, follow_redirects=False)
    assert SB.get(conn, pid) is None
    client.post(f"/posts/{pid}/card", data={"f_status": "loved"}, follow_redirects=False)  # the card's edit form
    assert SB.get(conn, pid)["word"] == "loved"


# --- what goes up to the phone -------------------------------------------------------------------------------------

def _site(conn, tmp_path, **settings):
    import json
    from sorter.publish import site as S
    (tmp_path / "publish.json").write_text(json.dumps(settings), encoding="utf-8")
    out = tmp_path / "site"
    S.write_site(conn, tmp_path, out)
    return json.loads((out / "data" / "scrapbook.json").read_text(encoding="utf-8")), out


def _big(tmp_path, w=1080, h=1350):
    Image = pytest.importorskip("PIL.Image")
    (tmp_path / "big").mkdir(exist_ok=True)
    Image.new("RGB", (w, h), "teal").save(tmp_path / "big" / "abc.webp")


def test_the_phone_gets_the_scrap_with_its_sharp_photo(tmp_path):
    conn, pid, _ = setup(tmp_path)
    _big(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    tap(conn, pid, "ln:yum")
    data, out = _site(conn, tmp_path)
    assert data["scraps"] == [{"p": pid, "day": "2026-12-20", "at": LATE, "how": "auto", "word": "been", "st": "",
                               "ln": "yum", "cuts": {}, "big": [1080, 1350]}]
    assert (out / "big" / "abc.webp").is_file() and (out / "fonts" / "mansalva.woff2").is_file()
    tap(conn, pid, "out")
    data, out = _site(conn, tmp_path)
    assert data["scraps"] == [] and data["out"] == [pid] and not list((out / "big").iterdir())


def test_a_box_closed_later_takes_the_scrap_and_photo_off_the_phone(tmp_path):
    conn, pid, box = setup(tmp_path)
    _big(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    for closing in (lambda: D.set_leave_alone(conn, box, True), lambda: D.set_hidden(conn, box, True)):
        closing()
        data, out = _site(conn, tmp_path)
        assert data["scraps"] == [] and data["never"] == [pid] and not list((out / "big").iterdir())
    D.set_hidden(conn, box, False)
    data, out = _site(conn, tmp_path, hidden_boxes=[box])  # kept off the phone: not even its number goes up
    assert data == {"scraps": [], "out": [], "never": []} and not list((out / "big").iterdir())


def test_sharp_photos_count_towards_the_file_limit(tmp_path, monkeypatch):
    from sorter.publish import site as S
    conn, pid, _ = setup(tmp_path)
    SB.on_status(conn, pid, "been", LATE)
    _, out = _site(conn, tmp_path)
    files = sum(1 for p in out.rglob("*") if p.is_file())
    monkeypatch.setattr(S, "MAX_FILES", files)
    _site(conn, tmp_path)
    _big(tmp_path)
    with pytest.raises(ValueError, match="files"):
        _site(conn, tmp_path)


# --- found in review -----------------------------------------------------------------------------------------------

def _collect(conn, *rows):
    from tests.test_piece8_taps import Wrangler
    return TP.collect(conn, "my-saves", runner=Wrangler([dict(zip(("k", "p", "t", "v"), r)) for r in rows]))


def test_two_status_taps_in_one_collection_both_count(tmp_path):
    import time
    conn, pid, _ = setup(tmp_path)
    conn.execute("UPDATE cards SET updated_at = 1")
    t = int(time.time()) - 1800
    assert _collect(conn, ("status", pid, t, "been"), ("status", pid, t + 60, "want to go"))["applied"] == 2
    assert get_card(conn, pid)["fields"]["status"] == "want to go" and SB.get(conn, pid) is None


def test_a_change_on_the_pc_still_beats_older_taps(tmp_path):
    import time
    conn, pid, _ = setup(tmp_path)
    save_card(conn, pid, fields={"name": "Luini", "status": "loved"}, sources={"status": "you"})
    t = int(time.time()) - 1800
    assert _collect(conn, ("status", pid, t, "been"), ("status", pid, t + 60, "want to go"))["applied"] == 0


def test_taped_in_again_starts_fresh(tmp_path):
    conn, pid, _ = setup(tmp_path)
    for v in ("in", "st:heart", "ln:old", "c1:1250:0,0,500,500", "out", "in"):
        assert tap(conn, pid, v) == "applied"
    s = SB.get(conn, pid)
    assert (s["sticker"], s["line"], s["cuts"]) == ("", "", {})


def test_a_status_on_the_pc_is_a_reason_to_publish_only_when_the_scrapbook_changes(tmp_path):
    conn, pid, _ = setup(tmp_path)
    SB.on_pc_status(conn, pid, "closed")
    assert D.get_state(conn, SB.WAITING) is None
    SB.on_pc_status(conn, pid, "been")
    assert D.get_state(conn, SB.WAITING) is not None


def test_a_change_during_the_upload_waits_for_the_next_publish(tmp_path, monkeypatch):
    from sorter.publish import deploy as DP
    conn, pid, _ = setup(tmp_path)
    (tmp_path / "publish.json").write_text('{"cloudflare_project": "x"}')
    monkeypatch.setattr(TP, "collect", lambda *a, **k: {"applied": 0, "skipped": 0, "error": ""})
    D.set_state(conn, SB.WAITING, "1")

    def fails(*a, **k):
        raise RuntimeError("offline")
    monkeypatch.setattr(DP, "deploy", fails)
    with pytest.raises(RuntimeError):
        DP.publish(conn, tmp_path, tmp_path / "site")
    assert D.get_state(conn, SB.WAITING) is not None  # nothing went up: still a reason
    monkeypatch.setattr(DP, "deploy", lambda *a, **k: None)
    DP.publish(conn, tmp_path, tmp_path / "site")
    assert D.get_state(conn, SB.WAITING) is None
    monkeypatch.setattr(DP, "deploy", lambda *a, **k: D.set_state(conn, SB.WAITING, "1"))  # a photo lands meanwhile
    DP.publish(conn, tmp_path, tmp_path / "site")
    assert D.get_state(conn, SB.WAITING) is not None
