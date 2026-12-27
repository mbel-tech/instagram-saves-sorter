"""Real pictures for the phone: covers, posters, landmark photos, and the meal crop from recipe reels. No network."""
from dataclasses import replace

from PIL import Image, ImageDraw

from sorter import db as D
from sorter import pictures as PX
from sorter.cards import save_card
from sorter.extract import Extraction
from sorter.importer import import_export


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def test_book_cover_url_from_openlibrary_work():
    calls = []

    def get(url, params):
        calls.append(url)
        return {"covers": [8231856, 1]}
    assert PX.book_cover("/works/OL45883W", get) == "https://covers.openlibrary.org/b/id/8231856-M.jpg"
    assert calls == ["https://openlibrary.org/works/OL45883W.json"]
    assert PX.book_cover("/works/OL1W", lambda u, p: {"title": "x"}) is None
    assert PX.book_cover("not a ref", get) is None


def test_film_poster_uses_tmdb_with_key_and_wikidata_without():
    def tmdb(url, params):
        assert "api.themoviedb.org" in url and params["api_key"] == "K"
        return {"results": [{"title": "Alien", "poster_path": "/abc.jpg"}]}
    assert PX.film_poster("Alien", "1979", "film", "K", "Q103569", tmdb) == "https://image.tmdb.org/t/p/w342/abc.jpg"

    def wd(url, params):
        assert "wikidata.org" in url and params["ids"] == "Q103569"
        return {"entities": {"Q103569": {"claims": {"P18": [{"mainsnak": {"datavalue": {"value": "Alien poster.jpg"}}}]}}}}
    assert PX.film_poster("Alien", "1979", "film", "", "Q103569", wd) == \
        "https://commons.wikimedia.org/wiki/Special:FilePath/Alien%20poster.jpg?width=640"
    assert PX.film_poster("Alien", "1979", "film", "", "", wd) is None


def _wd_places(lat, lon, image="Tower.jpg"):
    def get(url, params):
        if params.get("action") == "wbsearchentities":
            return {"search": [{"id": "Q1"}]}
        claims = {"P625": [{"mainsnak": {"datavalue": {"value": {"latitude": lat, "longitude": lon}}}}]}
        if image:
            claims["P18"] = [{"mainsnak": {"datavalue": {"value": image}}}]
        return {"entities": {"Q1": {"claims": claims}}}
    return get


def test_landmark_only_within_2km():
    near = _wd_places(59.9139 + 0.009, 10.7522)  # about 1 km north
    assert PX.landmark_photo("Tower", "Oslo", 59.9139, 10.7522, near).endswith("Tower.jpg?width=640")
    far = _wd_places(59.9139 + 0.045, 10.7522)  # about 5 km
    assert PX.landmark_photo("Tower", "Oslo", 59.9139, 10.7522, far) is None
    assert PX.landmark_photo("Tower", "Oslo", None, None, near) is None
    assert PX.landmark_photo("Tower", "Oslo", 59.9139, 10.7522, _wd_places(59.9139, 10.7522, image=None)) is None


