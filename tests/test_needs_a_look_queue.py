"""Needs a look: answers wait in the queue on the page, and Apply does them all in one go."""
import json

from fastapi.testclient import TestClient

from sorter import checks as CK
from sorter import db as D
from sorter import tidy as TD
from sorter.cards import get_card, save_card
from sorter.web import create_app
from tests.test_piece1_needs_a_look import open_flags, post, setup


def web(tmp_path):
    conn, *boxes = setup(tmp_path)
    return TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765"), conn, *boxes


def flag(conn, pid):
    CK.run_checks(conn, pid)
    f = next(f for g in CK.groups(conn) for f in g["flags"] if f["post_id"] == pid)
    return {"do": "flag", "flag_id": f["id"], "sig": f["sig"], "label": f"doubt {f['id']}"}


def apply(c, *items):
    r = c.post("/bulk/apply", json={"items": list(items)})
    assert r.status_code == 200, r.text
    return r.json()


def test_answers_are_applied_together(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    fix, right, move, ignore = (post(conn, "a", places, fields={"city": "Milan"}), post(conn, "b", places, fields={"city": "Rome"}),
                                post(conn, "c", places, stype="films_tv", fields={"title": "Heat"}),
                                post(conn, "d", places, fields={"city": "Oslo"}))
    out = apply(c, {**flag(conn, fix), "answer": "fix", "value": "Bar Basso"}, {**flag(conn, right), "answer": "right"},
                {**flag(conn, move), "answer": "move", "target_id": str(films)}, {**flag(conn, ignore), "answer": "ignore"})
    assert out["problems"] == [] and len(out["done"]) == 4
    assert out["undo"] is False  # these have no line on Recent changes, so the page must not promise one
    card = get_card(conn, fix)
    assert card["fields"]["name"] == "Bar Basso" and card["sources"]["name"] == "you"
    assert {b["id"] for b in D.boxes_for_post(conn, move)} == {films}
    assert all(open_flags(conn, p) == set() for p in (fix, right, move, ignore))


def test_a_settled_or_changed_doubt_is_reported_and_the_rest_go_on(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    a, b, d = (post(conn, x, places, fields={"city": "Milan"}) for x in "abd")
    settled, changed, fine = flag(conn, a), flag(conn, b), flag(conn, d)
    CK.ignore(conn, settled["flag_id"])
    with conn:
        conn.execute("UPDATE flags SET message = 'Something else' WHERE id = ?", (changed["flag_id"],))
    out = apply(c, {**settled, "answer": "right"}, {**changed, "answer": "right"}, {**fine, "answer": "dance"},
                {**fine, "answer": "fix", "value": " "}, {**fine, "answer": "right"})
    assert len(out["done"]) == 1 and len(out["problems"]) == 4
    assert "already settled" in out["problems"][0] and "has changed" in out["problems"][1]
    assert open_flags(conn, b) and not open_flags(conn, d)


def test_leave_alone_and_hidden_posts_are_never_touched(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    a, b, m = (post(conn, x, places, fields={"city": "Milan"}) for x in "abm")
    qa, qb, qm = flag(conn, a), flag(conn, b), flag(conn, m)
    with conn:  # put into a Leave alone and a hidden box while the answers were waiting
        conn.execute("INSERT INTO post_collections (post_id, collection_id) VALUES (?, ?)", (a, inspo))
        conn.execute("INSERT INTO post_collections (post_id, collection_id) VALUES (?, ?)", (b, films))
    D.set_hidden(conn, films, True)
    with conn:
        conn.execute("UPDATE flags SET status = 'open'")
    out = apply(c, {**qa, "answer": "fix", "value": "X"}, {**qb, "answer": "fix", "value": "X"},
                {"do": "flags_ignore", "flag_ids": [qa["flag_id"], qb["flag_id"]]},
                {**qm, "answer": "move", "target_id": inspo}, {**qm, "answer": "move", "target_id": films})
    assert out["done"] == [] and len(out["problems"]) == 5
    assert "name" not in get_card(conn, a)["fields"] and "name" not in get_card(conn, b)["fields"]
    assert {x["id"] for x in D.boxes_for_post(conn, m)} == {places}


def test_ignore_all_covers_only_what_was_on_the_page(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    a, b = (post(conn, x, places, fields={"city": "Milan"}) for x in "ab")
    seen = [flag(conn, a)["flag_id"], flag(conn, b)["flag_id"]]
    later = post(conn, "z", places, fields={"city": "Milan"})
    flag(conn, later)
    assert apply(c, {"do": "flags_ignore", "flag_ids": seen})["done"] == ["Ignored 2 doubts"]
    assert not open_flags(conn, a) and not open_flags(conn, b) and open_flags(conn, later)


def test_spellings_wait_too_and_survive_a_new_look(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    ids = [post(conn, f"p{i}", places, fields={"name": f"n{i}", "city": city, "country": country}) for i, (city, country) in
           enumerate([("Milan", "Italy"), ("Milan", "Italy"), ("milan", "italy")])]
    TD.refresh(conn)
    names = {n["field"]: n for n in TD.suggestions(conn)}
    TD.refresh(conn)  # "Look for different spellings again" gives the groups new ids
    out = apply(c, {"do": "name_use", "field": "city", "key": names["city"]["key"], "value": "Milan"},
                {"do": "name_decline", "field": "country", "key": names["country"]["key"]},
                {"do": "name_decline", "field": "city", "key": names["city"]["key"]})
    assert len(out["done"]) == 2 and len(out["problems"]) == 1 and out["undo"] is True
    assert get_card(conn, ids[2])["fields"]["city"] == "Milan" and get_card(conn, ids[2])["fields"]["country"] == "italy"


def test_split_waits_and_keeps_the_order(tmp_path, monkeypatch):
    from sorter import split as SP
    c, conn, places, films, inspo = web(tmp_path)
    monkeypatch.setattr("sorter.geocode.geocode", lambda fields: None)
    pid, other = post(conn, "many", places, fields={"name": "Two bars", "city": "Milan"}), post(conn, "o", places, fields={"city": "Rome"})
    food = D.create_box(conn, "Bars", "places")
    SP.say_several(conn, pid)
    CK.run_checks(conn, pid)
    f = next(f for g in CK.groups(conn) for f in g["flags"] if f["check"] == "several_things")
    item = {"do": "split", "flag_id": f["id"], "sig": f["sig"], "label": "Split me into 1",
            "form": {"name_new0": "Bar Basso", "city_new0": "Milan", "box_new0": str(food)}}
    out = apply(c, item, {**flag(conn, other), "answer": "ignore"}, item)
    assert out["done"][0].startswith("Split into 1") and out["done"][1].startswith("Ignored") and len(out["problems"]) == 1
    assert food in {b["id"] for b in D.boxes_for_post(conn, pid)} and out["undo"] is True


def test_page_has_the_queue_and_what_it_needs(tmp_path):
    c, conn, places, films, inspo = web(tmp_path)
    q = flag(conn, post(conn, "a", places, fields={"city": "Milan"}))
    html = c.get("/needs-a-look").text
    assert html.count('id="apply"') == 1 and f'data-item="f:{q["flag_id"]}"' in html and q["sig"] in html
    assert f'data-flags="{json.dumps([q["flag_id"]])}"' in html
    CK.ignore(conn, q["flag_id"])
    assert 'id="apply"' not in c.get("/needs-a-look").text  # nothing to answer: no bar
