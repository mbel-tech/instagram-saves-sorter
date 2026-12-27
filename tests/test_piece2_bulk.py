"""Sorting the pile in bulk: groups, filing, auto-filing, Instagram rows, multi-select and undo."""
import json
import time

from fastapi.testclient import TestClient

from sorter import bulk as BK
from sorter import db as D
from sorter import settings as ST
from sorter.cards import get_card, save_card
from sorter.web import create_app


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Altri posti', 'places', 'instagram')").lastrowid
        milan = conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Milanazione', 'none', 'instagram', ?)", (places,)).lastrowid
        films = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Films', 'films_tv', 'user')").lastrowid
    return conn, places, milan, films


def post(conn, code, *, stype="", sbox="", newbox="", done=True, box=None, how="instagram"):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', 'me', 1)", (code,)).lastrowid
        if done:
            conn.execute("INSERT INTO analysis (post_id, status, suggested_type, suggested_box, new_box_name) "
                         "VALUES (?, 'done', ?, ?, ?)", (pid, stype, sbox, newbox))
        if box:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, ?)", (pid, box, how))
    return pid


def test_inbox_groups(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    a = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    r1 = post(conn, "r1", stype="none", newbox="Recipes")
    r2 = post(conn, "r2", stype="none", newbox="recipe")
    r3 = post(conn, "r3", stype="none", newbox="Récipes ")
    f = post(conn, "f", stype="films_tv")
    u = post(conn, "u", done=False)
    n = post(conn, "n", stype="none")
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert g[f"box:{milan}"]["count"] == 3 and g[f"box:{milan}"]["title"] == "Put in Altri posti > Milanazione"
    new = [x for x in g.values() if x["kind"] == "new"]
    assert new == [] and g["few"]["ids"] == [r1, r2, r3]  # one idea for 3 posts: under 5, so no new box offered
    assert g["few"]["title"].startswith("Ideas for under 5 posts")
    r4, r5 = post(conn, "r4", stype="none", newbox="Recipes"), post(conn, "r5", stype="none", newbox="Ricette")
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    new = [x for x in g.values() if x["kind"] == "new"]
    assert len(new) == 1 and new[0]["count"] == 5 and "few" not in g  # 5 posts: the new box is offered
    assert g["type:films_tv"]["ids"] == [f] and g["unread"]["ids"] == [u] and g["none"]["ids"] == [n]
    order = [x["kind"] for x in BK.inbox_groups(conn)]
    assert order.index("unread") > order.index("type")  # the actionable groups first


def test_file_into_an_instagram_collection_and_undo(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"m{i}") for i in range(3)]
    bid = BK.file_posts(conn, ids, milan)
    assert D.inbox_count(conn) == 0
    assert {r[0] for r in conn.execute("SELECT how FROM post_collections")} == {"bulk"}
    BK.undo(conn, bid, backup=False)
    assert D.inbox_count(conn) == 3


def test_new_box_and_file(tmp_path):
    conn, *_ = setup(tmp_path)
    ids = [post(conn, f"r{i}") for i in range(2)]
    bid = BK.make_box_and_file(conn, ids, "Recipes", "none")
    box = conn.execute("SELECT id FROM collections WHERE name = 'Recipes'").fetchone()[0]
    assert {b["id"] for b in D.boxes_for_post(conn, ids[0])} == {box}
    BK.undo(conn, bid, backup=False)
    assert conn.execute("SELECT COUNT(*) FROM collections WHERE name = 'Recipes'").fetchone()[0] == 0


def test_instagram_rows_only_hide_and_undo_restores(tmp_path, export_data):
    conn, places, milan, films = setup(tmp_path)
    pid = post(conn, "x", box=places, how="instagram")
    mine = post(conn, "y", box=places, how="bulk")
    bid = BK.take_out_posts(conn, [pid, mine], places)
    assert conn.execute("SELECT COUNT(*) FROM hidden_memberships").fetchone()[0] == 1  # only the Instagram one
    BK.undo(conn, bid, backup=False)
    rows = dict(conn.execute("SELECT post_id, how FROM post_collections").fetchall())
    assert rows == {pid: "instagram", mine: "bulk"}
    assert conn.execute("SELECT COUNT(*) FROM hidden_memberships").fetchone()[0] == 0


