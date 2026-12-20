"""Catalogue look-ups (Wikidata, Open Library, TMDB with your key) and tidy names."""
import json

from fastapi.testclient import TestClient

from sorter import bulk as BK
from sorter import catalogue as CT
from sorter import checks as CK
from sorter import db as D
from sorter import dupes as DU
from sorter import tidy as TD
from sorter.cards import get_card, save_card
from sorter.web import create_app


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        films = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Films', 'films_tv', 'user')").lastrowid
        books = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Books', 'books', 'user')").lastrowid
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Places', 'places', 'user')").lastrowid
    return conn, films, books, places


def post(conn, code, box, fields, sources=None):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', 'me', 1)", (code,)).lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, box))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'none')", (pid,))
    save_card(conn, pid, fields=fields, sources=sources or {k: "ai" for k in fields})
    return pid


HEAT = [{"ref": "Q190908", "title": "Heat", "year": "1995", "kind": "film", "creator": "Michael Mann"},
        {"ref": "Q1", "title": "Heat", "year": "1986", "kind": "film", "creator": "Dick Richards"},
        {"ref": "Q2", "title": "Heat", "year": "2013", "kind": "film", "creator": "Paul Feig"},
        {"ref": "Q3", "title": "Heat", "year": "1972", "kind": "film", "creator": "Paul Morrissey"},
        {"ref": "Q4", "title": "Heat Wave", "year": "2000", "kind": "film", "creator": "X"}]


def test_one_clear_match_fills_empty_fields_and_confirms_the_title(tmp_path):
    conn, films, *_ = setup(tmp_path)
    pid = post(conn, "a", films, {"title": "Heat", "year": "1995", "creator": ""})
    assert CT.look_up_post(conn, pid, films=lambda t: HEAT) == "filled"
    card = get_card(conn, pid)
    assert card["fields"]["creator"] == "Michael Mann" and card["sources"]["creator"] == "lookup"
    assert card["fields"]["kind"] == "film" and card["sources"]["title"] == "confirmed"
    assert tuple(conn.execute("SELECT source, ref FROM identities").fetchone()) == ("wikidata", "Q190908")
    calls = []
    CT.look_up_post(conn, pid, films=lambda t: calls.append(t) or HEAT)
    assert calls == []  # looked up once


def test_your_fields_are_never_changed(tmp_path):
    conn, films, *_ = setup(tmp_path)
    pid = post(conn, "a", films, {"title": "Heat", "year": "1995", "creator": "Me"}, sources={"title": "you", "year": "you", "creator": "you"})
    CT.look_up_post(conn, pid, films=lambda t: HEAT)
    card = get_card(conn, pid)
    assert card["fields"]["creator"] == "Me" and card["sources"]["title"] == "you"


def test_several_matches_ask_which_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, films, *_ = setup(tmp_path)
    pid = post(conn, "a", films, {"title": "Heat"})
    assert CT.look_up_post(conn, pid, films=lambda t: HEAT) == "choose"
    f = conn.execute("SELECT id, detail FROM flags WHERE \"check\" = 'pick_match' AND status = 'open'").fetchone()
    opts = json.loads(f["detail"])["options"]
    assert [o["year"] for o in opts] == ["1995", "1986", "2013"]
    CK.run_checks(conn, pid)  # the regular checks leave this doubt open
    assert conn.execute("SELECT status FROM flags WHERE id = ?", (f["id"],)).fetchone()[0] == "open"
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    assert "Heat (1986), Dick Richards" in c.get("/needs-a-look").text
    c.post(f"/flags/{f['id']}/pick", data={"target_id": "1"})
    assert get_card(conn, pid)["fields"]["year"] == "1986"


def test_a_year_no_match_has_says_nothing(tmp_path):
    conn, films, *_ = setup(tmp_path)
    pid = post(conn, "a", films, {"title": "Heat", "year": "2024"})
    assert CT.look_up_post(conn, pid, films=lambda t: HEAT) == "none"
    assert conn.execute("SELECT COUNT(*) FROM flags").fetchone()[0] == 0


def test_books_and_same_book_duplicates(tmp_path):
    conn, _, books, _ = setup(tmp_path)
    found = [{"ref": "/works/OL1W", "title": "The Left Hand of Darkness", "writer": "Ursula K. Le Guin", "year": "1969"}]
    a = post(conn, "a", books, {"title": "The left hand of darkness"})
    b = post(conn, "b", books, {"title": "Left Hand of Darkness"})
    for p in (a, b):
        CT.look_up_post(conn, p, books=lambda t, w: found)
    assert get_card(conn, a)["fields"]["writer"] == "Ursula K. Le Guin"
    assert get_card(conn, a)["fields"]["year"] == "1969"
    assert any(g["reason"].startswith("Same book") and g["ids"] == [a, b] for g in DU.find_duplicates(conn))


