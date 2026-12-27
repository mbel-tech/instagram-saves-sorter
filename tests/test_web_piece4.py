from fastapi.testclient import TestClient
from PIL import Image

from sorter import db as D, pipeline as P
from sorter.cards import get_card, save_card
from sorter.extract import Extraction
from sorter.importer import import_export
from sorter.web import create_app
from tests.test_pipeline import EX, COMMENTS, stages


def app(tmp_path, export_data, ex=EX, **kw):
    dbp = tmp_path / "lib.db"
    conn = D.connect(dbp)
    import_export(conn, export_data)
    st = stages(tmp_path, ex, comments=COMMENTS, **kw)
    c = TestClient(create_app(dbp, stages=st), base_url="http://127.0.0.1:8765")
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return c, conn, ids


def test_understand_button_then_suggestions(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    pid = ids["GHI789"]
    assert "Understand this post" in c.get(f"/posts/{pid}").text
    r = c.post(f"/posts/{pid}/understand", follow_redirects=False)
    assert r.status_code == 303
    page = c.get(f"/posts/{pid}").text
    assert "Claude found no box for this yet" in page and "Tattoo flash" in page and "Guest spot" in page and "2027-01-03" in page
    assert "From the comments: @inkby.mia (2 of 3)" in page
    # accept the new-box suggestion: a box of the suggested type is made and the post goes in
    r = c.post(f"/posts/{pid}/accept", data={"action": "new", "name": "Tattoo flash", "type": "tattoo_artists"},
               follow_redirects=False)
    assert r.status_code == 303
    box = [b for b in D.box_tree(conn) if b["name"] == "Tattoo flash"][0]
    assert box["type"] == "tattoo_artists" and box["source"] == "user" and D.inbox_count(conn) == 0
    # accepting again reuses the box instead of failing
    assert c.post(f"/posts/{pid}/accept", data={"action": "new", "name": "Tattoo flash",
                                                "type": "tattoo_artists"}).status_code == 200
    assert c.post(f"/posts/{pid}/accept", data={"action": "new", "name": "x", "type": "bogus"}).status_code == 400
    # thumbnails are served and shown in lists
    assert c.get("/thumbs/GHI789.webp").headers["content-type"] == "image/webp"
    assert c.get("/thumbs/..%2Flib.db.webp").status_code == 404
    assert '/thumbs/GHI789.webp' in c.get(f"/collections/{box['id']}").text


def test_understand_failure_is_shown(tmp_path, export_data):
    from sorter.fetch import FetchError
    c, conn, ids = app(tmp_path, export_data, fail=FetchError("Log in to Instagram in Firefox"))
    pid = ids["GHI789"]
    c.post(f"/posts/{pid}/understand")
    assert "Log in to Instagram in Firefox" in c.get(f"/posts/{pid}").text


def test_put_in_user_box_of_suggested_type(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    mine = D.create_box(conn, "Artists", "tattoo_artists")
    pid = ids["GHI789"]
    c.post(f"/posts/{pid}/understand")
    assert "Put it in Artists" in c.get(f"/posts/{pid}").text
    c.post(f"/posts/{pid}/accept", data={"action": "box", "collection_id": mine})
    assert [b["id"] for b in D.boxes_for_post(conn, pid)] == [mine]
    ig = [x["id"] for x in D.list_collections(conn) if x["name"] == "Workouts"][0]
    c.post(f"/posts/{pid}/accept", data={"action": "box", "collection_id": ig})  # Instagram collections are fine now
    assert ig in [b["id"] for b in D.boxes_for_post(conn, pid)]


def test_duplicates_page_merge_and_undo(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    a, b = ids["ABC123"], ids["GHI789"]
    for pid in (a, b):
        save_card(conn, pid, fields={"artist": "@inkby.mia"})
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'tattoo_artists')",
                     (pid,))
    conn.commit()
    assert "You saved this before" in c.get(f"/posts/{b}").text
    page = c.get("/duplicates").text
    assert "Same artist: @inkby.mia" in page and "Duplicates (1)" in c.get("/").text
    r = c.post("/duplicates/merge", data={"keep": a, "ids": [a, b]}, follow_redirects=False)
    assert r.status_code == 303 and D.inbox_count(conn) == 0
    assert "Merged into" in c.get(f"/posts/{b}").text
    c.post(f"/posts/{b}/unmerge")
    assert D.inbox_count(conn) == 1
    c.post("/duplicates/dismiss", data={"ids": [a, b]})
    assert "Nothing looks doubled" in c.get("/duplicates").text
    assert c.post("/duplicates/merge", data={"keep": a, "ids": [a]}).status_code == 400


def test_film_and_book_status(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    box = D.create_box(conn, "Watch", "films_tv")
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, box)
    assert c.post(f"/posts/{pid}/status", data={"status": "watched"}).status_code == 200
    assert get_card(conn, pid)["fields"]["status"] == "watched"
    assert c.post(f"/posts/{pid}/status", data={"status": "to read"}).status_code == 400


def test_kept_post_lists_merged_ones_with_undo(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    a, b = ids["ABC123"], ids["GHI789"]
    c.post("/duplicates/merge", data={"keep": a, "ids": [a, b]})
    page = c.get(f"/posts/{a}").text
    assert "Merged into this" in page and f'/posts/{b}/unmerge' in page


def test_suggested_user_box_offered_first_and_none_hidden(tmp_path, export_data):
    from sorter.extract import Extraction
    c, conn, ids = app(tmp_path, export_data, ex=Extraction(suggested_type="none", box="Ink"))
    ink = D.create_box(conn, "Ink", "none")
    pid = ids["GHI789"]
    c.post(f"/posts/{pid}/understand")
    page = c.get(f"/posts/{pid}").text
    assert "Claude thinks this is" not in page and "Put it in Ink" in page


def test_unexpected_stage_error_shows_on_page(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    pid = ids["GHI789"]
    c.app  # noqa
    st = stages(tmp_path, EX)
    st.ocr = lambda ims: 1 / 0
    c2 = TestClient(create_app(tmp_path / "lib.db", stages=st), base_url="http://127.0.0.1:8765")
    r = c2.post(f"/posts/{pid}/understand")
    assert r.status_code == 200 and "ZeroDivisionError" in r.text


def test_merged_posts_hidden_from_map_and_csv(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    cafes = [x["id"] for x in D.list_collections(conn) if x["name"] == "Cafés"][0]
    D.set_collection_type(conn, cafes, "places")
    a, b = ids["ABC123"], ids["DEF456"]
    save_card(conn, b, fields={"name": "Lulu", "lat": "38.7", "lon": "-9.1"})
    assert len(c.get(f"/collections/{cafes}/places.json").json()) == 1
    c.post("/duplicates/merge", data={"keep": a, "ids": [a, b]})
    assert c.get(f"/collections/{cafes}/places.json").json()[0]["id"] == a  # the kept post took the box
    assert "DEF456" not in c.get(f"/collections/{cafes}/export.csv").text


def test_palette_swatches_only_for_hex(tmp_path, export_data):
    c, conn, ids = app(tmp_path, export_data)
    box = D.create_box(conn, "Colours", "palettes")
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, box)
    save_card(conn, pid, fields={"colors": "#a1b2c3, red;background:url(x), #00ff00"})
    page = c.get(f"/posts/{pid}").text
    assert "background:#a1b2c3" in page and "background:#00ff00" in page and "background:red" not in page
