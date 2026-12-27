"""Boxes with a similar theme: found from names, tags and shared posts, with no Claude call; listed on Settings;
changed only when you press Merge, Move inside or Keep apart; never Leave alone or hidden boxes."""
import pytest

from sorter import box_setup as BS, box_themes as BT, cards as C, db as D


def _lib(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    return D.connect(tmp_path / "lib.db")


def _box(conn, name, parent=None, type_="none", source="user"):
    with conn:
        return conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES (?, ?, ?, ?)",
                            (name, type_, source, parent)).lastrowid


_n = [0]


def _post(conn, boxes, tags=""):
    _n[0] += 1
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, imported_at) VALUES (?, ?, 0)",
                           (f"p{_n[0]}", f"https://www.instagram.com/p/p{_n[0]}/")).lastrowid
    for b in boxes:
        D.add_to_box(conn, pid, b)
    if tags:
        C.save_card(conn, pid, tags=tags)
    return pid


def _pairs(conn):
    return set(BT.pairs(conn))


def _p(a, b):
    return (a, b) if a < b else (b, a)


def test_names_that_share_a_theme_word(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    ai, ai_tools, ai_agents = _box(conn, "AI"), _box(conn, "AI tools"), _box(conn, "AI agents")
    diy, faidate = _box(conn, "DIY ideas and tutorials"), _box(conn, "Fai da te")
    garden_tools = _box(conn, "Garden tools")
    found = _pairs(conn)
    assert {_p(ai, ai_tools), _p(ai, ai_agents), _p(diy, faidate)} <= found
    assert _p(ai_tools, garden_tools) not in found  # "tools" says nothing about a theme
    groups = BT.find(conn)
    ai_group = next(g for g in groups if g["keep"]["id"] == ai)
    assert {j["box"]["id"] for j in ai_group["join"]} == {ai_tools, ai_agents}
    assert all(j["merge"] and j["move"] for j in ai_group["join"])


def test_tags_find_boxes_whose_names_differ(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    wood, crafts, food = _box(conn, "Wood"), _box(conn, "Lavori a mano"), _box(conn, "Cena")
    for _ in range(3):
        _post(conn, [wood], "woodworking, handmade, shelf")
        _post(conn, [crafts], "woodworking, handmade, gift")
        _post(conn, [food], "pasta, dinner")
    found = BT.pairs(conn)
    assert _p(wood, crafts) in found and "same tags" in found[_p(wood, crafts)][0]
    assert _p(wood, food) not in found and _p(crafts, food) not in found


def test_a_box_name_in_the_other_boxes_tags(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    diy, wood = _box(conn, "DIY"), _box(conn, "Woodworking")
    for t in ("woodworking, shelf", "woodworking, lamp", "sewing, bag"):
        _post(conn, [diy], t)
    found = BT.pairs(conn)
    assert any("tagged \"Woodworking\"" in r for r in found[_p(diy, wood)])


def test_shared_posts(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    big, small = _box(conn, "Robots"), _box(conn, "ChatGPT prompts")
    for _ in range(3):
        _post(conn, [big, small])
    _post(conn, [big])
    assert _p(big, small) in _pairs(conn)


def test_sub_boxes_in_different_parents_a_box_inside_another_and_different_types(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    milan, rome = _box(conn, "Milanazione"), _box(conn, "Romanazione")
    r1, r2 = _box(conn, "Restaurants bar", parent=milan), _box(conn, "Restaurants cafe", parent=rome)
    ai = _box(conn, "AI")
    inner = _box(conn, "AI video", parent=ai)
    shops = _box(conn, "Vintage shops", type_="shopping")
    places = _box(conn, "Vintage places", type_="places")
    found = _pairs(conn)
    assert _p(r1, r2) not in found
    assert _p(ai, inner) not in found
    assert _p(shops, places) not in found


def test_instagram_box_is_moved_not_merged(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    ai = _box(conn, "AI")
    for _ in range(3):
        _post(conn, [ai])
    ig = _box(conn, "AI stuff", source="instagram")
    g = BT.find(conn)[0]
    assert g["keep"]["id"] == ai
    j = g["join"][0]
    assert j["box"]["id"] == ig and not j["merge"] and j["move"] and j["swap"]


@pytest.mark.parametrize("how", ["leave_alone", "hidden", "inside_leave_alone"])
def test_leave_alone_and_hidden_boxes_are_never_offered_moved_or_read(tmp_path, monkeypatch, how):
    conn = _lib(tmp_path, monkeypatch)
    ai, other = _box(conn, "AI"), _box(conn, "AI inspo board")
    if how == "leave_alone":
        D.set_leave_alone(conn, other, True)
    elif how == "hidden":
        BS.hide_box(conn, other)
    else:
        board = _box(conn, "Studio inspo")
        D.set_leave_alone(conn, board, True)
        D.move_box(conn, other, board)
    assert BT.find(conn) == [] and _pairs(conn) == set()
    with pytest.raises(ValueError):
        BT.move_inside(conn, other, ai)
    with pytest.raises(ValueError):
        BT.move_inside(conn, ai, other)


def test_posts_in_a_leave_alone_box_never_count(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    a, b, board = _box(conn, "Kitchen"), _box(conn, "Bagno"), _box(conn, "Dream house")
    D.set_leave_alone(conn, board, True)
    for _ in range(3):  # the shared posts and tags are all in the inspo board too
        _post(conn, [a, b, board], "tiles, terracotta")
    assert _pairs(conn) == set()
    for _ in range(3):
        _post(conn, [a, b], "tiles, terracotta")
    assert _p(a, b) in _pairs(conn)


def test_keep_apart_is_remembered_and_move_inside(tmp_path, monkeypatch):
    conn = _lib(tmp_path, monkeypatch)
    ai, tools, agents = _box(conn, "AI"), _box(conn, "AI tools"), _box(conn, "AI agents")
    from sorter import box_merge as BM
    BM.not_same(conn, ai, tools)
    assert _p(ai, tools) not in _pairs(conn)
    BT.move_inside(conn, agents, ai)
    assert D.get_collection(conn, agents)["parent_id"] == ai
    assert _p(ai, agents) not in _pairs(conn)


def test_settings_lists_groups_and_changes_only_on_press(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    conn = _lib(tmp_path, monkeypatch)
    ai, tools, agents = _box(conn, "AI"), _box(conn, "AI tools"), _box(conn, "AI agents")
    for _ in range(3):
        _post(conn, [ai])
    _post(conn, [tools])
    conn.close()
    c = TestClient(create_app(tmp_path / "lib.db", auto_understand=False), base_url="http://127.0.0.1:8765")
    page = c.get("/settings").text
    assert "Boxes with a similar theme" in page and "Merge into AI" in page and "Move inside AI" in page
    conn = D.connect(tmp_path / "lib.db")
    assert D.get_collection(conn, tools) is not None and D.get_collection(conn, agents)["parent_id"] is None
    r = c.post("/boxes/merge", data={"keep": ai, "goes": tools, "back": "theme-boxes"})
    assert r.status_code == 200 and "Merged. 1 post moved." in r.text
    assert D.get_collection(conn, tools) is None
    r = c.post("/boxes/move-inside", data={"box": agents, "into": ai})
    assert "Moved AI agents inside AI" in r.text
    assert D.get_collection(conn, agents)["parent_id"] == ai
    assert "No boxes with a similar theme." in c.get("/settings").text
