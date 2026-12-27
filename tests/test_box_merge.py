"""Duplicate boxes made before "one name per thing": listed on Settings, merged only when you press Merge,
undoable, and never Leave alone or hidden boxes."""
import pytest

from sorter import box_merge as BM, box_setup as BS, bulk as BK, db as D, names as N
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def _old_box(conn, name, parent=None, type_="none"):
    """A box as an older version made it: straight into the table, past today's repeat check."""
    with conn:
        return conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES (?, ?, 'user', ?)",
                            (name, type_, parent)).lastrowid


def _posts(conn, cid):
    return {r[0] for r in conn.execute("SELECT post_id FROM post_collections WHERE collection_id = ?", (cid,))}


def _pairs(conn):
    return {(p["keep"]["id"], p["goes"]["id"]) for p in BM.find(conn)}


def test_a_made_box_next_to_an_instagram_one_is_offered(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    dup = _old_box(conn, "Workout")
    assert _pairs(conn) == {(boxes["Workouts"], dup)}  # the Instagram box always stays


def test_translated_names_and_top_box_vs_sub_box(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    places = _old_box(conn, "Altri posti", type_="places")
    inner = _old_box(conn, "Restaurants", parent=places)
    top = _old_box(conn, "Ristoranti")
    assert (inner, top) in _pairs(conn) or (top, inner) in _pairs(conn)


def test_two_instagram_boxes_are_never_offered(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    with conn:
        conn.execute("INSERT INTO collections (name, source) VALUES ('workout', 'instagram')")
    assert _pairs(conn) == set()


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_boxes_are_never_offered_or_merged(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    dup = _old_box(conn, "Workout")
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    assert _pairs(conn) == set()
    with pytest.raises(ValueError):
        BM.merge(conn, boxes["Workouts"], dup, backup=False)
    with pytest.raises(ValueError):
        BM.merge(conn, dup, boxes["Workouts"], backup=False)


def test_merge_moves_posts_deletes_the_box_and_undo_puts_it_back(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    keep = boxes["Workouts"]
    dup = _old_box(conn, "Workout", type_="workouts")
    D.add_to_box(conn, ids["GHI789"], dup)
    D.add_to_box(conn, ids["ABC123"], dup)  # already in Workouts too
    before_keep = _posts(conn, keep)
    assert BM.merge(conn, keep, dup, backup=False) == 1
    assert D.get_collection(conn, dup) is None
    assert _posts(conn, keep) == before_keep | {ids["GHI789"]}
    assert N.same_box(conn, "Workout")["id"] == keep  # later proposals go to the kept box
    batch = conn.execute("SELECT id, label FROM batches WHERE kind = 'merge_boxes'").fetchone()
    assert batch["label"] == "Merged box Workout into Workouts"
    BK.undo(conn, batch["id"], backup=False)
    assert D.get_collection(conn, dup)["name"] == "Workout"
    assert _posts(conn, dup) == {ids["GHI789"], ids["ABC123"]}
    assert _posts(conn, keep) == before_keep


def test_a_box_with_boxes_inside_is_never_the_one_that_goes(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    a = _old_box(conn, "Travel")
    b = _old_box(conn, "Viaggi")
    _old_box(conn, "Lisbon", parent=b)
    assert _pairs(conn) == {(b, a)}
    with pytest.raises(ValueError):
        BM.merge(conn, a, b, backup=False)


def test_not_the_same_is_remembered(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    dup = _old_box(conn, "Workout")
    BM.not_same(conn, dup, boxes["Workouts"])
    assert _pairs(conn) == set()


def test_settings_lists_pairs_and_merges_only_on_press(tmp_path, export_data, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    dup = _old_box(conn, "Workout")
    conn.close()
    c = TestClient(create_app(tmp_path / "lib.db", auto_understand=False), base_url="http://127.0.0.1:8765")
    page = c.get("/settings").text
    assert "Boxes that look like the same box" in page and "Merge into Workouts" in page
    conn = D.connect(tmp_path / "lib.db")
    assert D.get_collection(conn, dup) is not None  # showing the list changes nothing
    r = c.post("/boxes/merge", data={"keep": boxes["Workouts"], "goes": dup})
    assert r.status_code == 200 and "Merged." in r.text
    assert D.get_collection(conn, dup) is None


# -- a merge loses nothing (2026-12-21) -----------------------------------------------------------------------

def _snapshot(conn, pids):
    """Everything a post carries that is not its box list."""
    out = {}
    for pid in pids:
        card = conn.execute("SELECT * FROM cards WHERE post_id = ?", (pid,)).fetchone()
        a = conn.execute("SELECT * FROM analysis WHERE post_id = ?", (pid,)).fetchone()
        flags = conn.execute("SELECT * FROM flags WHERE post_id = ? ORDER BY rowid", (pid,)).fetchall()
        out[pid] = (dict(card) if card else None, dict(a) if a else None, [tuple(f) for f in flags],
                    dict(conn.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()))
    return out


def test_merge_keeps_every_post_detail_dates_about_split_things_and_files(tmp_path, export_data, monkeypatch):
    from sorter import about as AB, recipes as RC, split as SP
    from sorter.cards import save_card
    monkeypatch.setattr("sorter.my_recipes.FOLDER", tmp_path / "my_recipes")
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    keep = _old_box(conn, "Recipes and cooking")  # no type, no city
    goes = _old_box(conn, "Food and recipes", type_="recipes")
    with conn:
        conn.execute("UPDATE collections SET about = ? WHERE id = ?", ('{"city": "Kathmandu", "country": "Nepal"}', goes))
    pid, other = ids["ABC123"], ids["DEF456"]
    save_card(conn, pid, fields={"title": "Soup", "ingredients": "flour\nwater", "steps": "Fold.\nSteam."},
              summary="Steamed dumplings.", notes="Home's way.", tags="dumplings, italian", sources={"title": "you"})
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'recipes')", (pid,))
    conn.commit()
    with conn:
        conn.execute("INSERT INTO post_collections (post_id, collection_id, added_at, how) VALUES (?, ?, 1700000000, 'hand')",
                     (pid, goes))
        conn.execute("INSERT INTO post_collections (post_id, collection_id, added_at, how) VALUES (?, ?, 1700000500, 'auto')",
                     (other, goes))
    RC.refresh_all(conn)
    SP.ensure_table(conn)
    with conn:
        conn.execute("INSERT INTO post_things (post_id, idx, kind, name, box_id) VALUES (?, 0, 'recipes', 'Soup', ?)",
                     (pid, goes))
    BM.ensure_table(conn)
    BM.not_same(conn, goes, boxes["Workouts"])
    before = _snapshot(conn, [pid, other])
    files_before = sorted(p.name for p in RC.export_dir().glob("*.md"))
    assert "soup-ABC123.md" in files_before and len(files_before) == 2

    assert BM.merge(conn, keep, goes, backup=False) == 2
    assert _snapshot(conn, [pid, other]) == before  # cards, reads, flags, the post itself: untouched
    rows = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT post_id, added_at, how FROM post_collections WHERE collection_id = ?", (keep,))}
    assert rows == {pid: (1700000000, "hand"), other: (1700000500, "auto")}  # filing dates and how kept
    assert AB.get_about(conn, keep)["city"] == "Kathmandu"
    assert D.get_collection(conn, keep)["type"] == "recipes"
    assert conn.execute("SELECT box_id FROM post_things WHERE post_id = ?", (pid,)).fetchone()[0] == keep
    assert not conn.execute("SELECT 1 FROM box_not_same WHERE a = ? OR b = ?", (goes, goes)).fetchone()
    RC.refresh_all(conn)
    assert sorted(p.name for p in RC.export_dir().glob("*.md")) == files_before
    assert "Fold." in (RC.export_dir() / "soup-ABC123.md").read_text(encoding="utf-8")

    batch = conn.execute("SELECT id FROM batches WHERE kind = 'merge_boxes'").fetchone()["id"]
    BK.undo(conn, batch, backup=False)
    assert _snapshot(conn, [pid, other]) == before
    rows = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT post_id, added_at, how FROM post_collections WHERE collection_id = ?", (goes,))}
    assert rows == {pid: (1700000000, "hand"), other: (1700000500, "auto")}
    assert AB.get_about(conn, keep) == {} and D.get_collection(conn, keep)["type"] == "none"
    assert conn.execute("SELECT box_id FROM post_things WHERE post_id = ?", (pid,)).fetchone()[0] == goes
    assert conn.execute("SELECT 1 FROM box_not_same WHERE a = ? OR b = ?", (goes, goes)).fetchone()


def test_boxes_of_two_different_kinds_are_not_merged(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    places = _old_box(conn, "Food spots", type_="places")
    food = _old_box(conn, "Food ideas", type_="recipes")
    D.add_to_box(conn, ids["ABC123"], food)
    with pytest.raises(ValueError, match="different kinds"):
        BM.merge(conn, places, food, backup=False)
    assert D.get_collection(conn, food) is not None and _posts(conn, food) == {ids["ABC123"]}


def test_a_box_kept_off_the_phone_is_not_merged_with_one_on_it(tmp_path, export_data, monkeypatch):
    from sorter.publish.snapshot import set_phone_hidden
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    keep = _old_box(conn, "Diary")
    goes = _old_box(conn, "Diaries")
    set_phone_hidden(tmp_path, goes, True)
    with pytest.raises(ValueError, match="off the phone"):
        BM.merge(conn, keep, goes, backup=False)
    set_phone_hidden(tmp_path, keep, True)
    BM.merge(conn, keep, goes, backup=False)  # both off: fine
    assert D.get_collection(conn, goes) is None


def test_undo_is_refused_when_a_new_box_took_the_merged_box_number(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    keep = boxes["Workouts"]
    goes = _old_box(conn, "Workout", type_="workouts")
    D.add_to_box(conn, ids["GHI789"], goes)
    BM.merge(conn, keep, goes, backup=False)
    newer = D.create_box(conn, "Research tools")
    assert newer == goes  # SQLite gives the freed number to the next box
    batch = conn.execute("SELECT id FROM batches WHERE kind = 'merge_boxes'").fetchone()["id"]
    with pytest.raises(ValueError, match="newer box"):
        BK.undo(conn, batch, backup=False)
    assert D.get_collection(conn, newer)["name"] == "Research tools" and _posts(conn, newer) == set()
    assert ids["GHI789"] in _posts(conn, keep)


def test_theme_list_offers_no_merge_for_boxes_of_different_kinds(tmp_path, export_data, monkeypatch):
    from sorter import box_themes as BT
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    a = _old_box(conn, "Food spots", type_="places")
    b = _old_box(conn, "Food ideas", type_="recipes")
    monkeypatch.setattr(BT, "pairs", lambda conn: {(a, b): ["food"]})
    joins = [j for g in BT.find(conn) for j in g["join"]]
    assert joins and all(j["merge"] is False for j in joins)