def test_where_to_watch_only_with_a_key(tmp_path):
    conn, films, *_ = setup(tmp_path)
    pid = post(conn, "a", films, {"title": "Heat", "year": "1995", "where_to_watch": "cinema"})
    asked = []
    where = lambda t, y, k, key, region: asked.append((t, y, k, key, region)) or "Netflix, MUBI"
    CT.look_up_post(conn, pid, films=lambda t: HEAT, where=where)
    assert asked == [] and get_card(conn, pid)["fields"]["where_to_watch"] == "cinema"
    CT.look_up_post(conn, pid, films=lambda t: HEAT, where=where, tmdb_key="k", region="IT")
    assert asked == [("Heat", "1995", "film", "k", "IT")]
    card = get_card(conn, pid)
    assert card["fields"]["where_to_watch"] == "Netflix, MUBI" and card["sources"]["where_to_watch"] == "lookup"


def test_wikidata_parser():
    def get(url, params):
        if params["action"] == "wbsearchentities":
            return {"search": [{"id": "Q190908"}, {"id": "Q99"}]}
        if params["props"] == "claims|labels":
            return {"entities": {
                "Q190908": {"labels": {"en": {"value": "Heat"}}, "claims": {
                    "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q11424"}}}}],
                    "P577": [{"mainsnak": {"datavalue": {"value": {"time": "+1995-12-15T00:00:00Z"}}}}],
                    "P57": [{"mainsnak": {"datavalue": {"value": {"id": "Q174"}}}}]}},
                "Q99": {"labels": {"en": {"value": "Heat"}}, "claims": {
                    "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]}}}}
        return {"entities": {"Q174": {"labels": {"en": {"value": "Michael Mann"}}}}}
    assert CT.wikidata_films("Heat", get=get) == [
        {"ref": "Q190908", "title": "Heat", "year": "1995", "kind": "film", "creator": "Michael Mann"}]


def test_tmdb_parser():
    def get(url, params):
        if "/search/movie" in url:
            assert params["year"] == "1995"
            return {"results": [{"id": 949, "title": "Heat"}]}
        assert url.endswith("/movie/949/watch/providers")
        return {"results": {"IT": {"flatrate": [{"provider_name": "Netflix"}], "ads": [{"provider_name": "Pluto TV"}]}}}
    assert CT.tmdb_where("Heat", "1995", "film", "k", "it", get=get) == "Netflix, Pluto TV"


def test_open_library_parser():
    get = lambda url, params: {"docs": [{"key": "/works/OL1W", "title": "Dune", "author_name": ["Frank Herbert"], "first_publish_year": 1965}]}
    assert CT.openlibrary_books("Dune", get=get) == [{"ref": "/works/OL1W", "title": "Dune", "writer": "Frank Herbert", "year": "1965"}]


def test_tidy_names_suggest_accept_undo_and_remember(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, _, _, places = setup(tmp_path)
    ids = [post(conn, f"m{i}", places, {"name": f"P{i}", "city": c})
           for i, c in enumerate(["Milan", "Milan", "Milan", "Milano", "milan", "Rome", "Oslo"])]
    save_card(conn, ids[0], tags="coffee, Coffee shop")
    save_card(conn, ids[1], tags="cofee")
    assert TD.refresh(conn) == 2
    sug = {s["field"]: s for s in TD.suggestions(conn)}
    assert sug["city"]["variants"] == [("Milan", 3), ("Milano", 1), ("milan", 1)]
    assert {v for v, _ in sug["tags"]["variants"]} == {"coffee", "cofee"}
    c = TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")
    assert 'Use &#34;Milan&#34; for all' in c.get("/needs-a-look").text or 'Use "Milan" for all' in c.get("/needs-a-look").text
    c.post(f"/tidy/{sug['city']['id']}/use", data={"value": "Milan"})
    assert {get_card(conn, p)["fields"]["city"] for p in ids[:5]} == {"Milan"}
    fields, tags = TD.apply_aliases(conn, {"city": "MILANO"}, "x")
    assert fields["city"] == "Milan"
    bid = conn.execute("SELECT id FROM batches WHERE kind = 'tidy'").fetchone()[0]
    BK.undo(conn, bid, backup=False)
    assert get_card(conn, ids[3])["fields"]["city"] == "Milano"
    assert conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0] == 0
    TD.decline(conn, sug["tags"]["id"])
    TD.refresh(conn)
    assert "tags" not in {s["field"] for s in TD.suggestions(conn)}  # "Not the same" is remembered


def test_cities_the_map_puts_together(tmp_path):
    from sorter import about as AB
    conn, _, _, places = setup(tmp_path)
    post(conn, "a", places, {"name": "A", "city": "Gdańsk"})
    post(conn, "b", places, {"name": "B", "city": "Danzica"})
    AB.remember_city(conn, "Gdańsk", lookup=lambda q: {"lat": "54.35", "lon": "18.65"})
    AB.remember_city(conn, "Danzica", lookup=lambda q: {"lat": "54.36", "lon": "18.64"})
    assert [sorted(v for v, _ in g) for g in TD.find_groups(conn, "city")] == [["Danzica", "Gdańsk"]]


def test_close_spellings():
    assert TD.close("Milan", "Milano") and TD.close("Copenhagen", "Copenaghen") and TD.close("fine line", "fineline")
    assert not TD.close("Bari", "Bara") and not TD.close("Paris", "Parma") and not TD.close("Rome", "Oslo")
