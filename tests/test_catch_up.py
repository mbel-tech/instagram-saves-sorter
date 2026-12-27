"""Catch up old posts: food and shopping posts read before recipes and product lists existed are read again
from the saved text only. Never Instagram, never Leave alone or hidden boxes, never twice, never over typed fields."""
import json

import pytest

from sorter import box_setup as BS, catch_up as CU, db as D, extract as X, pipeline as P, products as PR
from sorter.cards import get_card, save_card
from sorter.extract import Extraction
from sorter.importer import import_export

RECIPE = Extraction(suggested_type="recipes", summary="Pasta.", tags="pasta",
                    fields={"title": "Pasta al limone", "ingredients": "200 g spaghetti\n1 lemon",
                            "steps": "Boil the pasta\nAdd the lemon"})
SHOP = Extraction(suggested_type="shopping", summary="Gift guide.", tags="gifts",
                  fields={"product": "Gift guide"},
                  products=[{"name": "Mug", "brand": "Acme", "price": "20", "looks_like": "", "slide": "1"},
                            {"name": "Lamp", "brand": "Lux", "price": "90", "looks_like": "", "slide": "2"}])
PRICES = {"price_input": 0.10, "price_output": 0.50, "price_search": 0.01}


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def _read(conn, pid, stype, *, transcript="", caption="", fields=None):
    with conn:
        conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                     "VALUES (?, 'done', ?, '')", (pid, stype))
    save_card(conn, pid, transcript=transcript, fields=fields or {}, sources={k: "ai" for k in (fields or {})})
    if caption:
        P.save_raw(conn, pid, caption, Extraction())


def _stages(tmp_path, answer, seen):
    def extract_fn(req):
        seen.append(req)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def no_instagram(*a, **k):
        raise AssertionError("catch-up must never ask Instagram")

    return P.Stages(fetch=no_instagram, fetch_comments=no_instagram, transcribe=lambda v: "",
                    keyframes=lambda v: [], ocr=lambda ims: "", extract=extract_fn,
                    media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t")


def test_candidates_are_recipe_talk_and_shopping_without_products(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], "none", transcript="Ecco la ricetta: 200 g di spaghetti, un limone")
    _read(conn, ids["DEF456"], "shopping", caption="Five gifts under 50")
    _read(conn, ids["GHI789"], "places", caption="Best pizza place in Bergen")  # food, not a recipe
    assert CU.candidates(conn) == sorted([ids["ABC123"], ids["DEF456"]])
    PR.save(conn, ids["DEF456"], SHOP.products)  # already has its list: nothing to gain
    assert CU.candidates(conn) == [ids["ABC123"]]


