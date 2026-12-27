"""Posts that mention several things: listed by each read, shown on Needs a look with Split into N, each thing filed
into its own box (places with their own pin), undoable; old posts found by the captions and reels scans. Leave
alone and hidden boxes are never scanned, listed, flagged, split or filed into."""
import json

from fastapi.testclient import TestClient

from sorter import bulk as BK, checks as CK, db as D, extract as X, split as SP
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.snapshot import build_snapshot
from sorter.web import create_app

ORIGIN = {"origin": "http://127.0.0.1:8765"}
TOUR = [{"kind": "places", "name": "Café Rosa", "city": "Lisbon", "slide": "1"},
        {"kind": "places", "name": "Bar Basso", "city": "Milan", "slide": "2"},
        {"kind": "books", "name": "Dune", "city": "", "slide": "0"}]
PINS = {"Café Rosa": ("38.71", "-9.14"), "Bar Basso": ("45.47", "9.22")}


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    places = D.create_box(conn, "Altri posti", "places")
    lisbon = D.create_subbox(conn, places, "Lisbon")
    milan = D.create_subbox(conn, places, "Milanazione")
    from sorter import about as AB
    AB.set_about(conn, lisbon, "Lisbon", "Portugal", lat=38.72, lon=-9.14)
    AB.set_about(conn, milan, "Milan", "Italy", lat=45.46, lon=9.19)
    books = D.create_box(conn, "Books", "books")
    pid = ids["GHI789"]  # in To sort in the fixture
    with conn:
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (pid,))
    return conn, ids, {"places": places, "lisbon": lisbon, "milan": milan, "books": books}


def boxes_of(conn, pid):
    return {b["id"] for b in D.boxes_for_post(conn, pid)}


def open_checks(conn, pid):
    return {r[0] for r in conn.execute("SELECT \"check\" FROM flags WHERE post_id = ? AND status = 'open'", (pid,))}


def test_the_read_lists_things_and_the_form_stays_small():
    assert "things" in X.SCHEMA["properties"] and "things" not in X.SCHEMA_CAPTION["properties"]
    assert "said out loud in a reel" in X.SYSTEM
    ex = X.Extraction(things=TOUR)
    assert len(SP.clean(ex.things)) == 3
    # unknown kinds, empty names and repeats are dropped; one thing alone is not "several"
    assert SP.clean([{"kind": "rocket", "name": "x"}, {"kind": "books", "name": " "},
                     {"kind": "books", "name": "Dune"}, {"kind": "books", "name": "dune"}]) == [
        {"kind": "books", "name": "Dune", "city": "", "country": "", "slide": 0}]


