"""To sort: presses wait in a queue on the page, and Apply does them all in one go."""
from fastapi.testclient import TestClient

from sorter import bulk as BK
from sorter import db as D
from sorter import sorting as S
from sorter.web import create_app
from tests.test_piece2_bulk import post, setup


def web(tmp_path):
    conn, *boxes = setup(tmp_path)
    return TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765"), conn, *boxes


def in_box(conn, box):
    return {r[0] for r in conn.execute("SELECT post_id FROM post_collections WHERE collection_id = ?", (box,))}


def test_apply_does_every_change_with_its_own_undo(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    m, f, r, x = ([post(conn, f"{k}{i}") for i in range(2)] for k in "mfrx")
    out = c.post("/bulk/apply", json={"items": [
        {"do": "file", "ids": m, "box_id": str(milan)},
        {"do": "ignore", "ids": x},
        {"do": "new", "ids": r, "name": "Recipes", "type": "none"},
        {"do": "same", "ids": f, "name": "Movies to see", "box_id": str(films)}]}).json()
    assert out["problems"] == [] and len(out["done"]) == 4
    assert out["done"][:2] == ['Filed 2 into "Milanazione"', "Ignored 2"]
    assert in_box(conn, milan) == set(m) and in_box(conn, films) == set(f) and D.inbox_count(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 4
    bid = conn.execute("SELECT id FROM batches WHERE kind = 'ignore'").fetchone()[0]
    BK.undo(conn, bid, backup=False)  # one change goes back, the others stay
    assert D.inbox_count(conn) == 2 and in_box(conn, milan) == set(m)


def test_only_the_posts_seen_when_pressed_are_filed(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    seen = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(2)]
    later = post(conn, "later", stype="places", sbox="Altri posti > Milanazione")
    S.apply_queue(conn, [{"do": "file", "ids": seen, "box_id": milan}])
    assert in_box(conn, milan) == set(seen) and later not in in_box(conn, milan)


def test_one_bad_change_does_not_stop_the_others(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a, b, d = post(conn, "a"), post(conn, "b"), post(conn, "d")
    out = S.apply_queue(conn, [
        {"do": "file", "ids": [a], "box_id": 9999, "label": "File 1 post in Gone"},
        {"do": "new", "ids": [a], "name": " ", "label": "No name"},
        {"do": "file", "ids": [a], "label": "No box"},
        {"do": "dance", "ids": [a]},
        {"do": "file", "ids": [b], "box_id": films},
        {"do": "ignore", "ids": [b], "label": "Too late"},
        {"do": "ignore", "ids": [d]}])
    assert out["done"] == ['Filed 1 into "Films"', "Ignored 1"] and len(out["problems"]) == 5
    assert out["problems"][0].startswith("File 1 post in Gone: ")
    assert {p["id"] for p in D.list_posts(conn, None)} == {a}


def test_leave_alone_and_hidden_boxes_are_never_touched(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    inside_alone, inside_hidden = post(conn, "al", box=films), post(conn, "hi", box=places)
    free = post(conn, "free")
    D.set_leave_alone(conn, films, True)
    D.set_hidden(conn, places, True)
    before = conn.execute("SELECT COUNT(*) FROM post_collections").fetchone()[0]
    out = S.apply_queue(conn, [
        {"do": "ignore", "ids": [inside_alone, inside_hidden]},
        {"do": "file", "ids": [free], "box_id": films},
        {"do": "same", "ids": [free], "name": "x", "box_id": films},
        {"do": "file", "ids": [free], "box_id": places}])
    assert out["done"] == [] and len(out["problems"]) == 4
    assert conn.execute("SELECT COUNT(*) FROM post_collections").fetchone()[0] == before
    assert conn.execute("SELECT COUNT(*) FROM post_marks").fetchone()[0] == 0


def test_auto_filed_undo_can_wait_too(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a, b = post(conn, "a"), post(conn, "b")
    for pid in (a, b):
        D.add_to_box(conn, pid, films, how="auto")
        BK.record_auto(conn, pid, films)
    run = conn.execute("SELECT id FROM batches WHERE kind = 'auto'").fetchone()[0]
    assert S.apply_queue(conn, [{"do": "undo_one", "post_id": a, "box_id": films}])["problems"] == []
    assert in_box(conn, films) == {b}
    out = c.post("/bulk/apply", json={"items": [{"do": "undo_run", "batch_id": str(run)}]}).json()
    assert out["problems"] == [] and in_box(conn, films) == set()
    mine = BK.file_posts(conn, [a], films)  # only auto-filing runs can be undone this way
    assert S.apply_queue(conn, [{"do": "undo_run", "batch_id": mine}])["done"] == []


def test_very_big_queue_fits_and_page_carries_the_ids(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(3)]
    html = c.get("/inbox").text
    assert f'"box:{milan}": {ids}' in html and 'id="apply"' in html
    padded = ids + list(range(10**6, 10**6 + 150_000))  # over the 1 MB a form field may hold
    assert c.post("/bulk/apply", json={"items": [{"do": "ignore", "ids": padded}]}).json()["done"] == ["Ignored 3"]


def test_apply_refuses_other_websites(tmp_path):
    c, conn, *_ = web(tmp_path)
    pid = post(conn, "a")
    r = c.post("/bulk/apply", json={"items": [{"do": "ignore", "ids": [pid]}]}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and D.inbox_count(conn) == 1


# -- the same queue on Sort, One at a time and an opened group -----------------------------------------------
def test_sort_next_leaves_queued_posts_out_and_changes_nothing(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione") for i in range(14)]
    first = S.page(conn)["ids"]
    html = c.post("/sort/next", json={"exclude": first, "key": f"box:{milan}"}).text
    left = set(ids) - set(first)
    assert html.count('name="ids"') == 2 and all(f'name="ids" value="{i}"' in html for i in left)
    assert "2 left for this box" in html
    assert 'data-done="1"' in c.post("/sort/next", json={"exclude": ids}).text
    assert "Done for now" in c.post("/sort/next", json={"end": 1}).text
    assert D.inbox_count(conn) == 14 and conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0


def test_next_card_leaves_queued_posts_out(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    ids = [post(conn, f"h{i}", stype="none") for i in range(3)]
    order = S.hard_queue(conn)
    html = c.post("/sort/hard/next", json={"exclude": order[:1], "n": 1}).text
    assert "2 of 12" in html and f'data-ids="[{order[1]}]"' in html
    html = c.post("/sort/hard/next", json={"exclude": [], "n": 0, "pid": order[2]}).text  # Take back: that card again
    assert f'data-ids="[{order[2]}]"' in html
    assert 'data-done="1"' in c.post("/sort/hard/next", json={"exclude": ids, "n": 3}).text
    assert 'data-done="1"' in c.post("/sort/hard/next", json={"exclude": [], "end": 1}).text
    assert D.inbox_count(conn) == 3


def test_apply_a_sort_page_with_left_out_posts(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a, b, d, e = (post(conn, x) for x in "abde")
    out = S.apply_queue(conn, [{"do": "file", "ids": [a], "box_id": films, "rest": [b], "rest_do": "ignore"},
                               {"do": "file", "ids": [d], "box_id": films, "rest": [e], "rest_do": "skip"}])
    assert out == {"done": ['Filed 1 into "Films", ignored 1', 'Filed 1 into "Films", skipped 1'], "problems": []}
    assert in_box(conn, films) == {a, d} and {p["id"] for p in D.list_posts(conn, None)} == {e}
    assert conn.execute("SELECT post_id FROM sort_skips").fetchall()[0][0] == e


def test_a_card_counts_as_filed_by_hand(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    a, b = post(conn, "a"), post(conn, "b")
    S.apply_queue(conn, [{"do": "file", "how": "hand", "ids": [a], "box_id": films}, {"do": "skip", "ids": [b]}])
    assert conn.execute("SELECT how FROM post_collections WHERE post_id = ?", (a,)).fetchone()[0] == "hand"
    assert conn.execute("SELECT label FROM batches").fetchone()[0] == 'Filed into "Films"'


def test_next_pages_never_show_leave_alone_or_hidden_posts(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    alone, hid = post(conn, "alone1", stype="films_tv", sbox="Films", box=films), post(conn, "hid1", stype="none", box=places)
    D.set_leave_alone(conn, films, True)
    D.set_hidden(conn, places, True)
    for url, body in (("/sort/next", {}), ("/sort/hard/next", {"all": 1, "pid": alone}), ("/sort/hard/next", {"pid": hid})):
        assert 'data-ids="[]"' in c.post(url, json={"exclude": [], **body}).text


def test_every_sort_page_has_the_queue(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    post(conn, "m", stype="places", sbox="Altri posti > Milanazione")
    for url in ("/inbox", "/sort", "/sort/hard?all=1", f"/inbox/group?key=box:{milan}", "/sort/end"):
        assert c.get(url).text.count('id="apply"') == 1, url


def test_groups_are_listed_once_and_buttons_stay_on_screen(tmp_path):
    c, conn, places, milan, films = web(tmp_path)
    for i in range(3):
        post(conn, f"m{i}", stype="places", sbox="Altri posti > Milanazione")
    inbox = c.get("/inbox").text
    assert inbox.count(f'data-item="g:box:{milan}"') == 1 and f"/sort?key=box%3A{milan}" in inbox
    for url in ("/sort", f"/inbox/group?key=box:{milan}"):
        html = c.get(url).text
        assert 'class="row acts"' in html and html.count('<label class="pick">') == 3, url