def _frame():
    im = Image.new("RGB", (400, 400), (90, 90, 90))
    d = ImageDraw.Draw(im)
    for i in range(0, 160, 10):  # a busy, colourful "plate" in the lower right
        d.rectangle([220 + i // 2, 220, 230 + i // 2, 380], fill=(255, 40 + i, 30))
        d.rectangle([220, 220 + i // 2, 380, 225 + i // 2], fill=(30, 200, 255 - i))
    return im


def colour_score(crop):
    b = crop.convert("RGB").resize((20, 20)).tobytes()
    return sum(max(b[i:i + 3]) - min(b[i:i + 3]) for i in range(0, len(b), 3))


def test_meal_crop_picks_food_region_and_avoids_text():
    frame = _frame()
    text = [(10, 10, 390, 60)]  # a caption bar across the top
    crop, box = PX.meal_crop([frame], [text], scorer=colour_score, with_box=True)
    x0, y0, x1, y1 = box
    assert x1 - x0 == y1 - y0  # square
    assert y0 >= 60  # stays clear of the caption bar
    assert x0 >= 120 and y0 >= 120  # sits over the plate, not the empty corner
    assert crop.size[0] == crop.size[1]


def test_meal_crop_skips_dark_frames_and_returns_none_when_nothing_fits():
    dark = Image.new("RGB", (300, 300), (5, 5, 5))
    assert PX.meal_crop([dark], [[]], scorer=colour_score) is None
    covered = _frame()
    assert PX.meal_crop([covered], [[(0, 0, 400, 400)]], scorer=colour_score) is None


def test_edge_frames_takes_start_and_end():
    from sorter import media_text as M
    assert M.edge_times(30.0) == [0.5, 1.5, 2.5, 27.5, 28.5, 29.5]
    assert M.edge_times(4.0) == [0.5, 1.5, 2.5, 3.5]  # short reel: no frame twice
    assert M.edge_times(0) == []


def test_fetch_all_skips_leave_alone_and_tries_once(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    books = D.create_box(conn, "Books", "books")
    alone = D.create_box(conn, "Inspo", "books")
    hidden = D.create_box(conn, "Private", "books")
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    D.add_to_box(conn, ids["ABC123"], books)
    D.add_to_box(conn, ids["DEF456"], alone)
    D.add_to_box(conn, ids["GHI789"], hidden)
    for sc in ("ABC123", "DEF456", "GHI789"):
        save_card(conn, ids[sc], fields={"title": "Dune"})
        with conn:
            conn.execute("INSERT OR REPLACE INTO identities (post_id, source, ref) VALUES (?, 'openlibrary', ?)",
                         (ids[sc], f"/works/OL{ids[sc]}W"))
    asked, saved = [], []

    def get(url, params):
        asked.append(url)
        return {"covers": [5]}

    def download(url, out):
        saved.append((url, out.name))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return True
    r = PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download)
    assert r["saved"] == 1 and saved == [("https://covers.openlibrary.org/b/id/5-M.jpg", "ABC123.webp")]
    assert all(f"OL{ids['DEF456']}W" not in u and f"OL{ids['GHI789']}W" not in u for u in asked)
    asked.clear()
    PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download)
    assert asked == []


def test_recipe_reel_keeps_meal_crop(tmp_path, export_data):
    from tests.test_pipeline import EX, stages
    from sorter import pipeline as P
    conn, ids = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    recipe = replace(EX, suggested_type="recipes", fields={"title": "Pasta"}, events=[], comment_answers=[],
                     new_box_name="", named_in_post=True)
    st = stages(tmp_path, recipe)
    st.edge_frames = lambda v: [_frame()]
    st.text_boxes = lambda im: []
    assert P.understand_post(conn, pid, st)["ok"]
    assert (tmp_path / "pics" / "GHI789.webp").is_file()

    workout = replace(recipe, suggested_type="workouts", fields={"exercise": "Squat"})
    pid2 = ids["ABC123"]
    st2 = stages(tmp_path, workout)
    st2.edge_frames = lambda v: [_frame()]
    st2.text_boxes = lambda im: []
    assert P.understand_post(conn, pid2, st2)["ok"]
    assert not (tmp_path / "pics" / "ABC123.webp").exists()


def test_a_bad_picture_is_remembered_and_the_run_carries_on(tmp_path, export_data):
    import urllib.error
    conn, ids = lib(tmp_path, export_data)
    books = D.create_box(conn, "Books", "books")
    for sc in ("ABC123", "DEF456"):
        D.add_to_box(conn, ids[sc], books)
        save_card(conn, ids[sc], fields={"title": sc})
        with conn:
            conn.execute("INSERT OR REPLACE INTO identities (post_id, source, ref) VALUES (?, 'openlibrary', ?)",
                         (ids[sc], f"/works/OL{ids[sc]}W"))
    got = []

    def download(url, out):
        got.append(out.name)
        if out.name == "DEF456.webp" and len(got) == 1 or out.name == "ABC123.webp" and len(got) == 1:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return True
    r = PX.fetch_all(conn, data_dir=tmp_path, get=lambda u, p: {"covers": [5]}, download=download)
    assert len(got) == 2 and r["saved"] == 1 and r["error"] == ""
    got.clear()
    PX.fetch_all(conn, data_dir=tmp_path, get=lambda u, p: {"covers": [5]}, download=download)
    assert got == []  # the 404 one was remembered, not retried every run


def test_clip_scorer_stays_off_in_tests(monkeypatch):
    from sorter import vision as V
    called = []
    monkeypatch.setattr(V, "text_model", lambda: called.append(1) or (_ for _ in ()).throw(AssertionError("online")))
    assert PX.clip_scorer() is None and called == []


def test_meal_crop_ignores_recipe_boxes_that_are_left_alone(tmp_path, export_data):
    from sorter import pipeline as P
    conn, ids = lib(tmp_path, export_data)
    box = D.create_box(conn, "Cookbook inspo", "recipes")
    D.set_leave_alone(conn, box, True)
    D.add_to_box(conn, ids["ABC123"], box)
    import contextlib
    assert P._in_recipes(conn, ids["ABC123"], contextlib.nullcontext()) is False


def _films_and_places(conn, ids):
    films, places = D.create_box(conn, "Films", "films_tv"), D.create_box(conn, "Trips", "places")
    D.add_to_box(conn, ids["ABC123"], places)
    save_card(conn, ids["ABC123"], fields={"name": "Tower", "city": "Oslo", "lat": 59.9, "lon": 10.7})
    for sc in ("DEF456", "GHI789"):
        D.add_to_box(conn, ids[sc], films)
        save_card(conn, ids[sc], fields={"title": sc})
        with conn:
            conn.execute("INSERT INTO identities (post_id, source, ref) VALUES (?, 'wikidata', 'Q1')", (ids[sc],))


def _save(url, out):
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"RIFF")
    return True


def test_a_busy_service_rests_only_its_own_kind_of_post(tmp_path, export_data):
    import urllib.error
    conn, ids = lib(tmp_path, export_data)
    _films_and_places(conn, ids)
    with conn:  # the place comes first
        conn.execute("UPDATE posts SET saved_at = 9999999999 WHERE id = ?", (ids["ABC123"],))
    busy = [True]

    def get(url, params):
        if params.get("action") == "wbsearchentities":
            if busy[0]:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            return {"search": []}
        return {"entities": {"Q1": {"claims": {"P18": [{"mainsnak": {"datavalue": {"value": "a.jpg"}}}]}}}}
    r = PX.fetch_all(conn, data_dir=tmp_path, get=get, download=_save)
    assert r["saved"] == 2 and "places" in r["error"] and "429" in r["error"]
    busy[0] = False
    r = PX.fetch_all(conn, data_dir=tmp_path, get=get, download=_save)
    assert r["tried"] == 1 and r["error"] == ""  # the place was not marked as tried while the service was busy


def test_a_post_that_always_fails_does_not_block_the_ones_behind_it(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    _films_and_places(conn, ids)
    first = max(("DEF456", "GHI789"), key=lambda sc: conn.execute(
        "SELECT saved_at FROM posts WHERE id = ?", (ids[sc],)).fetchone()[0])
    good = {"entities": {"Q1": {"claims": {"P18": [{"mainsnak": {"datavalue": {"value": "a.jpg"}}}]}}}}

    def download(url, out):
        if out.stem == first:
            raise TimeoutError("timed out")
        return _save(url, out)
    failed = set()

    def get(url, params):
        return {"search": []} if params.get("action") == "wbsearchentities" else good
    assert PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download, failed=failed)["saved"] == 0
    assert failed == {ids[first]}
    r = PX.fetch_all(conn, data_dir=tmp_path, get=get, download=download, failed=failed)
    assert r["saved"] == 1 and "timed out" in r["error"]


def test_covers_keep_coming_while_the_app_is_open(tmp_path):
    results = [{"saved": 1, "tried": 5, "error": "places: 429"}, {"saved": 0, "tried": 0, "error": "places: 429"},
               {"saved": 0, "tried": 0, "error": "places: 429"}, {"saved": 3, "tried": 3, "error": ""},
               RuntimeError("database is locked"), {"saved": 0, "tried": 0, "error": ""}]
    waits, seen = [], []

    def fetch(conn, **kw):
        seen.append(id(kw["failed"]))
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    PX.keep_fetching(None, data_dir=tmp_path, fetch=fetch, sleep=waits.append, should_stop=lambda: not results)
    m = 60
    assert waits == [2 * m, 4 * m, 8 * m, 30 * m, 16 * m, 30 * m]
    assert len(set(seen)) == 1  # the same memory of failed posts every pass


def test_book_cover_by_title_when_the_catalogue_never_matched_it(tmp_path, export_data):
    docs = [{"title": "The Hobbit", "author_name": ["J.R.R. Tolkien"], "cover_i": 77},
            {"title": "Hobbit: a guide", "author_name": ["X"], "cover_i": 5}]
    assert PX.book_cover_by_title("Hobbit", "", lambda u, p: {"docs": docs}).endswith("/77-M.jpg")
    two = docs + [{"title": "The Hobbit", "author_name": ["Someone Else"], "cover_i": 9}]
    assert PX.book_cover_by_title("The Hobbit", "", lambda u, p: {"docs": two}) is None
    assert PX.book_cover_by_title("Dune", "", lambda u, p: {"docs": docs}) is None

    conn, ids = lib(tmp_path, export_data)
    books, alone, hidden = (D.create_box(conn, n, "books") for n in ("Books", "Inspo", "Private"))
    D.set_leave_alone(conn, alone, True)
    D.set_hidden(conn, hidden, True)
    for sc, b in (("ABC123", books), ("DEF456", alone), ("GHI789", hidden)):
        D.add_to_box(conn, ids[sc], b)
        save_card(conn, ids[sc], fields={"title": "The Hobbit", "writer": "Tolkien"})
    asked = []

    def get(url, params):
        asked.append(params)
        return {"docs": docs}
    assert PX.fetch_all(conn, data_dir=tmp_path, get=get, download=_save)["saved"] == 1
    assert len(asked) == 1 and asked[0]["author"] == "Tolkien"  # Leave alone and hidden boxes were never looked up
    assert (tmp_path / "pics" / "ABC123.webp").is_file()