def test_several_things_raise_one_doubt_with_where_each_goes(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    assert len(SP.save(conn, pid, TOUR)) == 3
    CK.run_checks(conn, pid)
    assert "several_things" in open_checks(conn, pid) and "no_name" not in open_checks(conn, pid)
    f = next(x for x in CK.for_post(conn, pid) if x["check"] == "several_things")
    where = {s["name"]: s["box"]["id"] for s in f["detail"]["plan"]}
    assert where == {"Café Rosa": bx["lisbon"], "Bar Basso": bx["milan"], "Dune": bx["books"]}
    assert f["detail"]["n"] == 3 and '"Café Rosa"' in f["message"]
    # a single thing is not a split
    assert SP.save(conn, pid, TOUR[:1]) == [] and SP.to_split(conn, pid) == []


def test_split_files_every_thing_with_its_own_pin_and_undo_puts_it_back(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    SP.save(conn, pid, TOUR)
    CK.run_checks(conn, pid)
    fid = next(x["id"] for x in CK.for_post(conn, pid) if x["check"] == "several_things")
    looked = []

    def lookup(fields):
        looked.append(fields["name"])
        return PINS.get(fields["name"])

    res = CK.split(conn, fid, SP.pins(SP.to_split(conn, pid), lookup))
    assert looked == ["Café Rosa", "Bar Basso"]  # only places are looked up
    assert res["filed"] == 3 and res["missing"] == []
    assert {bx["lisbon"], bx["milan"], bx["books"]} <= boxes_of(conn, pid)
    assert "several_things" not in open_checks(conn, pid)
    pins = SP.map_pins(conn, D.descendant_ids(conn, bx["places"]))
    assert {(p["name"], round(p["lat"], 2)) for p in pins} == {("Café Rosa", 38.71), ("Bar Basso", 45.47)}
    # a new read never replaces a list that was split
    assert SP.save(conn, pid, TOUR[:2]) is None
    BK.undo(conn, res["batch"], backup=False)
    assert boxes_of(conn, pid) == set() and len(SP.to_split(conn, pid)) == 3
    assert "several_things" in open_checks(conn, pid)  # offered again


def test_a_place_with_no_city_box_goes_to_the_top_places_box_and_no_box_kind_is_said(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    SP.save(conn, pid, [{"kind": "places", "name": "Bryggen", "city": "Bergen"},
                        {"kind": "furniture", "name": "Oak stool"}])
    steps = SP.plan(conn, pid)
    assert steps[0]["box"]["id"] == bx["places"] and steps[1]["box"] is None
    res = SP.apply(conn, pid, {})
    assert res["filed"] == 1 and res["missing"] == ["Oak stool"] and bx["places"] in boxes_of(conn, pid)


def test_a_gift_guide_with_its_products_listed_raises_no_doubt(tmp_path, export_data):
    from sorter import products as PR
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    shop = D.create_box(conn, "Shopping", "shopping")
    D.add_to_box(conn, pid, shop)
    SP.save(conn, pid, [{"kind": "shopping", "name": "Pen"}, {"kind": "shopping", "name": "Mug"}])
    PR.save(conn, pid, [{"name": "Pen"}, {"name": "Mug"}])
    CK.run_checks(conn, pid)
    assert "several_things" not in open_checks(conn, pid)  # each product is its own entry already


def test_a_city_guide_already_in_its_city_box_is_not_ignored(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, bx["lisbon"])
    SP.save(conn, pid, [{"kind": "places", "name": "Café Rosa", "city": "Lisbon"},
                        {"kind": "places", "name": "Tasca do Chico", "city": "Lisbon"}])
    CK.run_checks(conn, pid)
    assert "several_things" in open_checks(conn, pid)
    assert [s["box"]["id"] for s in SP.plan(conn, pid)] == [bx["lisbon"], bx["lisbon"]]


def test_the_city_the_post_names_wins_over_a_far_pin(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    SP.save(conn, pid, TOUR)
    things = SP.to_split(conn, pid)
    # OpenStreetMap finds a "Café Rosa" in Milan: that pin is dropped, and the café still goes to Lisbon
    found = SP.pins(things, lambda f: ("45.46", "9.19") if f["name"] == "Café Rosa" else PINS.get(f["name"]), conn)
    assert 1 not in found and 2 in found
    SP.apply(conn, pid, found)
    rosa = SP.for_post(conn, pid)[0]
    assert rosa["box_id"] == bx["lisbon"] and rosa["lat"] is None


def test_a_place_with_no_city_goes_to_the_places_box_the_post_is_in(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, bx["milan"])
    SP.save(conn, pid, [{"kind": "places", "name": "Bar Basso"}, {"kind": "places", "name": "Pasticceria"}])
    assert {s["box"]["id"] for s in SP.plan(conn, pid)} == {bx["milan"]}


def test_the_panel_has_no_kind_column_and_the_box_you_pick_sets_the_kind(tmp_path, export_data, monkeypatch):
    db = tmp_path / "lib.db"
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    films = D.create_box(conn, "Films", "films_tv")
    SP.save(conn, pid, TOUR)
    CK.run_checks(conn, pid)
    fid = next(x["id"] for x in CK.for_post(conn, pid) if x["check"] == "several_things")
    monkeypatch.setattr("sorter.geocode.geocode", lambda fields: None)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8765")
    page = c.get("/needs-a-look").text
    assert 'name="box_1"' in page and 'name="name_new0"' in page
    assert 'name="kind_' not in page and ">Kind<" not in page  # you pick a box only
    # an added thing with no box picked is refused, with its name in the message
    r = c.post(f"/flags/{fid}/split", headers=ORIGIN, follow_redirects=False, data={
        "name_1": "Café Rosa", "city_1": "Lisbon", "box_1": "0",
        "name_new0": "Tasca do Chico", "city_new0": "Lisbon", "box_new0": "0"})
    assert r.status_code == 400 and "Tasca do Chico" in r.text
    assert len(SP.for_post(conn, pid)) == 3  # nothing changed
    r = c.post(f"/flags/{fid}/split", headers=ORIGIN, follow_redirects=False, data={
        "name_1": "Café Rosa", "city_1": "Lisbon", "box_1": str(bx["milan"]),  # your box wins
        "name_2": "", "city_2": "", "box_2": "0",  # dropped
        "name_3": "Dune", "city_3": "", "box_3": str(films),  # the film, not the book: the box says so
        "name_new0": "Tasca do Chico", "city_new0": "Lisbon", "box_new0": str(bx["lisbon"]),
        "name_new1": "", "city_new1": "", "box_new1": "0"})
    assert r.status_code == 303 and "Split+into+3" in r.headers["location"]
    got = {t["name"]: (t["kind"], t["box_id"]) for t in SP.for_post(conn, pid)}
    assert got == {"Café Rosa": ("places", bx["milan"]), "Dune": ("films_tv", films),
                   "Tasca do Chico": ("places", bx["lisbon"])}
    assert bx["books"] not in boxes_of(conn, pid)
    # a hidden box can't be picked by hand either
    hid = D.create_box(conn, "Secret", "places")
    D.set_hidden(conn, hid, True)
    assert hid not in {b["id"] for b in SP.box_choices(conn)}


def test_several_things_here_opens_the_panel_and_claude_lists_from_saved_text(tmp_path, export_data, monkeypatch):
    db = tmp_path / "lib.db"
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    save_card(conn, pid, fields={}, screen_text="LISBON GUIDE 1. CAFE ROSA 2. TASCA DO CHICO")
    asked = []

    def asker(req):
        asked.append(req["messages"][0]["content"][0]["text"])
        return [{"kind": "places", "name": "Café Rosa", "city": "Lisbon"}]

    monkeypatch.setattr(SP, "ask_claude", asker)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8765")
    r = c.post(f"/posts/{pid}/several", headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "Found+1" in r.headers["location"]
    assert "says it names several things" in asked[0] and "CAFE ROSA" in asked[0]
    assert [t["name"] for t in SP.to_split(conn, pid)] == ["Café Rosa"]  # one is enough when you said so
    f = next(x for x in CK.for_post(conn, pid) if x["check"] == "several_things")
    assert f["detail"]["you"] and "You said" in f["message"]
    page = c.get("/needs-a-look?show=several_things").text
    assert "Add one it missed" in page
    # every other doubt and the post page offer the button
    with conn:
        conn.execute("UPDATE flags SET status = 'resolved' WHERE id = ?", (f["id"],))
    CK.raise_phone_doubt(conn, ids["ABC123"], "")
    assert f'/posts/{ids["ABC123"]}/several' in c.get("/needs-a-look").text
    assert f"/posts/{ids['ABC123']}/several" in c.get(f"/posts/{ids['ABC123']}").text
    # pressing it again opens the closed panel again
    c.post(f"/posts/{pid}/several", headers=ORIGIN, follow_redirects=False)
    assert "several_things" in open_checks(conn, pid)


def test_left_alone_and_hidden_posts_are_never_listed_flagged_split_or_scanned(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    for code, how in (("ABC123", "alone"), ("DEF456", "hidden")):
        pid = ids[code]
        board = D.create_box(conn, f"Inspo {how}", "places")
        if how == "alone":
            D.set_leave_alone(conn, board, True)
        else:
            D.set_hidden(conn, board, True)
        D.add_to_box(conn, pid, board)
        with conn:
            conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')",
                         (pid,))
            conn.execute("INSERT OR REPLACE INTO export_meta (post_id, caption, kind) VALUES (?, ?, 'reel')",
                         (pid, "Five bars in Lisbon you must try: 1. Café Rosa 2. Bar Alto 3. Tasca"))
        assert SP.save(conn, pid, TOUR) is None and SP.for_post(conn, pid) == []
        CK.run_checks(conn, pid)
        assert "several_things" not in open_checks(conn, pid)
        for act in (lambda: SP.apply(conn, pid, {}), lambda: SP.say_several(conn, pid),
                    lambda: SP.edit(conn, pid, [{"idx": 0, "name": "x", "kind": "places"}])):
            try:
                act()
                raise AssertionError("touched an off post")
            except ValueError:
                pass
        called = []
        assert SP.look(conn, pid, asker=lambda req: called.append(req) or TOUR) == [] and called == []
        assert pid not in SP.scan_queue(conn, "captions") and pid not in SP.scan_queue(conn, "reels")
    # nothing is ever filed into an off box: the hidden "places" board is never a target
    off = SP.off_boxes(conn)
    pid = ids["GHI789"]
    SP.save(conn, pid, TOUR)
    assert all(s["box"] is None or s["box"]["id"] not in off for s in SP.plan(conn, pid))
    # and a post that moves into an off box after the scan button was pressed is skipped by the scan
    asked = []
    SP.scan(conn, [ids["ABC123"]], asker=lambda req: asked.append(req) or TOUR, workers=1)
    assert asked == []


def test_captions_scan_then_reels_scan_use_saved_text_only(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    a, b = ids["GHI789"], ids["ABC123"]
    with conn:
        conn.execute("DELETE FROM post_collections WHERE post_id = ?", (b,))  # b is in To sort too
        conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'none')", (b,))
        conn.execute("INSERT OR REPLACE INTO export_meta (post_id, caption, kind) VALUES (?, ?, 'reel')",
                     (a, "Our three favourite spots: Café Rosa in Lisbon, Bar Basso in Milan, and read Dune"))
        conn.execute("INSERT OR REPLACE INTO export_meta (post_id, caption, kind) VALUES (?, ?, 'reel')",
                     (b, "x"))  # too short for the captions scan
    save_card(conn, b, fields={}, transcript="First we go to Café Rosa in Lisbon, then Bar Basso in Milan")
    assert SP.scan_queue(conn, "captions") == [a]
    seen = []

    def asker(req):
        text = req["messages"][0]["content"][0]["text"]
        seen.append(text)
        return TOUR if "Café Rosa" in text else []

    st = SP.scan(conn, [a], how="captions", asker=asker, workers=1)
    assert st["found"] == 1 and st["done"] == 1 and "several_things" in open_checks(conn, a)
    assert SP.scan_queue(conn, "captions") == []  # never paid twice
    assert SP.scan_queue(conn, "reels") == [b]  # a is listed already; b is still in To sort with a transcript
    st = SP.scan(conn, [b], how="reels", asker=asker, workers=1)
    assert st["found"] == 1 and "<transcript>First we go to Café Rosa" in seen[-1]
    assert SP.scan_queue(conn, "reels") == []
    req = SP.scan_request("a", "caption", transcript="t")
    assert req["output_config"]["effort"] == "low" and req["model"] == X.MODEL_DEFAULT


def test_scan_stops_at_a_credit_problem(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]

    def broke(req):
        raise X.ClaudeUnavailable(X.SPEND_LIMIT)

    st = SP.scan(conn, [pid], asker=broke, workers=1)
    assert st["error"] == X.SPEND_LIMIT and st["done"] == 0 and not st["running"]
    assert SP.status(conn)["error"] == X.SPEND_LIMIT
    assert conn.execute("SELECT COUNT(*) FROM thing_scans").fetchone()[0] == 0  # not marked: asked again next time


def test_needs_a_look_page_shows_split_and_scan_costs_and_the_button_works(tmp_path, export_data, monkeypatch):
    db = tmp_path / "lib.db"
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    SP.save(conn, pid, TOUR)
    CK.run_checks(conn, pid)
    with conn:
        conn.execute("INSERT OR REPLACE INTO export_meta (post_id, caption, kind) VALUES (?, ?, 'p')",
                     (ids["ABC123"], "A long caption with three cafés: Rosa, Basso and Tasca, all great"))
        conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')",
                     (ids["ABC123"],))
    monkeypatch.setattr("sorter.geocode.geocode", lambda fields: PINS.get(fields["name"]))
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8765")
    r = c.get("/needs-a-look")
    assert r.status_code == 200 and "Several things in one post" in r.text and 'name="name_3" value="Dune"' in r.text
    assert "Scan 1 captions (about $" in r.text and "Altri posti &gt; Lisbon" in r.text
    fid = next(x["id"] for x in CK.for_post(conn, pid) if x["check"] == "several_things")
    r = c.post(f"/flags/{fid}/split", headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and "Split+into+3" in r.headers["location"]
    assert {bx["lisbon"], bx["milan"], bx["books"]} <= boxes_of(conn, pid)
    r = c.get(f"/posts/{pid}")
    assert "Things in this post (3)" in r.text and "own pin on the map" in r.text
    r = c.get(f"/collections/{bx['lisbon']}")
    assert "Here: <strong>Café Rosa</strong>" in r.text and "Bar Basso" not in r.text
    pins = c.get(f"/collections/{bx['places']}/places.json").json()
    assert {p["name"] for p in pins} >= {"Café Rosa", "Bar Basso"}


def test_the_split_doubt_never_goes_up_to_the_phone(tmp_path, export_data):
    conn, ids, bx = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, bx["books"])  # so the post itself is on the phone
    SP.save(conn, pid, TOUR)
    CK.run_checks(conn, pid)
    assert "several_things" in open_checks(conn, pid)
    s = build_snapshot(conn, hidden_boxes=[], now=1)
    assert not [f for f in s.index.get("flags", []) if f["post"] == pid and "Several" in f["kind"]]
    assert json.dumps(s.index).count("Several things") == 0


def test_a_sub_box_has_no_type_picker_on_home_and_pages_show_no_type_line(tmp_path, export_data):
    db = tmp_path / "lib.db"
    conn, ids, bx = lib(tmp_path, export_data)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8765")
    home = c.get("/").text
    assert 'aria-label="What Altri posti holds"' in home  # a top box keeps its picker
    lisbon = next(b for b in D.flat_boxes(conn) if b["id"] == bx["lisbon"])
    assert f'aria-label="What {lisbon["path"]} holds"' not in home  # sub-box: holds what the box above holds
    assert "Places, from above" in home
    box_page = c.get(f"/collections/{bx['lisbon']}").text
    assert "Type: " not in box_page
    pid = ids["GHI789"]
    assert "· type:" not in c.get(f"/posts/{pid}").text
