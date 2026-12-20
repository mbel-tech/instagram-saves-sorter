"""The phone's To sort deck: what goes up (data/phone/tosort.json) and what the PC does with the answers."""
import json
import time

from sorter import bulk as BK
from sorter import db as D
from sorter import sorting as S
from sorter import taps as TP
from sorter.publish.snapshot import build_snapshot
from sorter.publish.tosort_deck import deck
from tests.test_piece2_bulk import post, setup
from tests.test_piece8_taps import Wrangler

MILAN = "Altri posti > Milanazione"


def make_deck(conn, tmp_path, hidden=(), size=50):
    snap = build_snapshot(conn, hidden_boxes=list(hidden), now=int(time.time()))
    (tmp_path / "thumbs").mkdir(exist_ok=True)
    return deck(conn, snap, tmp_path / "thumbs", size=size)


def test_deck_holds_put_in_box_posts_biggest_group_first(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    m = [post(conn, f"m{i}", stype="places", sbox=MILAN) for i in range(3)]
    f = post(conn, "f", stype="films_tv", sbox="Films")
    post(conn, "new", stype="none", newbox="Skincare")
    post(conn, "unread", done=False)
    post(conn, "inside", stype="places", sbox=MILAN, box=milan)
    d = make_deck(conn, tmp_path)
    assert [p["id"] for p in d["posts"]] == [*m, f]
    assert d["left"] == 4 and d["view"] == "deck"
    first = d["posts"][0]
    assert first["box"] == {"id": milan, "path": MILAN}
    assert first["url"].startswith("https://www.instagram.com/")


def test_deck_size_and_skipped_posts(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox=MILAN) for i in range(6)]
    S.skip(conn, ids[:2])
    d = make_deck(conn, tmp_path, size=3)
    assert [p["id"] for p in d["posts"]] == ids[2:5]
    assert d["left"] == 4


def test_deck_never_offers_leave_alone_hidden_or_off_phone_boxes(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    with conn:
        alone = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Poster inspo', 'places', 'user')").lastrowid
        hide = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Stuff', 'places', 'user')").lastrowid
        offp = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Secret spots', 'places', 'user')").lastrowid
        cafes = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Cafes', 'places', 'user')").lastrowid
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hide, True)
    for b in (alone, hide, offp, cafes):  # make each one big, so it would be a chip
        for i in range(3):
            post(conn, f"in{b}-{i}", box=b, how="hand")
    post(conn, "a", stype="places", sbox="Poster inspo")
    post(conn, "h", stype="places", sbox="Stuff")
    post(conn, "o", stype="places", sbox="Secret spots")
    ok = post(conn, "m", stype="places", sbox=MILAN)
    d = make_deck(conn, tmp_path, hidden=[offp])
    assert [p["id"] for p in d["posts"]] == [ok]
    text = json.dumps(d)
    for name in ("Poster inspo", "Stuff", "Secret spots"):
        assert name not in text
    chips = {c["id"] for c in d["posts"][0]["chips"]}
    assert cafes in chips and chips <= {cafes, places}


# -- the answers coming back -----------------------------------------------------------------------------------
def collect(conn, taps):
    return TP.collect(conn, "my-saves", runner=Wrangler(taps))


def test_file_answers_go_in_one_batch_per_box_and_undo(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    a, b = post(conn, "a", stype="places", sbox=MILAN), post(conn, "b", stype="places", sbox=MILAN)
    t = int(time.time())
    res = collect(conn, [{"k": "file", "p": a, "t": t, "v": str(milan)}, {"k": "file", "p": b, "t": t + 1, "v": str(milan)}])
    assert res["applied"] == 2 and res["error"] == ""
    assert D.inbox_count(conn) == 0
    rows = conn.execute("SELECT id, label FROM batches").fetchall()
    assert len(rows) == 1 and rows[0][1] == 'From the phone: filed 2 into "Milanazione"'
    BK.undo(conn, rows[0][0], backup=False)
    assert D.inbox_count(conn) == 2


def test_ignore_and_skip_answers(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    a, b = post(conn, "a", stype="places", sbox=MILAN), post(conn, "b", stype="places", sbox=MILAN)
    t = int(time.time())
    res = collect(conn, [{"k": "sortignore", "p": a, "t": t}, {"k": "sortskip", "p": b, "t": t}])
    assert res["applied"] == 2
    assert conn.execute("SELECT mark FROM post_marks WHERE post_id = ?", (a,)).fetchone()[0] == "let_go"
    assert conn.execute("SELECT label FROM batches").fetchone()[0] == "From the phone: ignored 1"
    assert conn.execute("SELECT 1 FROM sort_skips WHERE post_id = ?", (b,)).fetchone()
    assert [p["id"] for p in make_deck(conn, tmp_path)["posts"]] == []


def test_newest_answer_for_a_post_wins(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    a = post(conn, "a", stype="places", sbox=MILAN)
    t = int(time.time())
    collect(conn, [{"k": "sortignore", "p": a, "t": t + 2}, {"k": "file", "p": a, "t": t, "v": str(milan)}])
    assert D.inbox_count(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM post_collections WHERE post_id = ?", (a,)).fetchone()[0] == 0


def test_answers_refused_for_leave_alone_hidden_and_moved_posts(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    with conn:
        alone = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Studio inspo', 'none', 'user')").lastrowid
        hide = conn.execute("INSERT INTO collections (name, type, source) VALUES ('??', 'none', 'user')").lastrowid
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hide, True)
    a = post(conn, "a", stype="places", sbox=MILAN)
    filed = post(conn, "f", stype="places", sbox=MILAN, box=films, how="hand")
    in_alone = post(conn, "x", box=alone, how="hand")
    t = int(time.time())
    assert TP.apply(conn, {"k": "file", "p": a, "t": t, "v": str(alone)}) == "left alone"
    assert TP.apply(conn, {"k": "file", "p": a, "t": t, "v": str(hide)}) == "left alone"
    assert TP.apply(conn, {"k": "file", "p": a, "t": t, "v": "99999"}) == "no such box"
    assert TP.apply(conn, {"k": "file", "p": a, "t": t, "v": "x"}) == "unreadable"
    assert TP.apply(conn, {"k": "sortignore", "p": filed, "t": t}) == "no longer in To sort"
    assert TP.apply(conn, {"k": "sortignore", "p": in_alone, "t": t}) == "left alone"
    assert D.inbox_count(conn) == 1
    assert conn.execute("SELECT COUNT(*) FROM post_marks").fetchone()[0] == 0


def test_write_site_puts_the_deck_up(tmp_path):
    from sorter.publish.site import write_site
    conn, places, milan, films = setup(tmp_path)
    post(conn, "a", stype="places", sbox=MILAN)
    data = tmp_path / "data"
    data.mkdir()
    write_site(conn, data, tmp_path / "site")
    d = json.loads((tmp_path / "site" / "data" / "phone" / "tosort.json").read_text(encoding="utf-8"))
    idx = json.loads((tmp_path / "site" / "data" / "phone" / "index.json").read_text(encoding="utf-8"))
    assert len(d["posts"]) == 1 and idx["tosort"] == {"count": 1, "left": 1}
