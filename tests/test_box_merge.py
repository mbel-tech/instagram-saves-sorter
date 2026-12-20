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
