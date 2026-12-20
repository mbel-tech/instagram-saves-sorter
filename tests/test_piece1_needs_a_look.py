"""Needs a look: checks, flags and answers, where each card field came from, hiding from Instagram collections."""
import json
import sqlite3

from fastapi.testclient import TestClient

from sorter import checks as CK
from sorter import db as D
from sorter.cards import get_card, save_card
from sorter.web import create_app


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Altri posti', 'places', 'instagram')").lastrowid
        films = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Films', 'films_tv', 'user')").lastrowid
        inspo = conn.execute("INSERT INTO collections (name, type, source, leave_alone) VALUES ('Inspo', 'places', 'instagram', 1)").lastrowid
    return conn, places, films, inspo


def post(conn, code, box=None, stype="places", vote=None, fields=None, done=True):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', 'me', 1)", (code,)).lastrowid
        if box:
            src = conn.execute("SELECT source FROM collections WHERE id = ?", (box,)).fetchone()[0]
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, ?)",
                         (pid, box, "instagram" if src == "instagram" else "hand"))
        if done:
            conn.execute("INSERT INTO analysis (post_id, status, suggested_type, comment_vote) VALUES (?, 'done', ?, ?)",
                         (pid, stype, json.dumps(vote) if vote else ""))
    if fields:
        save_card(conn, pid, fields=fields, sources={k: "ai" for k in fields})
    return pid


def open_flags(conn, pid):
    return {(r[0], r[1]) for r in conn.execute('SELECT "check", field FROM flags WHERE post_id = ? AND status = \'open\'', (pid,))}


def test_three_checks(tmp_path):
    conn, places, films, inspo = setup(tmp_path)
    unsure = post(conn, "a", places, vote={"unsure": True, "winner": None, "answers": [["Bar Basso", 3], ["Bar Luce", 3]]})
    wrong = post(conn, "b", places, stype="films_tv", fields={"title": "Heat"})
    noname = post(conn, "c", places, fields={"city": "Milan"})
    fine = post(conn, "d", places, fields={"name": "Bar Basso", "city": "Milan"})
    inbox = post(conn, "e", None, fields={"city": "Milan"})  # still in To sort: not flagged
    for p in (unsure, wrong, noname, fine, inbox):
        CK.run_checks(conn, p)
    assert open_flags(conn, unsure) == {("vote_unsure", "name")}
    assert open_flags(conn, wrong) == {("wrong_box", "")}
    assert open_flags(conn, noname) == {("no_name", "name")}
    assert open_flags(conn, fine) == set() and open_flags(conn, inbox) == set()
    detail = json.loads(conn.execute("SELECT detail FROM flags WHERE post_id = ?", (wrong,)).fetchone()[0])
    assert detail["target"]["id"] == films


def test_left_alone_and_merged_posts_never_get_flags(tmp_path):
    conn, places, films, inspo = setup(tmp_path)
    a = post(conn, "a", inspo, fields={"city": "x"})
    b = post(conn, "b", places, fields={"city": "x"})
    with conn:
        conn.execute("INSERT INTO post_collections (post_id, collection_id) VALUES (?, ?)", (b, inspo))
        c = post(conn, "c", places, fields={"city": "x"})
        conn.execute("INSERT INTO merges (post_id, into_id) VALUES (?, ?)", (c, a))
    for p in (a, b, c):
        CK.run_checks(conn, p)
    assert conn.execute("SELECT COUNT(*) FROM flags").fetchone()[0] == 0


def test_ignored_stays_closed_until_the_value_changes(tmp_path):
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, vote={"unsure": True, "answers": [["A", 2], ["B", 2]]})
    CK.run_checks(conn, pid)
    fid = conn.execute("SELECT id FROM flags").fetchone()[0]
    CK.ignore(conn, fid)
    CK.run_checks(conn, pid)
    assert open_flags(conn, pid) == set()
    with conn:
        conn.execute("UPDATE analysis SET comment_vote = ? WHERE post_id = ?",
                     (json.dumps({"unsure": True, "answers": [["A", 3], ["C", 3]]}), pid))
    CK.run_checks(conn, pid)
    assert open_flags(conn, pid) == {("vote_unsure", "name")}


