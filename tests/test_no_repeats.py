"""Boxes and tags are never repeated: an existing box (or tag) with the same name, give or take case, accents
or a plural, is used before anything new is made. Leave alone and hidden boxes are never matched."""
import contextlib

import pytest
from fastapi.testclient import TestClient

from sorter import bulk as BK
from sorter import db as D
from sorter import extract as X
from sorter import names as N
from sorter import pipeline as P
from sorter.cards import get_card, save_card
from sorter.web import create_app


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Altri posti', 'places', 'instagram')").lastrowid
        rest = conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Restaurants', 'places', 'user', ?)", (places,)).lastrowid
        work = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Workouts', 'workouts', 'instagram')").lastrowid
        poster = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Poster inspo', 'none', 'instagram')").lastrowid
        stuff = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Stuff', 'none', 'instagram')").lastrowid
    D.set_leave_alone(conn, poster, True)
    D.set_hidden(conn, stuff, True)
    return conn, {"places": places, "rest": rest, "work": work, "poster": poster, "stuff": stuff}


def post(conn, code, *, stype="none", sbox="", newbox=""):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', 'me', 1)", (code,)).lastrowid
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type, suggested_box, new_box_name) "
                     "VALUES (?, 'done', ?, ?, ?)", (pid, stype, sbox, newbox))
    return pid


# -- finding the same box --------------------------------------------------------------------------------
def test_same_box_matches_case_plural_and_last_part_of_the_path(tmp_path):
    conn, b = setup(tmp_path)
    assert N.same_box(conn, "workout")["id"] == b["work"]
    assert N.same_box(conn, "  WORKOUTS ")["id"] == b["work"]
    assert N.same_box(conn, "Restaurant")["id"] == b["rest"]
    assert N.same_box(conn, "altri posti > restaurants")["id"] == b["rest"]
    assert N.same_box(conn, "Bakeries") is None


def test_same_box_never_matches_leave_alone_or_hidden_boxes(tmp_path):
    conn, b = setup(tmp_path)
    assert N.same_box(conn, "Poster inspo") is None
    assert N.same_box(conn, "stuff") is None


def test_same_box_needs_a_single_match(tmp_path):
    conn, b = setup(tmp_path)
    with conn:
        conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Restaurants', 'places', 'user', ?)",
                     (b["work"],))
    assert N.same_box(conn, "Restaurant") is None  # two boxes end in Restaurants: don't guess
    assert N.same_box(conn, "Altri posti > Restaurant")["id"] == b["rest"]


# -- making boxes --------------------------------------------------------------------------------------
def test_make_box_and_file_reuses_a_box_with_the_same_name(tmp_path):
    conn, b = setup(tmp_path)
    pid = post(conn, "p1")
    before = conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
    BK.make_box_and_file(conn, [pid], "Workout", "workouts")
    assert conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == before
    assert {x["id"] for x in D.boxes_for_post(conn, pid)} == {b["work"]}


def test_make_box_and_file_never_files_into_a_leave_alone_box(tmp_path):
    conn, b = setup(tmp_path)
    pid = post(conn, "p1")
    with pytest.raises(ValueError):
        BK.make_box_and_file(conn, [pid], "Poster inspo", "none")
    assert b["poster"] not in {x["id"] for x in D.boxes_for_post(conn, pid)}


def test_new_sub_box_with_a_sibling_of_the_same_name_is_refused(tmp_path):
    conn, b = setup(tmp_path)
    with pytest.raises(ValueError, match="Restaurants"):
        D.create_subbox(conn, b["places"], "restaurant")
    D.create_subbox(conn, b["work"], "Restaurants")  # another parent: allowed


def test_new_top_box_with_the_same_name_is_refused(tmp_path):
    conn, b = setup(tmp_path)
    with conn:
        conn.execute("INSERT INTO collections (name, type, source) VALUES ('Recipes', 'recipes', 'user')")
    with pytest.raises(ValueError, match="Recipes"):
        D.create_box(conn, "recipe")


# -- To sort groups ------------------------------------------------------------------------------------
def test_proposed_new_box_that_already_exists_becomes_put_in(tmp_path):
    conn, b = setup(tmp_path)
    ids = [post(conn, "a", newbox="Workout"), post(conn, "b", sbox="", newbox="restaurants")]
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert g[f"box:{b['work']}"]["ids"] == [ids[0]]
    assert g[f"box:{b['rest']}"]["ids"] == [ids[1]]
    assert not [x for x in g.values() if x["kind"] == "new"]


def test_type_group_uses_a_box_named_like_the_type(tmp_path):
    conn, b = setup(tmp_path)
    pid = post(conn, "a", stype="workouts")
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert g[f"box:{b['work']}"]["ids"] == [pid]


def test_proposal_matching_a_leave_alone_or_hidden_box_stays_new(tmp_path, monkeypatch):
    monkeypatch.setattr(BK, "NEW_BOX_MIN", 1)  # this test is about matching, not the size of an idea
    conn, b = setup(tmp_path)
    post(conn, "a", newbox="Poster inspo")
    post(conn, "b", newbox="Stuff")
    keys = {x["key"] for x in BK.inbox_groups(conn)}
    assert f"box:{b['poster']}" not in keys and f"box:{b['stuff']}" not in keys
    assert len([k for k in keys if k.startswith("new:")]) == 2


# -- Claude's box answer -------------------------------------------------------------------------------
def _apply(conn, pid, ex):
    P._apply(conn, pid, D.get_post(conn, pid), ex, comments=[], transcript="", screen="", colours="",
             caption="", lock=contextlib.nullcontext())


