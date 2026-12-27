"""The easier To sort page: Ignore, Big wins, a page of 12 for one box, a focus card for the hard ones."""
import time

from fastapi.testclient import TestClient

from sorter import bulk as BK
from sorter import db as D
from sorter import sorting as S
from sorter.web import create_app
from tests.test_piece2_bulk import post, setup


def boxes(conn):
    with conn:
        cafes = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Cafes', 'places', 'user')").lastrowid
        diy = conn.execute("INSERT INTO collections (name, type, source) VALUES ('DIY', 'diy', 'user')").lastrowid
    return cafes, diy


# -- Task 1: Ignore ------------------------------------------------------------------------------------------
def test_ignore_leaves_to_sort_and_undo_brings_back(tmp_path):
    conn, *_ = setup(tmp_path)
    ids = [post(conn, f"p{i}") for i in range(3)]
    bid = S.ignore_posts(conn, ids[:2])
    assert D.inbox_count(conn) == 1
    assert conn.execute("SELECT kind, label FROM batches WHERE id = ?", (bid,)).fetchone()[:] == ("ignore", "Ignored 2")
    BK.undo(conn, bid, backup=False)
    assert D.inbox_count(conn) == 3


def test_ignore_skips_posts_not_in_to_sort(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    inside = post(conn, "in", box=milan)
    assert S.ignore_posts(conn, [inside]) is None
    assert conn.execute("SELECT COUNT(*) FROM post_marks").fetchone()[0] == 0


# -- Task 2: queues, choices, Big wins -----------------------------------------------------------------------
def test_big_wins_top_three(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    cafes, diy = boxes(conn)
    for i in range(4):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    for i in range(3):
        post(conn, f"c{i}", stype="places", sbox="Cafes")
    for i in range(2):
        post(conn, f"f{i}", stype="films_tv", sbox="Films")
    post(conn, "d", stype="diy", sbox="DIY")
    post(conn, "n", stype="none", newbox="Skincare")
    wins = S.big_wins(conn)
    assert [w["box_id"] for w in wins] == [milan, cafes, films]


def test_page_puts_skipped_last(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(14)]
    S.skip(conn, ids[:2])
    p = S.page(conn)
    assert p["group"]["box_id"] == milan and len(p["ids"]) == 12 and p["pages"] == 1
    assert ids[0] not in p["ids"] and ids[1] not in p["ids"]
    S.skip(conn, ids[2:])  # everything skipped: no loop through the same posts, the end screen offers a choice
    assert S.page(conn) is None and S.skipped(conn, "box") == ids


def test_page_falls_back_when_key_gone(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    post(conn, "f", stype="films_tv", sbox="Films")
    assert S.page(conn, key=f"box:{milan}")["group"]["box_id"] == films
    assert S.page(conn, key=f"box:{films}")["group"]["box_id"] == films


def test_page_none_when_no_box_groups(tmp_path):
    conn, *_ = setup(tmp_path)
    post(conn, "n", stype="none")
    assert S.page(conn) is None


def test_hard_queue_kinds(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    post(conn, "m", stype="places", sbox="Altri posti > Milanazione")
    t = post(conn, "t", stype="films_tv")
    n = post(conn, "n", stype="none", newbox="Skincare")
    x = post(conn, "x", stype="none")
    post(conn, "u", done=False)
    assert set(S.hard_queue(conn)) == {t, n, x}
    S.skip(conn, [t])
    assert t not in S.hard_queue(conn) and S.skipped(conn, "hard") == [t]


def test_choices_yes_and_chips(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    cafes, diy = boxes(conn)
    pid = post(conn, "p", stype="places", sbox="Altri posti > Milanazione")
    c = S.choices(conn, pid)
    assert c["yes"]["id"] == milan
    chip_ids = [b["id"] for b in c["chips"]]
    assert milan not in chip_ids and cafes in chip_ids and places in chip_ids and len(chip_ids) <= 3
    t = post(conn, "t", stype="diy")  # no box named: the box of that type becomes Yes
    assert S.choices(conn, t)["yes"]["id"] == diy
    BK.file_posts(conn, [post(conn, "q")], films)  # recently used boxes fill the chips
    assert films in [b["id"] for b in S.choices(conn, t)["chips"]]


def test_choices_never_left_alone_or_hidden(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    cafes, diy = boxes(conn)
    D.set_leave_alone(conn, cafes, True)
    D.set_hidden(conn, places, True)  # hides Milanazione inside it too
    pid = post(conn, "p", stype="places", sbox="Altri posti > Milanazione")
    c = S.choices(conn, pid)
    offered = ([c["yes"]["id"]] if c["yes"] else []) + [b["id"] for b in c["chips"]]
    assert not {cafes, places, milan} & set(offered)
    assert all(b["id"] not in {cafes, places, milan} for b in S.target_boxes(conn))


def test_left_alone_box_leaves_big_wins_and_pages(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    for i in range(3):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    assert S.big_wins(conn)[0]["box_id"] == milan
    D.set_leave_alone(conn, places, True)
    assert S.big_wins(conn) == [] and S.page(conn) is None


def test_left_alone_and_hidden_posts_never_queued(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    cafes, diy = boxes(conn)
    D.set_leave_alone(conn, cafes, True)
    D.set_hidden(conn, diy, True)
    a = post(conn, "a", stype="films_tv", box=cafes)
    b = post(conn, "b", stype="films_tv", box=diy)
    queued = set(S.hard_queue(conn)) | set((S.page(conn) or {}).get("ids", []))
    assert not {a, b} & queued
    assert S.ignore_posts(conn, [a, b]) is None


# -- the pages -----------------------------------------------------------------------------------------------
def web(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    c = TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765")
    return c, conn, places, milan, films


def test_inbox_has_sort_big_wins_and_ignore(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    hard = post(conn, "h", stype="none")
    r = c.get("/inbox")
    assert "Sort 12" in r.text and "Hard ones" in r.text and r.text.count(">Ignore 3<") == 1  # each group once
    r = c.post("/bulk/ignore", data={"ids": [str(i) for i in ids]}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 1
    assert "Ignore 1" in c.get("/inbox").text and "Sort 12" not in c.get("/inbox").text


def test_sort_page_shows_twelve(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    for i in range(14):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    r = c.get("/sort")
    assert r.status_code == 200 and "14 left for this box (2 pages)" in r.text and "Milanazione" in r.text
    assert r.text.count('name="ids"') == 12 and 'File <span data-n="on">12</span> in Milanazione' in r.text


def _page_form(conn, ticked, ignore_rest=""):
    p = S.page(conn)
    return p, {"all": [str(i) for i in p["ids"]], "ids": [str(i) for i in ticked], "box_id": str(p["group"]["box_id"]),
               "key": p["group"]["key"], "ignore_rest": ignore_rest, "f": "0", "i": "0", "l": "0"}


def test_sort_file_ticked_skips_rest(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(4)]
    p, form = _page_form(conn, ids[:3])
    r = c.post("/sort/file", data=form, follow_redirects=False)
    assert r.status_code == 303 and "f=3" in r.headers["location"] and "l=1" in r.headers["location"]
    assert [x["id"] for x in D.list_posts(conn, None)] == [ids[3]]
    assert conn.execute("SELECT post_id FROM sort_skips").fetchall()[0][0] == ids[3]


def test_sort_file_ignore_rest(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(4)]
    p, form = _page_form(conn, ids[:3], ignore_rest="1")
    r = c.post("/sort/file", data=form, follow_redirects=False)
    assert "i=1" in r.headers["location"] and D.inbox_count(conn) == 0


def test_sort_file_none_ticked(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, [])
    r = c.post("/sort/file", data=form, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 3
    assert conn.execute("SELECT COUNT(*) FROM sort_skips").fetchone()[0] == 3


def test_sort_file_ids_already_gone(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, ids)
    BK.file_posts(conn, ids[:2], films)  # filed in another tab meanwhile
    r = c.post("/sort/file", data=form, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0
    assert {b["id"] for b in D.boxes_for_post(conn, ids[0])} == {films}


def test_sort_undo_and_end(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, ids)
    loc = c.post("/sort/file", data=form, follow_redirects=False).headers["location"]
    assert D.inbox_count(conn) == 0
    page_html = c.get(loc).text
    assert "Every post with an AI box is sorted" in page_html and 'name="u"' in page_html
    u = loc.split("u=")[1]
    c.post("/sort/undo", data={"key": "", "u": u}, follow_redirects=False)
    assert D.inbox_count(conn) == 3
    assert "Filed 3, ignored 0, 0 left for later" in c.get("/sort/end?f=3&i=0&l=0").text


def test_sort_skip_page(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, [])
    assert c.post("/sort/skip", data=form, follow_redirects=False).status_code == 303
    assert conn.execute("SELECT COUNT(*) FROM sort_skips").fetchone()[0] == 3


def test_hard_card_yes_and_chips(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    cafes, diy = boxes(conn)
    post(conn, "t", stype="diy", newbox="Woodwork")  # a new box idea, but DIY boxes exist: Yes offers one
    r = c.get("/sort/hard")
    assert r.status_code == 200 and "1 of 12" in r.text and "Yes → DIY" in r.text and "Other box" in r.text
    assert "Woodwork" not in r.text  # a card never offers a new box


def _act(c, pid, action, **kw):
    data = {"pid": str(pid), "action": action, "n": "0", "f": "0", "i": "0", "s": "0", **kw}
    return c.post("/sort/hard/act", data=data, follow_redirects=False)


def test_hard_act_file_ignore_skip(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a, b, d = (post(conn, x, stype="films_tv") for x in "abd")
    r = _act(c, a, "file", box_id=str(films))
    assert r.status_code == 303 and "n=1" in r.headers["location"] and "f=1" in r.headers["location"]
    assert {x["id"] for x in D.boxes_for_post(conn, a)} == {films}
    assert "i=1" in _act(c, b, "ignore").headers["location"] and D.inbox_count(conn) == 1
    assert "s=1" in _act(c, d, "skip").headers["location"]
    assert conn.execute("SELECT post_id FROM sort_skips").fetchone()[0] == d


def test_hard_other_box_by_path(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a = post(conn, "a", stype="none")
    assert _act(c, a, "file", box_path="Altri posti > Milanazione").status_code == 303
    assert {x["id"] for x in D.boxes_for_post(conn, a)} == {milan}
    b = post(conn, "b", stype="none")
    assert _act(c, b, "file", box_path="Nope").status_code == 400


def test_hard_rejects_left_alone_and_hidden_box(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    cafes, diy = boxes(conn)
    D.set_leave_alone(conn, cafes, True)
    D.set_hidden(conn, diy, True)
    a = post(conn, "a", stype="none")
    assert _act(c, a, "file", box_id=str(cafes)).status_code == 400
    assert _act(c, a, "file", box_id=str(diy)).status_code == 400
    assert D.inbox_count(conn) == 1
    page_html = c.get("/sort/hard").text
    assert 'value="Cafes"' not in page_html and 'value="DIY"' not in page_html


def test_hard_undo_after_ignore(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a = post(conn, "a", stype="none")
    post(conn, "b", stype="none")
    u = _act(c, a, "ignore").headers["location"].split("u=")[1]
    assert D.inbox_count(conn) == 1
    assert f'name="u" value="{u}"' in c.get("/sort/hard?n=1&i=1&u=" + u).text
    r = c.post("/sort/hard/undo", data={"n": "1", "f": "0", "i": "1", "s": "0", "u": u}, follow_redirects=False)
    assert r.status_code == 303 and f"pid={a}" in r.headers["location"] and "n=0" in r.headers["location"]
    assert D.inbox_count(conn) == 2


def test_hard_end_after_twelve(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    post(conn, "a", stype="none")
    r = c.get("/sort/hard?n=12&f=9&i=2&s=1")
    assert "12 done: 9 filed, 2 ignored, 1 skipped" in r.text and "Next 12" in r.text


# -- review fixes --------------------------------------------------------------------------------------------
def test_other_box_path_wins_over_yes(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a = post(conn, "a", stype="places", sbox="Altri posti > Milanazione")
    r = _act(c, a, "file", box_id=str(milan), box_path="Films")  # Enter in the Other box field sends Yes too
    assert r.status_code == 303 and {x["id"] for x in D.boxes_for_post(conn, a)} == {films}


def test_undo_only_touches_this_sessions_last_step(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    old = post(conn, "old")
    BK.file_posts(conn, [old], films)  # filed earlier, elsewhere
    assert c.post("/sort/undo", data={"key": ""}, follow_redirects=False).status_code == 303
    assert c.post("/sort/hard/undo", data={"n": "1"}, follow_redirects=False).status_code == 303
    assert {x["id"] for x in D.boxes_for_post(conn, old)} == {films}  # nothing to undo here: old filing stays
    a = post(conn, "a", stype="none")
    loc = _act(c, a, "ignore").headers["location"]
    u = dict(x.split("=") for x in loc.split("?")[1].split("&"))["u"]
    r = c.post("/sort/hard/undo", data={"n": "1", "f": "0", "i": "1", "s": "0", "u": u}, follow_redirects=False)
    assert "i=0" in r.headers["location"] and D.inbox_count(conn) == 1
    assert {x["id"] for x in D.boxes_for_post(conn, old)} == {films}


def test_page_undo_fixes_counts(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(4)]
    p, form = _page_form(conn, ids[:3], ignore_rest="1")
    loc = c.post("/sort/file", data=form, follow_redirects=False).headers["location"]
    q = dict(x.split("=", 1) for x in loc.split("?")[1].split("&"))
    r = c.post("/sort/undo", data={"key": q["key"], "u": q["u"], "f": q["f"], "i": q["i"], "l": q["l"]},
               follow_redirects=False)
    assert "f=0" in r.headers["location"] and "i=0" in r.headers["location"] and D.inbox_count(conn) == 4


def test_skip_page_moves_to_next_box(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    m = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    f = [post(conn, f"f{i}", stype="films_tv", sbox="Films") for i in range(2)]
    S.skip(conn, m)
    assert S.page(conn, key=f"box:{milan}")["group"]["box_id"] == films
    S.skip(conn, f)
    assert S.page(conn) is None
    S.unskip(conn, "box")  # "Show the skipped ones again"
    assert S.page(conn)["group"]["box_id"] == milan


def test_big_groups_post_the_key_not_thousands_of_ids(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    for i in range(1100):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    html = c.get("/inbox").text
    assert html.count('name="ids"') < 100
    r = c.post("/bulk/ignore", data={"key": f"box:{milan}"}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0
    BK.undo(conn, conn.execute("SELECT MAX(id) FROM batches").fetchone()[0], backup=False)
    r = c.post("/bulk/file", data={"key": f"box:{milan}", "box_id": str(milan)}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0


def test_ignore_keeps_a_kept_mark_on_undo(tmp_path):
    conn, *_ = setup(tmp_path)
    a = post(conn, "a")
    with conn:
        conn.execute("INSERT INTO post_marks (post_id, mark, at) VALUES (?, 'kept', 1)", (a,))
    BK.undo(conn, S.ignore_posts(conn, [a]), backup=False)
    assert conn.execute("SELECT mark FROM post_marks WHERE post_id = ?", (a,)).fetchone()[0] == "kept"


# -- how many posts at a time (the person's own number) --------------------------------------------------------
def test_page_size_is_set_and_remembered(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    for i in range(30):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    assert S.get_size(conn) == 12
    r = c.get("/sort?size=20")
    assert r.text.count('name="ids"') == 20 and 'name="size" value="20"' in r.text and "(2 pages)" in r.text
    assert S.get_size(conn) == 20
    assert c.get("/sort").text.count('name="ids"') == 20  # remembered
    inbox = c.get("/inbox").text
    assert "Sort 20" in inbox and "Check 20 at a time" in inbox and 'name="size" value="20"' in inbox


def test_page_size_is_kept_sensible(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    post(conn, "m", stype="places", sbox="Altri posti > Milanazione")
    for bad, want in (("0", 1), ("-5", 1), ("5000", S.MAX_SIZE), ("abc", 12)):
        S.set_size(conn, 12)
        assert c.get(f"/sort?size={bad}").status_code == 200
        assert S.get_size(conn) == want


def test_both_pages_end_with_a_next_button(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    S.set_size(conn, 5)
    for i in range(8):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    for i in range(8):
        post(conn, f"h{i}", stype="none")
    page_html = c.get("/sort").text
    assert page_html.count('name="ids"') == 5 and "Next 5" in page_html  # skip to the next 5
    assert "Next 5" in c.get("/sort/end?f=1&i=0&l=0").text
    hard = c.get("/sort/hard").text
    assert "1 of 5" in hard and 'name="size" value="5"' in hard
    end = c.get("/sort/hard?n=5&f=5&i=0&s=0").text
    assert "5 done: 5 filed" in end and "Next 5" in end


def test_ignore_all_on_the_page(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, ids[:1])
    assert "Ignore these" in c.get("/sort").text
    r = c.post("/sort/ignore", data=form, follow_redirects=False)
    assert r.status_code == 303 and "i=3" in r.headers["location"] and D.inbox_count(conn) == 0


def test_skipped_posts_do_not_loop(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    p, form = _page_form(conn, [])
    c.post("/sort/skip", data=form)
    page_html = c.get("/sort").text
    assert 'name="ids"' not in page_html and "You skipped 3" in page_html
    assert "Show the skipped ones again" in page_html and "Ignore the 3 skipped" in page_html
    r = c.post("/sort/skipped", data={"what": "box", "do": "ignore"}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0
    BK.undo(conn, conn.execute("SELECT MAX(id) FROM batches").fetchone()[0], backup=False)
    S.skip(conn, ids)
    c.post("/sort/skipped", data={"what": "box", "do": "again"})
    assert c.get("/sort").text.count('name="ids"') == 3


def test_hard_skipped_do_not_loop(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a = post(conn, "a", stype="none")
    _act(c, a, "skip")
    end = c.get("/sort/hard?n=1&s=1").text
    assert "You skipped 1" in end and "Show the skipped ones again" in end
    c.post("/sort/skipped", data={"what": "hard", "do": "again"})
    assert "1 of" in c.get("/sort/hard").text


# -- one card at a time for every To sort post (rounds of the person's number) -------------------------------
def test_one_at_a_time_covers_posts_with_an_ai_box_too(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    S.set_size(conn, 3)
    m = post(conn, "m", stype="places", sbox="Altri posti > Milanazione")
    h = post(conn, "h", stype="none")
    post(conn, "u", done=False)
    assert set(S.hard_queue(conn, "all")) == {m, h} and S.hard_queue(conn) == [h]
    inbox = c.get("/inbox").text
    assert 'formaction="/sort/hard" name="all" value="1"' in inbox and "One at a time" in inbox
    r = c.get("/sort/hard?all=1")
    assert "1 of 3" in r.text and "Yes → Altri posti &gt; Milanazione" in r.text and 'name="all" value="1"' in r.text


def test_one_at_a_time_keeps_its_mode_through_actions(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    S.set_size(conn, 2)
    a = post(conn, "a", stype="places", sbox="Altri posti > Milanazione")
    b = post(conn, "b", stype="places", sbox="Altri posti > Milanazione")
    loc = _act(c, a, "file", box_id=str(milan), all="1").headers["location"]
    assert "all=1" in loc and {x["id"] for x in D.boxes_for_post(conn, a)} == {milan}
    u = loc.split("u=")[1].split("&")[0]
    r = c.post("/sort/hard/undo", data={"n": "1", "f": "1", "i": "0", "s": "0", "u": u, "all": "1"},
               follow_redirects=False)
    assert "all=1" in r.headers["location"] and D.inbox_count(conn) == 2
    loc = _act(c, b, "skip", all="1").headers["location"]
    assert "all=1" in loc
    c.post("/sort/hard/act", data={"pid": str(a), "action": "skip", "n": "1", "all": "1"})
    end = c.get("/sort/hard?all=1&n=2&s=2").text
    assert "You skipped 2" in end and 'value="all"' in end and "Next 2" not in end
    r = c.post("/sort/skipped", data={"what": "all", "do": "again"}, follow_redirects=False)
    assert r.headers["location"] == "/sort/hard?all=1" and "1 of 2" in c.get("/sort/hard?all=1").text


def test_one_at_a_time_skips_left_alone_and_hidden(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    cafes, diy = boxes(conn)
    D.set_leave_alone(conn, cafes, True)
    D.set_hidden(conn, diy, True)
    a = post(conn, "a", stype="places", box=cafes)
    b = post(conn, "b", stype="diy", box=diy)
    assert not {a, b} & set(S.hard_queue(conn, "all"))