def test_a_doubt_that_goes_away_closes_by_itself(tmp_path):
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, fields={"city": "Milan"})
    CK.run_checks(conn, pid)
    assert open_flags(conn, pid) == {("no_name", "name")}
    save_card(conn, pid, fields={"city": "Milan", "name": "Bar Basso"}, sources={"name": "you"})
    CK.run_checks(conn, pid)
    assert open_flags(conn, pid) == set()


def test_fix_and_its_right_make_the_field_yours(tmp_path):
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, vote={"unsure": True, "answers": [["Bar Basso", 3], ["Bar Luce", 3]]},
               fields={"name": "Bar Basso", "city": "Milan"})
    CK.run_checks(conn, pid)
    fid = conn.execute("SELECT id FROM flags").fetchone()[0]
    CK.fix(conn, fid, "Bar Luce")
    card = get_card(conn, pid)
    assert card["fields"]["name"] == "Bar Luce" and card["sources"]["name"] == "you"
    other = post(conn, "b", places, vote={"unsure": True, "answers": [["X", 2], ["Y", 2]]}, fields={"name": "X", "city": "Milan"})
    CK.run_checks(conn, other)
    fid2 = conn.execute("SELECT id FROM flags WHERE post_id = ?", (other,)).fetchone()[0]
    CK.its_right(conn, fid2)
    assert get_card(conn, other)["sources"]["name"] == "you"


def test_ignore_all_of_a_kind(tmp_path):
    conn, places, *_ = setup(tmp_path)
    ids = [post(conn, f"p{i}", places, fields={"city": "x"}) for i in range(3)]
    for p in ids:
        CK.run_checks(conn, p)
    assert CK.ignore_all(conn, "no_name") == 3
    assert CK.open_total(conn) == 0


def test_move_out_of_an_instagram_collection_hides_and_import_does_not_bring_it_back(tmp_path, export_data):
    from sorter.export_parser import CollectionEntry, ExportData, SavedPost
    from sorter.importer import import_export
    conn, places, films, _ = setup(tmp_path)
    pid = post(conn, "abc", places, stype="films_tv", fields={"title": "Heat"})
    CK.run_checks(conn, pid)
    fid = conn.execute("SELECT id FROM flags").fetchone()[0]
    CK.move(conn, fid, films)
    boxes = {b["id"] for b in D.boxes_for_post(conn, pid)}
    assert boxes == {films}
    assert CK.hidden_from(conn, pid) == [{"id": places, "name": "Altri posti"}]
    p = SavedPost("abc", "u", "me", 1)
    import_export(conn, ExportData([p], [CollectionEntry("Altri posti", None, [p])]))
    assert {b["id"] for b in D.boxes_for_post(conn, pid)} == {films}
    CK.unhide(conn, pid, places)
    assert {b["id"] for b in D.boxes_for_post(conn, pid)} == {films, places}


def test_upgrade_marks_sources(tmp_path):
    dbp = tmp_path / "library.db"
    old = sqlite3.connect(dbp)
    old.executescript(D.SCHEMA_V1 + D.MIGRATE_V2 + D.MIGRATE_V3 + D.MIGRATE_V4 + D.MIGRATE_V5 + D.MIGRATE_V6
                      + "PRAGMA user_version = 6;")
    old.execute("INSERT INTO posts (id, shortcode, url, imported_at) VALUES (1, 'a', 'u', 1), (2, 'b', 'u', 1)")
    old.execute("INSERT INTO analysis (post_id, status) VALUES (1, 'done')")
    old.execute("""INSERT INTO cards (post_id, fields) VALUES (1, '{"name": "X", "lat": "1", "status": "been"}'),
                   (2, '{"name": "Y"}')""")
    old.commit()
    old.close()
    conn = D.connect(dbp)
    assert get_card(conn, 1)["sources"] == {"name": "ai", "lat": "lookup", "status": "you"}
    assert get_card(conn, 2)["sources"] == {"name": "you"}