def test_a_loose_box_answer_is_offered_not_filed(tmp_path):
    conn, b = setup(tmp_path)
    pid = post(conn, "a")
    _apply(conn, pid, X.Extraction(suggested_type="places", box="Restaurants", summary="s"))
    a = conn.execute("SELECT suggested_box, new_box_name FROM analysis WHERE post_id = ?", (pid,)).fetchone()
    assert a["suggested_box"] == "" and a["new_box_name"] == "Restaurants"
    assert D.boxes_for_post(conn, pid) == []  # nothing filed without a click
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert g[f"box:{b['rest']}"]["ids"] == [pid]


# -- tags ----------------------------------------------------------------------------------------------
def test_claude_tags_take_the_known_spelling(tmp_path):
    conn, b = setup(tmp_path)
    old = post(conn, "old")
    save_card(conn, old, tags="leg workouts, cafés")
    pid = post(conn, "new")
    _apply(conn, pid, X.Extraction(suggested_type="workouts", summary="s", tags="Leg workout, cafe, new thing"))
    assert get_card(conn, pid)["tags"] == "leg workouts, cafés, new thing"


def test_tags_of_leave_alone_posts_are_not_reused(tmp_path):
    conn, b = setup(tmp_path)
    secret = post(conn, "secret")
    D.add_to_box(conn, secret, b["poster"])
    save_card(conn, secret, tags="indigo posters")
    pid = post(conn, "new")
    _apply(conn, pid, X.Extraction(suggested_type="none", summary="s", tags="indigo poster"))
    assert get_card(conn, pid)["tags"] == "indigo poster"


# -- the post page and the prompt ----------------------------------------------------------------------
def test_post_page_offers_the_existing_box_not_a_new_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, b = setup(tmp_path)
    pid = post(conn, "a", newbox="workout")
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    html = c.get(f"/posts/{pid}").text
    assert "Put it in Workouts" in html
    assert 'Make a box "workout"' not in html
    r = c.post(f"/posts/{pid}/accept", data={"action": "new", "name": "workout", "type": "workouts"},
               follow_redirects=False)
    assert r.status_code == 303
    assert {x["id"] for x in D.boxes_for_post(conn, pid)} == {b["work"]}


def test_prompt_says_to_use_an_existing_box_first():
    s = X.SYSTEM
    assert "variant" in s and "existing box" in s


# -- synonyms and translations -------------------------------------------------------------------------
def test_word_list_matches_italian_and_norwegian_names(tmp_path):
    conn, b = setup(tmp_path)
    assert N.same_box(conn, "Ristoranti")["id"] == b["rest"]
    assert N.same_box(conn, "restauranter")["id"] == b["rest"]
    assert N.same_box(conn, "Allenamenti")["id"] == b["work"]
    assert N.same_box(conn, "palestra")["id"] == b["work"]
    assert N.same_box(conn, "Libri") is None  # no box for books


def test_translated_proposals_join_one_group(tmp_path, monkeypatch):
    monkeypatch.setattr(BK, "NEW_BOX_MIN", 1)  # this test is about matching, not the size of an idea
    conn, b = setup(tmp_path)
    post(conn, "a", newbox="Libri")
    post(conn, "b", newbox="Books")
    post(conn, "c", newbox="bøker")
    new = [x for x in BK.inbox_groups(conn) if x["kind"] == "new"]
    assert len(new) == 1 and new[0]["count"] == 3


def test_word_list_never_matches_leave_alone_or_hidden(tmp_path):
    conn, b = setup(tmp_path)
    with conn:
        conn.execute("UPDATE collections SET name = 'Tatuaggi' WHERE id = ?", (b["poster"],))
        conn.execute("UPDATE collections SET name = 'Libri' WHERE id = ?", (b["stuff"],))
    assert N.same_box(conn, "Tattoos") is None and N.same_box(conn, "Books") is None


# -- "Same as box" -------------------------------------------------------------------------------------
def test_same_as_files_the_group_and_is_remembered(tmp_path):
    conn, b = setup(tmp_path)
    a = post(conn, "a", newbox="Mangiare fuori")
    N.remember(conn, "Mangiare fuori", b["rest"])
    assert N.same_box(conn, "mangiare  fuori")["id"] == b["rest"]
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert g[f"box:{b['rest']}"]["ids"] == [a]


def test_same_as_refuses_leave_alone_and_hidden_boxes(tmp_path):
    conn, b = setup(tmp_path)
    for box in (b["poster"], b["stuff"]):
        with pytest.raises(ValueError):
            N.remember(conn, "Stuff", box)
    assert N.same_box(conn, "Stuff") is None


def test_remembered_name_is_dropped_when_its_box_is_left_alone_later(tmp_path):
    conn, b = setup(tmp_path)
    N.remember(conn, "Pesi", b["work"])
    D.set_leave_alone(conn, b["work"], True)
    assert N.same_box(conn, "Pesi") is None


def test_same_as_button_on_the_to_sort_page(tmp_path, monkeypatch):
    monkeypatch.setattr(BK, "NEW_BOX_MIN", 1)  # this test is about the button, not the size of an idea
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, b = setup(tmp_path)
    ids = [post(conn, f"p{i}", newbox="Mangiare fuori") for i in range(2)]
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    html = c.get("/inbox").text
    assert 'action="/bulk/same"' in html and "Poster inspo" not in html and ">Stuff<" not in html
    r = c.post("/bulk/same", data={"ids": [str(i) for i in ids], "name": "Mangiare fuori", "box_id": str(b["rest"])},
               follow_redirects=False)
    assert r.status_code == 303
    assert all({x["id"] for x in D.boxes_for_post(conn, i)} == {b["rest"]} for i in ids)
    r = c.post("/bulk/same", data={"ids": [str(ids[0])], "name": "x", "box_id": str(b["poster"])}, follow_redirects=False)
    assert r.status_code == 400
