"""Boxes left alone (book inspo boards) are never read by AI or checked for duplicates; city collections
can be moved under a places box; Claude is told which boxes a post is in."""
from fastapi.testclient import TestClient

from sorter import db as D, dupes, extract as X, pipeline as P
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.web import create_app


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def test_schema_v4_has_leave_alone():
    assert D.SCHEMA_VERSION >= 4


def test_left_alone_posts_skipped_by_ai_queue(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    D.set_leave_alone(conn, boxes["Workouts"], True)
    q = P.batch_queue(conn)
    assert ids["ABC123"] not in q  # only in Workouts
    assert ids["DEF456"] in q and ids["GHI789"] in q  # also in Cafés / in the To sort inbox
    assert ids["ABC123"] in D.left_alone_posts(conn)
    D.set_leave_alone(conn, boxes["Workouts"], False)
    assert ids["ABC123"] in P.batch_queue(conn)


def test_leave_alone_is_inherited_by_sub_boxes(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    sub = D.create_subbox(conn, boxes["Workouts"], "Legs")
    D.add_to_box(conn, ids["GHI789"], sub)
    D.set_leave_alone(conn, boxes["Workouts"], True)
    assert ids["GHI789"] in D.left_alone_posts(conn) and ids["GHI789"] not in P.batch_queue(conn)
    assert D.is_left_alone(conn, sub)


def test_left_alone_posts_not_in_duplicates(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    for code in ("ABC123", "GHI789"):
        save_card(conn, ids[code], fields={"title": "Dune"})
    D.set_collection_type(conn, boxes["Workouts"], "films_tv")
    D.add_to_box(conn, ids["GHI789"], boxes["Workouts"])
    assert dupes.find_duplicates(conn)
    D.set_leave_alone(conn, boxes["Workouts"], True)
    assert dupes.find_duplicates(conn) == []


def test_claude_is_told_the_posts_boxes():
    req = X.build_request(author="a", caption="c", in_boxes=["Altri posti › Bergen"])
    text = req["messages"][0]["content"][-1]["text"]
    assert "This post is saved in: Altri posti › Bergen" in text
    assert "city" in X.SYSTEM.lower() and "box" in X.SYSTEM.lower()


def test_web_leave_alone_and_move(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    c = TestClient(create_app(tmp_path / "lib.db"), base_url="http://127.0.0.1:8765")
    page = c.get(f"/collections/{boxes['Workouts']}").text
    assert "Leave alone" in page and "Move this box into" in page
    assert c.post(f"/collections/{boxes['Workouts']}/leave-alone", data={"on": "on"},
                  follow_redirects=False).status_code == 303
    assert D.is_left_alone(conn, boxes["Workouts"])
    c.post(f"/collections/{boxes['Workouts']}/leave-alone", data={"on": ""})
    assert not D.is_left_alone(conn, boxes["Workouts"])
    # a city collection goes inside the places box and takes its type
    D.set_collection_type(conn, boxes["Workouts"], "places")
    assert c.post(f"/collections/{boxes['Cafés']}/move", data={"parent_id": boxes["Workouts"]},
                  follow_redirects=False).status_code == 303
    assert D.get_collection(conn, boxes["Cafés"])["parent_id"] == boxes["Workouts"]
    assert D.effective_type(conn, boxes["Cafés"]) == "places"
    assert c.post(f"/collections/{boxes['Workouts']}/move", data={"parent_id": boxes["Cafés"]}).status_code == 400
    assert c.post(f"/collections/{boxes['Cafés']}/move", data={"parent_id": 0}).status_code == 200
    assert D.get_collection(conn, boxes["Cafés"])["parent_id"] is None
    assert c.post(f"/collections/{boxes['Cafés']}/move", data={"parent_id": 99999}).status_code == 404
    assert c.post(f"/collections/{boxes['Cafés']}/leave-alone", data={"on": "on"},
                  headers={"origin": "https://evil.example"}).status_code == 403
