"""Place and date checks: what a box is about, pin in another city, same place on the map, closed places, dates."""
import json
import time

from fastapi.testclient import TestClient

from sorter import about as AB
from sorter import checks as CK
from sorter import db as D
from sorter import dupes as DU
from sorter import placecheck as PC
from sorter import stillopen as SO
from sorter.box_setup import create_missing, load_setup
from sorter.cards import get_card, save_card
from sorter.web import create_app

MILAN = (45.4642, 9.19)
ROME = (41.9028, 12.4964)


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Altri posti', 'places', 'instagram')").lastrowid
        milan = conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Milanazione', 'none', 'instagram', ?)", (places,)).lastrowid
        rome = conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Romanazione', 'none', 'instagram', ?)", (places,)).lastrowid
        japan = conn.execute("INSERT INTO collections (name, type, source, parent_id) VALUES ('Giapponesaziooone', 'none', 'instagram', ?)", (places,)).lastrowid
    AB.set_about(conn, milan, "Milan", "Italy", lat=MILAN[0], lon=MILAN[1])
    AB.set_about(conn, rome, "Rome", "Italy", lat=ROME[0], lon=ROME[1])
    AB.set_about(conn, japan, "", "Japan")
    return conn, places, milan, rome, japan


def post(conn, code, box, fields, saved_at=1_766_000_000):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES (?, 'u', 'me', 1, ?)",
                           (code, saved_at)).lastrowid
        if box:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'instagram')", (pid, box))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (pid,))
    save_card(conn, pid, fields=fields, sources={k: "ai" for k in fields})
    return pid


def flags(conn, pid):
    return {r[0]: json.loads(r[1]) for r in conn.execute(
        'SELECT "check", detail FROM flags WHERE post_id = ? AND status = \'open\'', (pid,))}


