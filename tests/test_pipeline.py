import json
from pathlib import Path

import pytest
from PIL import Image

from sorter import db as D, pipeline as P
from sorter.cards import get_card, save_card
from sorter.extract import Extraction, ExtractError
from sorter.fetch import Fetched, FetchError
from sorter.importer import import_export


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    pid = conn.execute("SELECT id FROM posts WHERE shortcode='GHI789'").fetchone()[0]
    return conn, pid


def stages(tmp_path, ex: Extraction, *, video=True, comments=None, fail=None, seen=None):
    seen = seen if seen is not None else {}

    def fetch(shortcode, url, dest):
        if fail:
            raise fail
        dest.mkdir(parents=True, exist_ok=True)
        img = dest / "0.jpg"
        Image.new("RGB", (1080, 1080), "green").save(img)
        v = dest / "0.mp4"
        if video:
            v.write_bytes(b"v")
        return Fetched(caption="Guest spot in Oslo 3-5 Jan! Who is this artist?", comments=comments or [],
                       video=v if video else None, images=[img], thumb_src=img)

    def extract_fn(request):
        seen["request"] = request
        return ex

    return P.Stages(fetch=fetch, transcribe=lambda v: "hello from the studio",
                    keyframes=lambda v: [Image.new("RGB", (100, 100))], ocr=lambda ims: "BOOK NOW",
                    extract=extract_fn, media_dir=tmp_path / "media", thumbs_dir=tmp_path / "thumbs")


EX = Extraction(suggested_type="tattoo_artists", box="", summary="Fine-line artist.", tags="fineline, oslo",
                fields={"artist": "Typed by Claude", "city": "Oslo", "styles": "fine line"}, named_in_post=False,
                comment_answers=[{"answer": "@inkby.mia", "comment_ids": ["1", "2"]},
                                 {"answer": "@other", "comment_ids": ["3"]}],
                events=[{"title": "Guest spot", "kind": "guest_spot", "place": "Studio Nord", "city": "Oslo",
                         "country": "Norway", "start_date": "2027-01-03", "end_date": "2027-01-05"}],
                new_box_name="Tattoo flash", new_box_why="Flash designs")
COMMENTS = [{"id": "1", "text": "@inkby.mia"}, {"id": "2", "text": "that's @inkby.mia"}, {"id": "3", "text": "@other"}]