def test_reading_marks_ai_and_comments(tmp_path):
    from sorter import extract as X
    from sorter import fetch as F
    from sorter import pipeline as PL
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, done=False)
    save_card(conn, pid, fields={"city": "Oslo"}, sources={"city": "you"})
    st = PL.Stages(fetch=lambda c, u, w: F.Fetched(caption="x", comments=[{"id": "1", "text": "Bar Basso"},
                                                                           {"id": "2", "text": "Bar Basso!"}]),
                   ocr=lambda imgs: "", media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t",
                   extract=lambda req: X.Extraction(suggested_type="places", fields={"city": "Milan", "address": "Via Plinio"},
                                                    named_in_post=False,
                                                    comment_answers=[{"answer": "Bar Basso", "comment_ids": ["1", "2"]}]))
    assert PL.understand_post(conn, pid, st)["ok"]
    card = get_card(conn, pid)
    assert card["fields"]["city"] == "Oslo" and card["sources"]["city"] == "you"  # yours is never overwritten
    assert card["sources"]["address"] == "ai" and card["sources"]["name"] == "comments"


def test_place_check_results_become_flags_and_confirmed_marks(tmp_path):
    from sorter import placecheck as PC
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, fields={"name": "Bar Basso", "city": "Milan", "address": "Via Plinio 39"})
    PC.check_post(conn, pid, checker=lambda f: {"status": "differs", "found_address": "Via Plinio 40, Milano",
                                                 "source": "openstreetmap", "url": "", "note": "", "lat": None,
                                                 "lon": None})
    assert open_flags(conn, pid) == {("address_differs", "address")}
    other = post(conn, "b", places, fields={"name": "Bar Luce", "city": "Milan"})
    PC.check_post(conn, other, checker=lambda f: {"status": "confirmed", "found_address": "x", "source": "openstreetmap",
                                                   "url": "", "note": "", "lat": 45.1, "lon": 9.2})
    card = get_card(conn, other)
    assert card["sources"]["name"] == "confirmed" and card["sources"]["lat"] == "confirmed"


def test_pages_and_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, films, _ = setup(tmp_path)
    pid = post(conn, "abc", places, stype="films_tv", fields={"title": "Heat"})
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    for _ in range(100):  # the first catch-up pass runs in the background
        if CK.open_total(conn):
            break
        import time
        time.sleep(0.02)
    page = c.get("/needs-a-look").text
    assert "Maybe in the wrong box (1)" in page and "Move to Films" in page
    assert "Needs a look (1)" in c.get("/").text
    post_page = c.get(f"/posts/{pid}").text
    assert "guessed" in post_page and "Move to Films" in post_page
    fid = conn.execute("SELECT id FROM flags").fetchone()[0]
    r = c.post(f"/flags/{fid}/move", data={"target_id": films}, follow_redirects=False)
    assert r.status_code == 303
    assert "Taken out of Altri posti" in c.get(f"/posts/{pid}").text
    c.post(f"/posts/{pid}/card", data={"summary": "", "f_title": "Heat (1995)"})
    assert get_card(conn, pid)["sources"]["title"] == "you"
    assert c.post("/needs-a-look/ignore-all", data={"check": "bogus"}).status_code == 400


def test_phone_copy_lists_guessed_fields(tmp_path):
    from sorter.publish.snapshot import build_snapshot
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, fields={"name": "Bar Basso", "address": "Via Plinio"})
    save_card(conn, pid, sources={"name": "confirmed"})
    snap = build_snapshot(conn, hidden_boxes=[], now=1)
    assert snap.cards[pid]["guessed"] == ["address"]