def test_setup_file_seeds_what_boxes_are_about_once(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        cid = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Milanazione', 'none', 'instagram')").lastrowid
        kid = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Koreazione', 'none', 'instagram')").lastrowid
    create_missing(conn, load_setup())
    assert AB.get_about(conn, cid) == {"city": "Milan", "country": "Italy", "lat": 45.4642, "lon": 9.19}
    assert AB.get_about(conn, kid) == {"country": "South Korea"}
    assert AB.city_coords(conn, "milan", "italia")[:2] == (45.4642, 9.19)  # known for cards saying Milan
    AB.set_about(conn, cid, "Milano", "Italy", lat=1, lon=2)
    create_missing(conn, load_setup())
    assert AB.get_about(conn, cid)["city"] == "Milano"  # yours is kept


def test_reading_step_is_told_what_the_box_is_about(tmp_path):
    from sorter import extract as X
    conn, places, milan, *_ = setup(tmp_path)
    pid = post(conn, "a", milan, {"name": "Bar Basso"})
    req = X.build_request(author="a", caption="c", boxes=[("Altri posti > Milanazione", "none", "Milan, Italy")],
                          in_boxes=AB.paths_with_about(conn, pid))
    text = req["messages"][0]["content"][-1]["text"]
    assert "Altri posti &gt; Milanazione (No type yet; about: Milan, Italy)" in req["system"][1]["text"]  # cached box list
    assert "This post is saved in: Altri posti &gt; Milanazione (about: Milan, Italy)" in text


def test_pin_in_another_city_than_its_box(tmp_path):
    conn, places, milan, rome, japan = setup(tmp_path)
    pid = post(conn, "a", rome, {"name": "Bar Basso", "city": "Rome", "lat": str(MILAN[0] + 0.01), "lon": str(MILAN[1])})
    CK.run_checks(conn, pid)
    f = flags(conn, pid)["wrong_city"]
    assert f["target"]["id"] == milan and f["from"] == [rome]
    assert "km from Rome" in conn.execute("SELECT message FROM flags WHERE \"check\" = 'wrong_city'").fetchone()[0]
    fid = conn.execute("SELECT id FROM flags WHERE \"check\" = 'wrong_city'").fetchone()[0]
    CK.move(conn, fid, milan)
    assert {b["id"] for b in D.boxes_for_post(conn, pid)} == {milan}
    card = get_card(conn, pid)
    assert card["fields"]["city"] == "Milan" and card["sources"]["city"] == "you"
    assert "wrong_city" not in flags(conn, pid)


def test_a_post_in_two_city_boxes_is_fine_when_one_fits(tmp_path):
    conn, places, milan, rome, japan = setup(tmp_path)
    pid = post(conn, "a", rome, {"name": "Bar Basso", "city": "Milan", "lat": str(MILAN[0]), "lon": str(MILAN[1])})
    D.add_to_box(conn, pid, milan)
    CK.run_checks(conn, pid)
    assert "wrong_city" not in flags(conn, pid)


def test_country_boxes(tmp_path):
    conn, places, milan, rome, japan = setup(tmp_path)
    ok = post(conn, "a", japan, {"name": "Ichiran", "city": "Tokyo", "country": "Giappone", "lat": "35.6", "lon": "139.7"})
    off = post(conn, "b", japan, {"name": "Luini", "city": "Milano", "country": "Italia", "lat": str(MILAN[0]), "lon": str(MILAN[1])})
    for p in (ok, off):
        CK.run_checks(conn, p)
    assert "wrong_city" not in flags(conn, ok)
    assert flags(conn, off)["wrong_city"]["target"]["id"] == milan


def test_unknown_city_or_no_pin_says_nothing(tmp_path):
    conn, places, milan, *_ = setup(tmp_path)
    nopin = post(conn, "a", milan, {"name": "Bar Basso", "city": "Milan"})
    unknown = post(conn, "b", places, {"name": "X", "city": "Nowhere", "lat": "1", "lon": "1"})
    for p in (nopin, unknown):
        CK.run_checks(conn, p)
    assert "wrong_city" not in flags(conn, nopin) and "wrong_city" not in flags(conn, unknown)


def test_card_city_far_from_pin_once_the_city_is_known(tmp_path):
    conn, places, *_ = setup(tmp_path)
    pid = post(conn, "a", places, {"name": "X", "city": "Bergen", "country": "Norway", "lat": "59.91", "lon": "10.75"})
    calls = []
    r = AB.look_up_all(conn, lookup=lambda q: calls.append(q) or {"lat": "60.39", "lon": "5.32", "address": {"country": "Norge"}})
    assert calls == ["Bergen, Norway"] and r["cities"] == 1
    assert "wrong_city" in flags(conn, pid)
    AB.look_up_all(conn, lookup=lambda q: calls.append(q))
    assert len(calls) == 1  # looked up once


def test_no_city_offers_the_box_city(tmp_path):
    conn, places, milan, *_ = setup(tmp_path)
    pid = post(conn, "a", milan, {"name": "Bar Basso"})
    CK.run_checks(conn, pid)
    assert flags(conn, pid)["no_city"]["suggest"] == "Milan"
    inbox = post(conn, "b", None, {"name": "Bar Basso"})
    CK.run_checks(conn, inbox)
    assert "no_city" not in flags(conn, inbox)  # still in To sort: not nagged


def test_same_place_on_the_map_is_a_duplicate(tmp_path):
    conn, places, milan, *_ = setup(tmp_path)
    a = post(conn, "a", milan, {"name": "Bar Basso", "city": "Milan"})
    b = post(conn, "b", milan, {"name": "Basso", "city": "Milano"})
    hit = {"status": "confirmed", "found_address": "Via Plinio 39, Milano", "source": "openstreetmap", "url": "",
           "note": "", "lat": None, "lon": None, "osm": "node/42"}
    for p in (a, b):
        PC.check_post(conn, p, checker=lambda f: dict(hit))
    groups = DU.find_duplicates(conn)
    assert groups == [{"ids": [a, b], "reason": "Same place on the map: Bar Basso, Milan"}]
    assert DU.matches_for(conn, a) == [b]
    with conn:  # bookkeeping rows (when a place was last asked about) are not identities
        conn.execute("DELETE FROM identities")
        conn.execute("INSERT INTO identities (post_id, source, ref) VALUES (?, 'still_open', '1'), (?, 'still_open', '1')", (a, b))
    assert DU.find_duplicates(conn) == []


def test_upgrade_takes_identities_from_old_checks(tmp_path):
    import sqlite3
    conn = D.connect(tmp_path / "library.db")
    pid = post(conn, "a", None, {"name": "X"})
    PC.ensure_table(conn)
    with conn:
        conn.execute("INSERT INTO place_checks (post_id, status, query, osm) VALUES (?, 'confirmed', 'q', 'way/7')", (pid,))
        conn.execute("DELETE FROM identities")
    D._seed_identities(conn)
    assert tuple(conn.execute("SELECT source, ref FROM identities").fetchone()) == ("osm", "way/7")


def test_openstreetmap_closed_markers():
    assert PC.osm_says_closed({"extratags": {"disused:amenity": "bar"}})
    assert PC.osm_says_closed({"extratags": {"opening_hours": "closed"}})
    assert PC.osm_says_closed({"extratags": {"end_date": "2020-05"}})
    assert not PC.osm_says_closed({"extratags": {"end_date": "2999"}})
    assert not PC.osm_says_closed({"extratags": {"opening_hours": "Mo-Fr 08:00-18:00"}})
    hit = {"lat": "1", "lon": "2", "osm_type": "node", "osm_id": 5, "address": {"road": "Via Plinio", "house_number": "39",
           "city": "Milano"}, "namedetails": {"name": "Bar Basso"}, "extratags": {"was:amenity": "bar"}}
    res = PC.check_fields({"name": "Bar Basso", "address": "Via Plinio 39", "city": "Milano"}, osm=lambda q: hit)
    assert res["status"] == "closed" and "OpenStreetMap" in res["note"]


def test_still_open_check_costs_first_then_flags_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, *_ = setup(tmp_path)
    a = post(conn, "a", milan, {"name": "Bar Basso", "city": "Milan"})
    b = post(conn, "b", milan, {"name": "Luini", "city": "Milan"})
    assert SO.candidates(conn, places) == [b, a] or set(SO.candidates(conn, places)) == {a, b}
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    page = c.get(f"/collections/{places}/still-open").text
    assert "Check 2 places" in page and "$0.03" in page
    answers = {"Bar Basso": {"found": True, "closed_for_good": True, "source_url": "https://x.example/closed",
                             "_urls": ["https://x.example/closed"], "note": "Closed in 2025."},
               "Luini": {"found": True, "closed_for_good": False}}
    st = SO.run(conn, places, SO.candidates(conn, places), asker=lambda f: answers[f["name"]])
    assert st["done"] == 2 and st["closed"] == 1 and not st["running"]
    assert flags(conn, a)["may_be_closed"]["url"] == "https://x.example/closed"
    assert "may_be_closed" not in flags(conn, b)
    assert SO.candidates(conn, places) == []  # asked: not again for three months


def test_date_far_before_saving_moves_to_next_year(tmp_path):
    conn, places, milan, *_ = setup(tmp_path)
    saved = int(time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, 0)))
    pid = post(conn, "a", milan, {"name": "Market", "city": "Milan"}, saved_at=saved)
    with conn:
        conn.execute("INSERT INTO events (post_id, title, kind, place, start_date, end_date) VALUES (?, 'Xmas market', 'market', '', '2026-01-10', '2026-01-12')", (pid,))
        conn.execute("INSERT INTO events (post_id, title, kind, place, start_date) VALUES (?, 'Soon', 'event', '', '2026-12-01')", (pid,))
    CK.run_checks(conn, pid)
    f = flags(conn, pid)
    assert f["date_early"]["year"] == 2027
    fid = conn.execute("SELECT id FROM flags WHERE \"check\" = 'date_early'").fetchone()[0]
    CK.next_year(conn, fid)
    rows = conn.execute("SELECT start_date, end_date FROM events WHERE post_id = ? ORDER BY start_date", (pid,)).fetchall()
    assert [tuple(r) for r in rows] == [("2026-12-01", None), ("2027-01-10", "2027-01-12")]
    CK.run_checks(conn, pid)
    assert "date_early" not in flags(conn, pid)


