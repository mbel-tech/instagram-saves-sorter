"""Ready-made box setup applied on import, and moved Instagram collections staying put on re-import."""
import json

from sorter import db as D
from sorter.box_setup import apply_setup, load_setup
from sorter.importer import import_export


def test_reimport_keeps_a_moved_collection_in_place(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    D.move_box(conn, boxes["Cafés"], boxes["Workouts"])
    s = import_export(conn, export_data)
    assert s.new_collections == 0
    assert conn.execute("SELECT COUNT(*) FROM collections WHERE name = 'Cafés'").fetchone()[0] == 1


def test_import_reports_new_collection_ids(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    s = import_export(conn, export_data)
    assert sorted(s.new_collection_ids) == sorted(b["id"] for b in D.list_collections(conn))
    assert import_export(conn, export_data).new_collection_ids == []


def test_apply_setup_types_parents_and_leave_alone_only_on_new_boxes(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    s = import_export(conn, export_data)
    setup = {"boxes": {"Workouts": {"type": "places"},
                       "Cafés": {"inside": "Workouts", "leave_alone": True},
                       "Missing": {"type": "books"},
                       "Bad": {"type": "nonsense"}}}
    done = apply_setup(conn, setup, s.new_collection_ids)
    boxes = {b["path"]: b for b in D.flat_boxes(conn)}
    assert boxes["Workouts > Cafés"]
    cafes = D.get_collection(conn, boxes["Workouts > Cafés"]["id"])
    assert D.effective_type(conn, cafes["id"]) == "places" and D.is_left_alone(conn, cafes["id"])
    assert "Workouts" in done and "Cafés" in done
    # boxes that existed before are never changed again
    D.set_collection_type(conn, boxes["Workouts"]["id"], "shopping")
    apply_setup(conn, setup, [])
    assert D.get_collection(conn, boxes["Workouts"]["id"])["type"] == "shopping"


def test_load_setup_tolerates_missing_and_broken_files(tmp_path):
    assert load_setup(tmp_path / "none.json") == {"boxes": {}}
    (tmp_path / "bad.json").write_text("{not json")
    assert load_setup(tmp_path / "bad.json") == {"boxes": {}}
    (tmp_path / "ok.json").write_text(json.dumps({"boxes": {"A": {"type": "places"}}}))
    assert load_setup(tmp_path / "ok.json")["boxes"]["A"]["type"] == "places"


def test_repo_box_setup_file_is_valid():
    from sorter import config
    from pathlib import Path
    setup = load_setup(Path(__file__).parent / "fixtures" / "box_setup.json")
    boxes = setup["boxes"]
    assert boxes["Altri posti"]["type"] == "places"
    assert boxes["Milanazione"]["inside"] == "Altri posti"
    for name in ("Studio inspo", "Poster inspo", "Dream house"):
        assert boxes[name]["leave_alone"] is True
    for v in boxes.values():
        assert v.get("type", "places") in config.COLLECTION_TYPES


def test_web_import_applies_the_setup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    from tests.test_web import make_export_zip
    (tmp_path / "setup.json").write_text(json.dumps({"boxes": {"cafés": {"type": "places"}}}))
    monkeypatch.setenv("SORTER_BOX_SETUP", str(tmp_path / "setup.json"))
    c = TestClient(create_app(tmp_path / "lib.db"), base_url="http://127.0.0.1:8765")
    z = make_export_zip(tmp_path / "export.zip")
    with open(z, "rb") as f:
        r = c.post("/import", files={"export": ("export.zip", f, "application/zip")})
    assert "Set up from your box setup: cafés" in r.text
    conn = D.connect(tmp_path / "lib.db")
    assert {b["name"]: b["type"] for b in D.list_collections(conn)}["Cafés"] == "places"


def test_create_missing_makes_named_boxes_once(tmp_path, export_data):
    from sorter.box_setup import create_missing
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    setup = {"boxes": {"DIY ideas and tutorials": {"create": True, "type": "diy"},
                       "Architecture": {"create": True, "inside": "Workouts"},
                       "Ghost": {"create": True, "inside": "No such box"},
                       "Cafés": {"type": "places"}}}
    made = create_missing(conn, setup)
    assert made == ["DIY ideas and tutorials", "Architecture"]
    paths = {b["path"]: b["id"] for b in D.flat_boxes(conn)}
    assert "Workouts > Architecture" in paths
    assert D.effective_type(conn, paths["DIY ideas and tutorials"]) == "diy"
    assert create_missing(conn, setup) == []
    # a box the person deleted or renamed is not the app's business: only missing names are made
    assert sum(1 for p in paths if p.endswith("Architecture")) == 1


def test_diy_is_a_box_type():
    from sorter import config
    from sorter.types import TYPES
    assert "diy" in config.COLLECTION_TYPES and TYPES["diy"].label == "DIY ideas and tutorials"


def test_repo_setup_creates_the_new_place_boxes():
    boxes = load_setup()["boxes"]
    for name in ("Architecture", "Shops", "Restaurants"):
        assert boxes[name] == {"create": True, "inside": "Altri posti", "auto_file": True}
    assert boxes["DIY ideas and tutorials"] == {"create": True, "type": "diy", "auto_file": True}


def test_app_start_makes_setup_boxes(tmp_path, export_data, monkeypatch):
    from sorter.web import create_app
    setup = tmp_path / "setup.json"
    setup.write_text(json.dumps({"boxes": {"Workouts": {}, "Shops": {"create": True, "inside": "Workouts"}}}))
    monkeypatch.setenv("SORTER_BOX_SETUP", str(setup))
    db = tmp_path / "lib.db"
    conn = D.connect(db)
    import_export(conn, export_data)
    conn.close()
    create_app(db, auto_understand=False)
    assert "Workouts > Shops" in {b["path"] for b in D.flat_boxes(D.connect(db))}


def test_move_existing_once_and_auto_file(tmp_path, export_data, monkeypatch):
    from sorter.box_setup import create_missing, refile_suggested
    from sorter import pipeline as PL
    setup = tmp_path / "setup.json"
    rules = {"boxes": {"Claude tips": {"create": True, "type": "resources", "auto_file": True},
                       "Cafés": {"inside": "Claude tips", "move_existing": True}}}
    setup.write_text(json.dumps(rules))
    monkeypatch.setenv("SORTER_BOX_SETUP", str(setup))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    create_missing(conn, load_setup())
    paths = {b["path"]: b["id"] for b in D.flat_boxes(conn)}
    assert "Claude tips > Cafés" in paths
    D.move_box(conn, paths["Claude tips > Cafés"], None)  # the person moves it back: it stays there
    create_missing(conn, load_setup())
    assert "Cafés" in {b["path"] for b in D.flat_boxes(conn)}
    pid = D.list_posts(conn, None)[0]["id"]
    assert PL.auto_file(conn, pid, "Workouts") is False  # not an auto-file box
    conn.execute("INSERT INTO analysis (post_id, status, suggested_box) VALUES (?, 'done', 'Claude tips')", (pid,))
    conn.commit()
    assert refile_suggested(conn) == 1
    assert pid in {p["id"] for p in D.posts_in_boxes(conn, [paths["Claude tips"]])}
    assert refile_suggested(conn) == 0


def test_repo_setup_claude_box():
    b = load_setup()["boxes"]
    assert b["Claude plugins, connectors and tips"] == {"create": True, "type": "resources", "auto_file": True,
                                                    "inside": "AI", "move_existing": True}
    assert b["Claude tips"]["inside"] == "Claude plugins, connectors and tips" and b["Claude tips"]["move_existing"]
    assert all(b[n]["auto_file"] for n in ("Architecture", "Shops", "Restaurants", "DIY ideas and tutorials"))


def test_hide_switch_everywhere(tmp_path, export_data, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.box_setup import create_missing
    from sorter.publish.snapshot import load_settings
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    setup = tmp_path / "setup.json"
    setup.write_text(json.dumps({"boxes": {"Cafés": {"hide": True}}}))
    monkeypatch.setenv("SORTER_BOX_SETUP", str(setup))
    db = tmp_path / "lib.db"
    conn = D.connect(db)
    import_export(conn, export_data)
    assert create_missing(conn, load_setup()) == ["Cafés"]
    cafes = conn.execute("SELECT id FROM collections WHERE name = 'Cafés'").fetchone()[0]
    assert D.is_left_alone(conn, cafes) and cafes in D.hidden_boxes(conn)
    assert "Cafés" not in {b["path"] for b in D.flat_boxes(conn)}
    from sorter import config
    assert cafes in load_settings(config.data_dir())["hidden_boxes"]
    # unhidden from the home page, and not hidden again on the next start
    c = TestClient(create_app(db, auto_understand=False), base_url="http://127.0.0.1")
    home = c.get("/").text
    assert "Cafés" in home and 'aria-label="Hide Cafés"' in home
    r = c.post(f"/collections/{cafes}/hide", data={"to": "home"}, headers={"origin": "http://127.0.0.1"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#boxes"
    conn = D.connect(db)
    assert cafes not in D.hidden_boxes(conn) and not D.is_left_alone(conn, cafes)
    assert cafes not in load_settings(config.data_dir())["hidden_boxes"]
    create_app(db, auto_understand=False)
    assert cafes not in D.hidden_boxes(D.connect(db))


def test_repo_setup_hides_the_five():
    b = load_setup()["boxes"]
    assert all(b[n]["hide"] for n in ("??", "Stuff", "Funny dogs", "Poster inspo", "Travel daydreams"))