def test_move_and_tag_selected(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"p{i}", box=films, how="hand") for i in range(2)]
    BK.move_posts(conn, ids, films, milan)
    assert all({b["id"] for b in D.boxes_for_post(conn, p)} == {milan} for p in ids)
    save_card(conn, ids[0], tags="bar")
    bid = BK.tag_posts(conn, ids, "aperitivo")
    assert get_card(conn, ids[0])["tags"] == "bar, aperitivo"
    BK.undo(conn, bid, backup=False)
    assert get_card(conn, ids[0])["tags"] == "bar"


def test_auto_file_rules(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    good = post(conn, "g", stype="films_tv", sbox="Films")
    wrong_type = post(conn, "w", stype="places", sbox="Films")
    already = post(conn, "a", stype="films_tv", sbox="Films", box=places)
    flagged = post(conn, "f", stype="films_tv", sbox="Films")
    with conn:
        conn.execute('INSERT INTO flags (post_id, "check", created_at) VALUES (?, \'no_name\', 1)', (flagged,))
    assert BK.auto_file_after_read(conn, good, tmp_path)["id"] == films
    for p in (wrong_type, already, flagged):
        assert BK.auto_file_after_read(conn, p, tmp_path) is None
    total, rows, last = BK.auto_filed(conn)
    assert total == 1 and rows[0]["id"] == good and last is not None
    ST.save(tmp_path, auto_file=False)
    other = post(conn, "o", stype="films_tv", sbox="Films")
    assert BK.auto_file_after_read(conn, other, tmp_path) is None


def test_undoing_an_auto_filing_is_remembered(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    pid = post(conn, "g", stype="films_tv", sbox="Films")
    BK.auto_file_after_read(conn, pid, tmp_path)
    BK.undo_one(conn, pid, films)
    assert D.inbox_count(conn) == 1
    assert BK.auto_file_after_read(conn, pid, tmp_path) is None  # not put back by itself


def test_undo_all_from_the_last_run(tmp_path):
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"g{i}", stype="films_tv", sbox="Films") for i in range(3)]
    for p in ids:
        BK.auto_file_after_read(conn, p, tmp_path)
    _, _, last = BK.auto_filed(conn)
    BK.undo(conn, last["id"], backup=False)
    assert D.inbox_count(conn) == 3


def test_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(2)]
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    page = c.get("/inbox").text
    assert "Put in Altri posti &gt; Milanazione (2)" in page and "File 2" in page
    r = c.post("/bulk/file", data={"ids": [str(i) for i in ids], "box_id": str(milan)}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0
    ch = c.get("/changes").text
    assert "Filed 2 into" in ch
    bid = conn.execute("SELECT id FROM batches").fetchone()[0]
    c.post(f"/changes/{bid}/undo")
    assert D.inbox_count(conn) == 2
    assert "undone" in c.get("/changes").text
    group = c.get(f"/inbox/group?key=box:{milan}").text
    assert group.count('name="ids"') == 2
    c.post("/bulk/auto", data={})
    assert ST.load(tmp_path)["auto_file"] is False


def test_keys_on_a_to_sort_post_file_and_open_the_next(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, films = setup(tmp_path)
    a = post(conn, "a", stype="films_tv", sbox="Films")
    with conn:
        conn.execute("UPDATE posts SET saved_at = 2 WHERE id = ?", (a,))
    b = post(conn, "b", stype="films_tv", sbox="Films")
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    page = c.get(f"/posts/{a}").text
    assert 'data-key="1"' in page and "<kbd>S</kbd>" in page
    r = c.post(f"/posts/{a}/accept", data={"action": "box", "collection_id": films, "next": "1"}, follow_redirects=False)
    assert r.headers["location"] == f"/posts/{b}"
    r = c.post("/changes/undo-last", follow_redirects=False)
    assert r.headers["location"] == f"/posts/{a}" and D.inbox_count(conn) == 2


def test_box_page_multi_select(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, films = setup(tmp_path)
    ids = [post(conn, f"p{i}", box=films, how="hand") for i in range(2)]
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    assert 'form="sel"' in c.get(f"/collections/{films}").text
    c.post("/bulk/selected", data={"ids": [str(i) for i in ids], "here": str(films), "action": "out"})
    assert D.inbox_count(conn) == 2