def test_understand_post_fills_everything(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    save_card(conn, pid, fields={"city": "Bergen"}, notes="my note")  # typed by the person: kept
    seen = {}
    st = stages(tmp_path, EX, comments=COMMENTS, seen=seen)
    out = P.understand_post(conn, pid, st)
    assert out == {"ok": True, "error": ""}
    card = get_card(conn, pid)
    assert card["fields"]["city"] == "Bergen" and card["fields"]["styles"] == "fine line"
    assert card["fields"]["artist"] == "@inkby.mia"  # named by the comment vote, not the model's guess
    assert card["transcript"] == "hello from the studio" and card["screen_text"] == "BOOK NOW"
    assert card["notes"] == "my note\nFrom the comments: @inkby.mia (2 of 3)"
    assert card["summary"] == "Fine-line artist." and card["tags"] == "fineline, oslo"
    a = conn.execute("SELECT * FROM analysis WHERE post_id = ?", (pid,)).fetchone()
    assert a["status"] == "done" and a["suggested_type"] == "tattoo_artists" and a["new_box_name"] == "Tattoo flash"
    assert json.loads(a["comment_vote"])["winner"] == "@inkby.mia"
    ev = conn.execute("SELECT * FROM events WHERE post_id = ?", (pid,)).fetchall()
    assert [(e["kind"], e["start_date"], e["end_date"]) for e in ev] == [("guest_spot", "2027-01-03", "2027-01-05")]
    assert (tmp_path / "thumbs" / "GHI789.webp").exists()
    assert not (tmp_path / "media" / "GHI789").exists()  # downloads are cleaned up
    text = seen["request"]["messages"][0]["content"][-1]["text"]
    assert "Guest spot in Oslo" in text and "BOOK NOW" in text and "hello from the studio" in text
    # running again replaces, it does not stack
    P.understand_post(conn, pid, stages(tmp_path, EX, comments=COMMENTS))
    assert conn.execute("SELECT COUNT(*) FROM events WHERE post_id = ?", (pid,)).fetchone()[0] == 1
    assert get_card(conn, pid)["notes"].count("From the comments") == 1


def test_photo_post_and_failures(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    ex = Extraction(suggested_type="furniture", fields={"item": "chair"})
    assert P.understand_post(conn, pid, stages(tmp_path, ex, video=False))["ok"]
    assert get_card(conn, pid)["transcript"] == ""
    out = P.understand_post(conn, pid, stages(tmp_path, ex, fail=FetchError("log in to Firefox")))
    assert out["ok"] is False and out["error"] == "log in to Firefox" and out["fetch_failed"]
    a = conn.execute("SELECT status, error FROM analysis WHERE post_id = ?", (pid,)).fetchone()
    assert tuple(a) == ("failed", "log in to Firefox")
    assert get_card(conn, pid)["fields"]["item"] == "chair"  # an earlier good run is not wiped


def test_batch_order_and_summary(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    calls = []

    def one(c, p, st):
        calls.append(p)
        return {"ok": p != pid, "error": "" if p != pid else "nope"}
    s = P.run_batch(conn, P.Stages(), limit=10, understand=one, log=lambda m: None)
    assert calls[0] == pid  # the To sort inbox goes first
    assert s == {"done": 2, "failed": 1, "errors": ["GHI789: nope"], "stopped": ""}
    conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'done')", (calls[1],))
    conn.commit()
    calls.clear()
    P.run_batch(conn, P.Stages(), limit=10, understand=one, log=lambda m: None)
    assert len(calls) == 2  # done posts are skipped unless redo


def test_unexpected_errors_are_recorded_not_raised(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    st = stages(tmp_path, EX)
    st.transcribe = lambda v: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
    out = P.understand_post(conn, pid, st)
    assert out["ok"] is False and "CUDA out of memory" in out["error"]
    assert conn.execute("SELECT status FROM analysis WHERE post_id = ?", (pid,)).fetchone()[0] == "failed"


def test_empty_fetch_is_a_failure(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    st = stages(tmp_path, EX)
    st.fetch = lambda code, url, dest: Fetched()
    out = P.understand_post(conn, pid, st)
    assert out["ok"] is False and "Nothing could be read" in out["error"]


def test_only_suggested_type_fields_and_tags_once(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    ex = Extraction(suggested_type="films_tv", fields={"title": "Dune", "brand": "leak", "year": "2021"},
                    tags="film, Sci-fi", box="Workouts")
    P.understand_post(conn, pid, stages(tmp_path, ex))
    card = get_card(conn, pid)
    assert card["fields"] == {"title": "Dune", "year": "2021"}
    save_card(conn, pid, tags="film")  # the person removed a tag
    ex2 = Extraction(suggested_type="films_tv", fields={}, tags="FILM, sci-fi, new")
    P.understand_post(conn, pid, stages(tmp_path, ex2))
    assert get_card(conn, pid)["tags"] == "film"  # AI tags only on the first good run
    a = conn.execute("SELECT suggested_box FROM analysis WHERE post_id = ?", (pid,)).fetchone()[0]
    assert a == ""  # Workouts is not a films box... but it exists; a made-up name is blanked
    ex3 = Extraction(suggested_type="films_tv", box="No such box")
    P.understand_post(conn, pid, stages(tmp_path, ex3))
    assert conn.execute("SELECT suggested_box FROM analysis WHERE post_id = ?", (pid,)).fetchone()[0] == ""


def test_thumbnail_failure_does_not_faexample_news(tmp_path, export_data, monkeypatch):
    conn, pid = lib(tmp_path, export_data)
    from sorter import fetch as F
    monkeypatch.setattr(F, "make_thumb", lambda *a, **k: (_ for _ in ()).throw(PermissionError("in use")))
    assert P.understand_post(conn, pid, stages(tmp_path, EX))["ok"]


def test_palette_colours_come_from_the_image(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    st = stages(tmp_path, Extraction(suggested_type="palettes", fields={"name": "Forest", "colors": "#000000"}))
    P.understand_post(conn, pid, st)
    f = get_card(conn, pid)["fields"]
    assert f["name"] == "Forest" and f["colors"].lower().startswith("#0080")  # the photo is green (JPEG shifts it a hair)


def test_batch_stops_on_sign_in_and_repeated_fetch_failures(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    calls = []

    def signin(c, p, st):
        calls.append(p)
        return {"ok": False, "error": "Claude could not sign you in", "fatal": True}
    P.run_batch(conn, P.Stages(), limit=10, understand=signin, log=lambda m: None)
    assert len(calls) == 1
    calls.clear()
    for i in range(3):
        conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, 'u', 1)", (f"EXTRA{i}",))
    conn.commit()

    def login(c, p, st):
        calls.append(p)
        return {"ok": False, "error": "x", "fetch_failed": True}
    s = P.run_batch(conn, P.Stages(), limit=10, understand=login, log=lambda m: None)
    assert len(calls) == 3 and s["failed"] == 3


def test_failed_posts_go_last(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    conn.execute("INSERT INTO analysis (post_id, status) VALUES (?, 'failed')", (pid,))
    conn.commit()
    q = P.batch_queue(conn)
    assert q[-1] == pid and len(q) == 3


def test_understand_post_keeps_caption_and_whole_answer(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    P.understand_post(conn, pid, stages(tmp_path, EX, comments=COMMENTS))
    raw = conn.execute("SELECT caption, answer FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    assert "Guest spot in Oslo" in raw["caption"]
    ans = json.loads(raw["answer"])
    assert ans["suggested_type"] == "tattoo_artists" and "comment_answers" in ans and ans["events"]


# -- per-post step times in sorter.log --------------------------------------------------------------------
import logging  # noqa: E402

from sorter import fetch as F  # noqa: E402
from sorter.log import LOG  # noqa: E402


def _logged(caplog, fn):
    LOG.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="sorter"):
            fn()
    finally:
        LOG.propagate = False
    return [r.getMessage() for r in caplog.records]


def test_each_read_post_logs_its_step_times(tmp_path, export_data, caplog, monkeypatch):
    conn, pid = lib(tmp_path, export_data)
    st = stages(tmp_path, EX, comments=COMMENTS)
    slow = st.transcribe
    clock = {"t": 0.0}
    monkeypatch.setattr(P.time, "monotonic", lambda: clock["t"])

    def whisper(v):
        clock["t"] += 7.0  # Whisper "takes" 7 s
        return slow(v)
    st.transcribe = whisper
    lines = _logged(caplog, lambda: P.understand_post(conn, pid, st))
    line = next(m for m in lines if m.startswith("times GHI789:"))
    assert "whisper 7.0 s" in line and "total 7.0 s" in line
    assert "Guest spot" not in line and "hello" not in line  # no post text in the log


def test_instagram_gap_is_counted_apart_from_the_download():
    sleeps = []
    lim = F.RateLimiter(clock=iter([0.0, 0.0, 5.0, 17.0]).__next__, sleep=sleeps.append, jitter=lambda a, b: 0)
    F.waited()
    lim.wait()
    lim.wait()
    assert sleeps == [7.0] and F.waited() == 7.0 and F.waited() == 0.0


def test_time_line_never_fails_on_empty_steps(caplog):
    lines = _logged(caplog, lambda: P.log_times("ABC", {}))
    assert "times ABC: nothing, total 0.0 s" in lines


def _big_stages(tmp_path, size, video=False):
    """Stages whose one picture has the given size: a photo post, or a reel read without the login (no cover)."""
    st = stages(tmp_path, EX, video=video, comments=COMMENTS)  # with comments: nothing more is asked
    inner = st.fetch

    def fetch(code, url, dest):
        got = inner(code, url, dest)
        Image.new("RGB", size, "green").save(got.images[0])
        if video:
            got.images, got.thumb_src = [], None
        return got
    st.fetch = fetch
    st.keyframes = lambda v: [Image.new("RGB", size)]
    return st


def test_a_bigger_copy_of_the_picture_is_kept_beside_the_thumbnail(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    assert P.understand_post(conn, pid, _big_stages(tmp_path, (1440, 1800)))["ok"]
    with Image.open(tmp_path / "big" / "GHI789.webp") as big, Image.open(tmp_path / "thumbs" / "GHI789.webp") as small:
        assert big.size == (1080, 1350) and small.size == (320, 400)


def test_a_reel_without_a_cover_keeps_its_first_frame_and_is_never_enlarged(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    assert P.understand_post(conn, pid, _big_stages(tmp_path, (720, 1280), video=True))["ok"]
    with Image.open(tmp_path / "big" / "GHI789.webp") as big:
        assert big.size == (720, 1280)


def test_a_bigger_copy_that_cannot_be_saved_never_fails_the_post(tmp_path, export_data):
    conn, pid = lib(tmp_path, export_data)
    (tmp_path / "big").write_text("a file where the folder should be")
    assert P.understand_post(conn, pid, _big_stages(tmp_path, (1440, 1800)))["ok"]
    assert (tmp_path / "thumbs" / "GHI789.webp").exists()


@pytest.mark.parametrize("switch", [D.set_leave_alone, D.set_hidden])
def test_no_bigger_copy_of_a_post_that_is_also_in_a_closed_box(tmp_path, export_data, switch):
    """Such a post can still be read for its other box, but it never gets into the scrapbook."""
    conn, pid = lib(tmp_path, export_data)
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    open_box, closed = boxes["Workouts"], next(i for n, i in boxes.items() if n != "Workouts")
    D.add_to_box(conn, pid, open_box)
    D.add_to_box(conn, pid, closed)
    switch(conn, closed, True)
    assert P.understand_post(conn, pid, _big_stages(tmp_path, (1440, 1800)))["ok"]
    assert (tmp_path / "thumbs" / "GHI789.webp").exists() and not (tmp_path / "big").exists()
