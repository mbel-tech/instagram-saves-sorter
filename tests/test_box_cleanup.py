"""The 2026-12-21 box cleanup: wrong places fixed, look-alikes merged, once, undoable, Leave alone/hidden untouched."""
from sorter import box_cleanup as BC
from sorter import bulk as BK
from sorter import db as D
from sorter import about as AB


def box(conn, name, parent=None, type_="none", source="user"):
    with conn:
        return conn.execute("INSERT INTO collections (name, type, parent_id, source) VALUES (?, ?, ?, ?)",
                            (name, type_, parent, source)).lastrowid


def post_in(conn, code, cid):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', 'me', 1)",
                           (code,)).lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'auto')", (pid, cid))
    return pid


def library(tmp_path):
    """Your boxes as they were on 2026-12-21, in the wrong places."""
    conn = D.connect(tmp_path / "library.db")
    b = {}
    b["places"] = box(conn, "Altri posti", type_="places", source="instagram")
    b["milan"] = box(conn, "Milanazione", b["places"], source="instagram")
    b["restaurants"] = box(conn, "Restaurants", b["milan"])
    b["japan"] = box(conn, "Giapponesazioooone", type_="places", source="instagram")
    b["ams"] = box(conn, "AmsterDAM ", type_="places", source="instagram")
    b["shops"] = box(conn, "Shops", b["ams"])
    b["ai"] = box(conn, "AI", type_="resources")
    b["video"] = box(conn, "AI video tools", b["ai"])
    b["repos"] = box(conn, "Repos", b["ai"], type_="resources")
    b["tips"] = box(conn, "Claude plugins, connectors and tips", b["repos"], type_="resources")
    b["claude_tips"] = box(conn, "Claude tips", b["tips"], type_="resources", source="instagram")
    b["art"] = box(conn, "Art inspiration")
    b["tattoo"] = box(conn, "Tattoo inspiration")
    b["recipes"] = box(conn, "Recipes and cooking")
    for k in ("restaurants", "shops", "video", "tattoo", "recipes"):
        post_in(conn, k, b[k])
    return conn, b


def parent(conn, cid):
    return D.get_collection(conn, cid)["parent_id"]


def test_the_cleanup_puts_every_box_back_in_its_place(tmp_path):
    conn, b = library(tmp_path)
    said = BC.run(conn, backup=False)
    assert parent(conn, b["japan"]) == b["places"] and AB.get_about(conn, b["japan"])["country"] == "Japan"
    assert parent(conn, b["ams"]) == b["places"] and AB.get_about(conn, b["ams"])["city"] == "Amsterdam"
    assert parent(conn, b["shops"]) == b["places"] and parent(conn, b["restaurants"]) == b["places"]
    assert parent(conn, b["tips"]) == b["ai"] and parent(conn, b["claude_tips"]) == b["tips"]  # Claude tips comes along
    t = D.get_collection(conn, b["tattoo"])
    assert t["name"] == "Tattoos" and t["parent_id"] == b["art"]
    assert D.get_collection(conn, b["recipes"])["type"] == "recipes"
    assert D.get_collection(conn, b["video"]) is None  # merged into AI, its post with it
    assert conn.execute("SELECT 1 FROM post_collections WHERE collection_id = ?", (b["ai"],)).fetchone()
    assert any("Merged AI video tools into AI" in s for s in said)
    assert BC.run(conn, backup=False) == []  # once only: a box you move back later stays where you put it


def test_undo_puts_the_boxes_back(tmp_path):
    conn, b = library(tmp_path)
    BC.run(conn, backup=False)
    batch = next(r for r in BK.recent(conn) if r["kind"] == "box_cleanup")
    BK.undo(conn, batch["id"], backup=False)
    assert parent(conn, b["japan"]) is None and parent(conn, b["shops"]) == b["ams"]
    assert parent(conn, b["tips"]) == b["repos"] and parent(conn, b["restaurants"]) == b["milan"]
    t = D.get_collection(conn, b["tattoo"])
    assert t["name"] == "Tattoo inspiration" and t["parent_id"] is None
    assert D.get_collection(conn, b["recipes"])["type"] == "none"
    assert AB.get_about(conn, b["japan"]) == {}


def test_an_existing_tattoos_box_takes_the_tattoo_inspiration_posts(tmp_path):
    conn, b = library(tmp_path)
    tattoos = box(conn, "Tattoos", b["art"])
    BC.run(conn, backup=False)
    assert D.get_collection(conn, b["tattoo"]) is None
    assert conn.execute("SELECT COUNT(*) FROM post_collections WHERE collection_id = ?", (tattoos,)).fetchone()[0] == 1


def test_leave_alone_and_hidden_boxes_are_never_touched(tmp_path):
    conn, b = library(tmp_path)
    D.set_leave_alone(conn, b["shops"], True)
    D.set_hidden(conn, b["tattoo"], True)
    D.set_leave_alone(conn, b["japan"], True)
    BC.run(conn, backup=False)
    assert parent(conn, b["shops"]) == b["ams"] and parent(conn, b["japan"]) is None
    t = D.get_collection(conn, b["tattoo"])
    assert t["name"] == "Tattoo inspiration" and t["parent_id"] is None


def test_a_library_that_is_already_tidy_is_left_as_it_is(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    places = box(conn, "Altri posti", type_="places", source="instagram")
    shops = box(conn, "Shops", places)
    assert BC.run(conn, backup=False) == []
    assert parent(conn, shops) == places and not [r for r in BK.recent(conn) if r["kind"] == "box_cleanup"]
