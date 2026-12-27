"""Films you add by hand (my_films.json): they join your films box as "to watch" and never touch Instagram."""
import json

import pytest

from sorter import catch_up, db as D, my_films as MF, pipeline as P, public_test
from sorter.cards import get_card, save_card
from sorter.importer import import_export
from sorter.publish.phone import phone_data
from sorter.publish.snapshot import build_snapshot

REPO_FILE = MF.FILE  # before conftest points it elsewhere
FILM = {"id": "my-dune", "title": "Dune", "kind": "film", "year": "2021", "genre": "Science fiction",
        "creator": "Denis Villeneuve", "link": "https://en.wikipedia.org/wiki/Dune_(2021_film)",
        "summary": "A family takes over a desert planet."}


@pytest.fixture
def conn(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    f = tmp_path / "films.json"
    f.write_text(json.dumps([FILM]), encoding="utf-8")
    monkeypatch.setattr(MF, "FILE", f)
    c = D.connect(tmp_path / "lib.db")
    import_export(c, export_data)
    return c


def film_id(conn):
    row = conn.execute("SELECT id FROM posts WHERE shortcode = 'my-dune'").fetchone()
    return row and row[0]


def test_film_joins_the_films_box_as_to_watch(conn):
    box = D.create_box(conn, "Cinema", "films_tv")
    assert MF.add_missing(conn) == ["Dune"]
    pid = film_id(conn)
    assert [b["id"] for b in D.boxes_for_post(conn, pid)] == [box]
    card = get_card(conn, pid)
    assert card["fields"] == {"title": "Dune", "kind": "film", "year": "2021", "genre": "Science fiction",
                              "creator": "Denis Villeneuve", "status": "to watch"}
    assert card["summary"] == FILM["summary"]


def test_films_box_is_made_when_there_is_none(conn):
    MF.add_missing(conn)
    assert [b["type"] for b in D.boxes_for_post(conn, film_id(conn)) for b in [D.get_collection(conn, b["id"])]] \
        == ["films_tv"]


def test_added_once_and_your_changes_stay(conn):
    box = D.create_box(conn, "Cinema", "films_tv")
    MF.add_missing(conn)
    pid = film_id(conn)
    save_card(conn, pid, fields={"title": "Dune", "status": "watched"})
    D.remove_from_box(conn, pid, box)
    assert MF.add_missing(conn) == []
    assert get_card(conn, pid)["fields"]["status"] == "watched" and D.boxes_for_post(conn, pid) == []


@pytest.mark.parametrize("switch", [D.set_leave_alone, D.set_hidden])
def test_leave_alone_and_hidden_films_boxes_are_skipped(conn, switch):
    private = D.create_box(conn, "Private films", "films_tv")
    switch(conn, private, True)
    assert MF.add_missing(conn) == [] and film_id(conn) is None  # nowhere allowed to put it
    box = D.create_box(conn, "Cinema", "films_tv")
    MF.add_missing(conn)
    assert [b["id"] for b in D.boxes_for_post(conn, film_id(conn))] == [box]


def test_never_read_from_instagram_or_by_claude(conn):
    MF.add_missing(conn)
    pid = film_id(conn)
    save_card(conn, pid, summary="ingredients and recipe: 200 g flour, bake in the oven")

    def no(*a, **k):
        raise AssertionError("asked Instagram")
    out = P.understand_post(conn, pid, P.Stages(fetch=no, fetch_comments=no, extract=no))
    assert out["ok"] is False and "by hand" in out["error"]
    assert pid not in P.batch_queue(conn, redo=True) and pid not in P.batch_queue(conn)
    assert pid not in catch_up.candidates(conn)
    assert pid not in {p["id"] for p in public_test.pick(conn, 1000)}


def test_links_open_the_films_page_not_instagram(conn, tmp_path):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    box = D.create_box(conn, "Cinema", "films_tv")
    MF.add_missing(conn)
    pid = film_id(conn)
    snap = build_snapshot(conn, hidden_boxes=set(), now=1)
    assert snap.cards[pid]["url"] == FILM["link"]
    _, groups = phone_data(conn, snap, tmp_path / "thumbs", ["media"])
    entry = next(p for p in groups["media"]["posts"] if p["id"] == pid)
    assert (entry["url"], entry["status"], entry["kind"]) == (FILM["link"], "to watch", "Movies")
    web = TestClient(create_app(tmp_path / "lib.db", auto_understand=False), base_url="http://127.0.0.1:8765")
    for page in (f"/posts/{pid}", f"/collections/{box}"):
        html = web.get(page).text
        assert FILM["link"] in html and "Open on Instagram" not in html
    assert "/understand" not in web.get(f"/posts/{pid}").text


def test_app_start_adds_the_films(tmp_path, conn):
    from sorter.web import create_app
    create_app(tmp_path / "lib.db", auto_understand=False)
    assert film_id(conn)


def test_broken_file_or_entry_adds_nothing(conn, tmp_path):
    MF.FILE.write_text("{oops", encoding="utf-8")
    assert MF.add_missing(conn) == []
    MF.FILE.write_text(json.dumps([{"id": "my-x"}, {**FILM, "link": "javascript:alert(1)"}, 3]), encoding="utf-8")
    assert MF.add_missing(conn) == []


def test_every_film_in_the_repo_file_is_valid():
    raw = json.loads(REPO_FILE.read_text(encoding="utf-8"))
    assert len(MF.read_all(REPO_FILE)) == len(raw) == len({f["id"] for f in raw})