def test_posts_read_as_recipes_already_are_not_candidates(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], "recipes", transcript="recipe: ingredients ...")
    assert CU.candidates(conn) == []


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_posts_are_never_caught_up(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["ABC123"]  # in Workouts
    _read(conn, pid, "shopping", transcript="recipe with ingredients")
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    assert pid not in CU.candidates(conn)
    seen = []
    assert CU.read_one(conn, pid, _stages(tmp_path, RECIPE, seen))["error"] == "skipped"
    assert seen == []  # no Claude request either


def test_a_post_also_in_a_leave_alone_box_is_skipped(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, "none", caption="ricetta veloce")
    other = D.create_box(conn, "Inspo")
    D.add_to_box(conn, pid, other, how="user")
    D.set_leave_alone(conn, other, True)
    assert pid not in CU.candidates(conn)


def test_catch_up_reads_from_saved_text_and_files_the_recipe(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["ABC123"]
    _read(conn, pid, "none", transcript="Ecco la ricetta: 200 g di spaghetti", caption="Pasta al limone #ricetta")
    seen = []
    out = CU.run(conn, _stages(tmp_path, RECIPE, seen), workers=1)
    assert out["read"] == 1 and out["recipes"] == 1 and out["failed"] == 0
    req = seen[0]
    text = req["messages"][0]["content"][-1]["text"]
    assert "Ecco la ricetta" in text and "Pasta al limone" in text
    assert all(c["type"] == "text" for c in req["messages"][0]["content"])  # no pictures sent
    card = get_card(conn, pid)
    assert card["fields"]["ingredients"].startswith("200 g spaghetti")
    assert card["transcript"] == "Ecco la ricetta: 200 g di spaghetti"  # kept, not blanked
    assert conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ?", (pid,)).fetchone()[0] == "recipes"
    assert CU.candidates(conn) == []  # once only
    assert CU.run(conn, _stages(tmp_path, RECIPE, seen), workers=1)["read"] == 0
    assert len(seen) == 1


def test_catch_up_gives_shopping_posts_their_product_list(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["DEF456"]
    _read(conn, pid, "shopping", caption="Five gifts")
    out = CU.run(conn, _stages(tmp_path, SHOP, []), workers=1)
    assert out["shopping"] == 1
    assert [p["name"] for p in PR.for_post(conn, pid)] == ["Mug", "Lamp"]


def test_fields_you_typed_are_never_overwritten(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["ABC123"]
    _read(conn, pid, "none", transcript="ricetta")
    save_card(conn, pid, fields={"title": "Nonna's pasta"}, sources={"title": "user"})
    CU.run(conn, _stages(tmp_path, RECIPE, []), workers=1)
    assert get_card(conn, pid)["fields"]["title"] == "Nonna's pasta"


def test_claude_problem_stops_and_leaves_posts_for_later(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], "none", transcript="ricetta")
    out = CU.run(conn, _stages(tmp_path, X.ClaudeUnavailable("spend limit"), []), workers=1)
    assert out["stopped"] == "fatal" and "spend limit" in out["error"]
    assert CU.candidates(conn) == [ids["ABC123"]]  # not marked: tried again next time


def test_estimate_uses_the_librarys_own_average(tmp_path, export_data, monkeypatch):
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], "none", transcript="ricetta")
    _read(conn, ids["DEF456"], "shopping")
    e = CU.estimate(conn, PRICES)
    assert e["count"] == 2 and e["each"] == CU.FALLBACK_COST
    with conn:
        conn.execute("INSERT INTO claude_usage (day, model, input_tokens, output_tokens, searches, requests) "
                     "VALUES ('2026-12-20', 'm', 4000000, 1000000, 0, 1000)")
    e = CU.estimate(conn, PRICES)
    assert e["each"] == pytest.approx((0.4 + 0.5) / 1000)
    assert e["cost"] == pytest.approx(2 * 0.0009)


def test_settings_page_shows_count_and_cost_before_starting(tmp_path, export_data, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    conn, ids, _ = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["ABC123"], "none", transcript="ricetta")
    conn.close()
    seen = []
    client = TestClient(create_app(tmp_path / "lib.db", stages=_stages(tmp_path, RECIPE, seen),
                                   auto_understand=False), base_url="http://127.0.0.1:8765")
    page = client.get("/settings").text
    assert "Catch up old posts" in page and "Catch up 1 post (about $0.00)" in page
    assert seen == []  # showing the cost spends nothing
    client.post("/catch-up/start")
    import time
    for _ in range(100):
        if "Last catch-up" in client.get("/settings").text:
            break
        time.sleep(0.05)
    page = client.get("/settings").text
    assert "Last catch-up: 1 read again (1 recipes, 0 shopping)" in page and len(seen) == 1


def test_covers_and_posters_are_looked_up_at_app_start(tmp_path, monkeypatch):
    import threading
    from sorter import pictures as PX
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    called = threading.Event()
    monkeypatch.setattr(PX, "fetch_all", lambda conn, **kw: called.set() or {"saved": 0, "tried": 0, "error": ""})
    create_app(tmp_path / "lib.db", auto_understand=True)
    assert called.wait(5)


def test_no_picture_look_ups_at_start_when_auto_reading_is_off(tmp_path, monkeypatch):
    from sorter import pictures as PX
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(PX, "fetch_all", lambda conn, **kw: (_ for _ in ()).throw(AssertionError("network")))
    create_app(tmp_path / "lib.db", auto_understand=False)
