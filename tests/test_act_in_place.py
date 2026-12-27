"""Presses that don't reload the page: the "Move to…" picker, its Undo, statuses, answers, and what stays out of it."""
import json
import re

from sorter import bulk as BK
from sorter import db as D
from tests.test_page_layout import web
from tests.test_piece1_needs_a_look import post

J = {"Accept": "application/json"}


def boxes(conn, pid):
    return {b["name"] for b in D.boxes_for_post(conn, pid)}


def undo(c, answer):
    for url, data in answer["undo"]:
        assert c.post(url, data=data, headers=J).status_code == 200


def test_move_is_one_press_with_undo_and_new_counts(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places)
    a = c.post("/bulk/selected", data={"action": "move", "here": places, "target": films, "idlist": f"{pid}"}, headers=J)
    assert a.status_code == 200 and a.json()["gone"] == [pid]
    assert boxes(conn, pid) == {D.get_collection(conn, films)["name"]}
    assert a.json()["counts"]["boxes"][str(films)] == 1 and a.json()["text"].startswith("Moved ")
    undo(c, a.json())
    assert boxes(conn, pid) == {D.get_collection(conn, places)["name"]}


def test_moving_from_a_box_page_takes_the_post_out_of_the_box_inside_it_too(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    sub = D.create_subbox(conn, places, "Bergen")
    pid = post(conn, "a", sub)
    data = {"here": places, "idlist": f"{pid}"}
    a = c.post("/bulk/selected", data={**data, "action": "move", "target": films}, headers=J).json()
    assert a["gone"] == [pid] and boxes(conn, pid) == {D.get_collection(conn, films)["name"]}
    undo(c, a)
    assert boxes(conn, pid) == {"Bergen"}
    a = c.post("/bulk/selected", data={**data, "action": "out"}, headers=J).json()
    assert a["gone"] == [pid] and boxes(conn, pid) == set()
    undo(c, a)
    a = c.post("/bulk/selected", data={"here": sub, "idlist": f"{pid}", "action": "move", "target": places}, headers=J).json()
    assert boxes(conn, pid) == {D.get_collection(conn, places)["name"]} and a["gone"] == [pid]


def test_more_than_a_thousand_ticked_posts_fit_in_one_press(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places)
    ids = ",".join(str(i) for i in [pid, *range(5000, 6200)])
    a = c.post("/bulk/selected", data={"action": "tag", "tag": "x", "here": places, "idlist": f"{pid}"}, headers=J)
    assert a.status_code == 200
    assert c.post("/bulk/selected", data={"action": "out", "here": places, "idlist": ids}, headers=J).status_code == 200
    assert boxes(conn, pid) == set()


def test_leave_alone_and_hidden_boxes_stay_out_of_the_picker(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    secret = D.create_box(conn, "Secret", "none")
    D.set_hidden(conn, secret, True)
    shown = post(conn, "a", places)
    alone = post(conn, "b", inspo, done=False)
    hidden = post(conn, "h", secret, done=False)
    offered = {b["id"] for b in c.get("/boxes.json").json()}
    assert places in offered and films in offered and inspo not in offered and secret not in offered
    for target in (inspo, secret):  # the server says no as well, not only the list
        r = c.post("/bulk/selected", data={"action": "move", "here": places, "target": target, "idlist": f"{shown}"}, headers=J)
        assert r.status_code == 400 and boxes(conn, shown) == {D.get_collection(conn, places)["name"]}
    for pid in (alone, hidden):  # adding from search leaves them where they are
        a = c.post("/bulk/selected", data={"action": "add", "here": 0, "target": films, "idlist": f"{pid}"}, headers=J).json()
        assert not a["undo"] and len(boxes(conn, pid)) == 1
        assert "data-move=" not in re.sub(r"<script>.*?</script>", "", c.get(f"/posts/{pid}").text, flags=re.S)
    page = re.sub(r"<script>.*?</script>", "", c.get(f"/collections/{inspo}").text, flags=re.S)
    assert "data-move=" not in page


def test_a_left_alone_box_inside_a_box_keeps_its_posts(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    sub = D.create_subbox(conn, places, "Mood board")
    D.set_leave_alone(conn, sub, True)
    pid = post(conn, "a", sub, done=False)
    page = c.get(f"/collections/{places}").text
    assert f'id="post-{pid}"' in page and f'data-move="{pid}"' not in page and f'name="ids" value="{pid}"' not in page
    a = c.post("/bulk/selected", data={"action": "move", "here": places, "target": films, "idlist": f"{pid}"}, headers=J).json()
    assert boxes(conn, pid) == {"Mood board"} and a["gone"] == []
    c.post("/bulk/selected", data={"action": "out", "here": places, "idlist": f"{pid}"}, headers=J)
    assert boxes(conn, pid) == {"Mood board"}


def test_search_results_say_their_box_and_can_be_moved(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places, fields={"name": "Lamp bar"})
    BK.add_posts(conn, [pid], films)
    page = c.get("/search?q=lamp").text
    assert f'In <a href="/collections/{films}">' in page or f'<a href="/collections/{films}">' in page
    assert f'data-move="{pid}" data-from="0"' in page  # in two boxes: added to a third, not guessed
    BK.take_out_posts(conn, [pid], films)
    assert f'data-move="{pid}" data-from="{places}"' in c.get("/search?q=lamp").text


def test_a_mistake_is_said_in_words_and_changes_nothing(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places)
    r = c.post("/bulk/selected", data={"action": "move", "here": places, "target": 0, "idlist": f"{pid}"}, headers=J)
    assert r.status_code == 400 and r.json()["detail"] == "Pick the box to move to."
    assert len(boxes(conn, pid)) == 1


def test_taking_a_post_out_of_an_instagram_collection_can_be_undone(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places)
    with conn:
        conn.execute("UPDATE post_collections SET how = 'instagram' WHERE post_id = ?", (pid,))
    a = c.post(f"/posts/{pid}/boxes", data={"collection_id": places, "action": "remove"}, headers=J).json()
    assert boxes(conn, pid) == set()
    undo(c, a)
    assert len(boxes(conn, pid)) == 1
    assert not conn.execute("SELECT 1 FROM hidden_memberships").fetchone()


def test_a_status_pressed_again_is_cleared(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places)
    assert c.post(f"/posts/{pid}/status", data={"status": "been"}, headers=J).json()["status"] == "been"
    assert 'name="status" value="" data-word="been"' in c.get(f"/posts/{pid}").text
    assert c.post(f"/posts/{pid}/status", data={"status": ""}, headers=J).json()["status"] == ""
    fields = json.loads(conn.execute("SELECT fields FROM cards WHERE post_id = ?", (pid,)).fetchone()[0])
    assert not fields.get("status")


def test_answers_can_be_taken_back(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    a, b = (post(conn, k, places, fields={"name": "Lulu", "city": "Lisbon"}) for k in "ab")
    assert "Duplicates (1)" in c.get("/").text
    r = c.post("/duplicates/dismiss", data={"ids": [a, b]}, headers=J).json()
    assert "Duplicates (0)" in c.get("/").text
    undo(c, r)
    assert "Duplicates (1)" in c.get("/").text
    r = c.post("/duplicates/merge", data={"ids": [a, b], "keep": a}, headers=J).json()
    undo(c, r)
    assert "Duplicates (1)" in c.get("/").text
    r = c.post(f"/still-want/{a}/letgo", headers=J).json()
    assert conn.execute("SELECT COUNT(*) FROM post_marks").fetchone()[0] == 1
    undo(c, r)
    assert conn.execute("SELECT COUNT(*) FROM post_marks").fetchone()[0] == 0
    r = c.post(f"/spot-check/{a}/right", data={"kind": "places"}, headers=J).json()
    undo(c, r)
    assert conn.execute("SELECT COUNT(*) FROM spot_checks").fetchone()[0] == 0


def test_every_page_says_when_the_sorter_is_reading(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    assert c.get("/busy").json() == {"text": ""}
    assert re.search(r'<a id="running"[^>]* hidden>', c.get("/stats").text)