def test_event_venues_get_a_pin_or_a_flag(tmp_path):
    conn, places, milan, *_ = setup(tmp_path)
    pid = post(conn, "a", milan, {"name": "Studio", "city": "Milan"})
    with conn:
        conn.execute("INSERT INTO events (post_id, title, kind, place, city, start_date) VALUES (?, 'Guest spot', 'guest_spot', 'Inkhouse', 'Milan', '2027-02-01')", (pid,))
        conn.execute("INSERT INTO events (post_id, title, kind, place, city, start_date) VALUES (?, 'Market', 'market', 'Nowhere hall', 'Milan', '2027-03-01')", (pid,))
    r = AB.look_up_all(conn, lookup=lambda q: {"lat": "45.47", "lon": "9.2"} if q.startswith("Inkhouse") else None)
    assert r["pinned"] == 1
    assert conn.execute("SELECT lat FROM events WHERE place = 'Inkhouse'").fetchone()[0] == 45.47
    assert "no_pin" in flags(conn, pid)


def test_box_page_edits_what_it_is_about(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, *_ = setup(tmp_path)
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    page = c.get(f"/collections/{milan}").text
    assert 'value="Milan"' in page
    assert "Check these are still open" in c.get(f"/collections/{places}").text
    from sorter import geocode as G
    monkeypatch.setattr(G, "search", lambda q: {"lat": "45.65", "lon": "13.78", "address": {"country": "Italia"}})
    c.post(f"/collections/{milan}/about", data={"city": "Trieste", "country": "Italy"})
    assert AB.get_about(conn, milan) == {"city": "Trieste", "country": "Italy", "lat": 45.65, "lon": 13.78}


def test_needs_a_look_shows_the_new_buttons(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, milan, rome, _ = setup(tmp_path)
    pid = post(conn, "a", rome, {"name": "Bar Basso", "city": "Rome", "lat": str(MILAN[0]), "lon": str(MILAN[1])})
    other = post(conn, "b", milan, {"name": "Luini"})
    for p in (pid, other):
        CK.run_checks(conn, p)
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    page = c.get("/needs-a-look").text
    assert "Move to Altri posti &gt; Milanazione" in page and 'Use "Milan"' in page
