"""Shopping posts with several products: one entry per product, each with a picture cut out of its slide."""
import json

from fastapi.testclient import TestClient
from PIL import Image

from sorter import checks as CK, db as D, detect, extract as X, pipeline as P, products as PR
from sorter.cards import save_card
from sorter.detect import Hit
from sorter.extract import Extraction
from sorter.fetch import Fetched
from sorter.importer import import_export
from sorter.publish.snapshot import build_snapshot
from sorter.web import create_app

GUIDE = [{"name": "Kaweco Sport", "brand": "Kaweco", "price": "€25", "looks_like": "fountain pen", "slide": "1"},
         {"name": "Wool scarf", "brand": "", "price": "€60", "looks_like": "scarf", "slide": "2"},
         {"name": "Tea mug", "brand": "Iittala", "price": "", "looks_like": "ceramic mug", "slide": "3"}]
EX = Extraction(suggested_type="shopping", summary="A Christmas gift guide.", tags="gift guide",
                fields={"shop": "brutto.studio"}, products=GUIDE)
COLOURS = ("red", "green", "blue")


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    shop = D.create_box(conn, "Shopping", "shopping")
    D.add_to_box(conn, ids["GHI789"], shop)
    return conn, ids, shop


def stages(tmp_path, ex, find=None, seen=None):
    seen = seen if seen is not None else {}

    def fetch(shortcode, url, dest):
        dest.mkdir(parents=True, exist_ok=True)
        imgs = []
        for i, colour in enumerate(COLOURS):
            p = dest / f"{i}.jpg"
            Image.new("RGB", (400, 400), colour).save(p)
            imgs.append(p)
        return Fetched(caption="Gift guide under 130 euros", comments=[], video=None, images=imgs, thumb_src=imgs[0])

    def extract_fn(request):
        seen["request"] = request
        return ex

    return P.Stages(fetch=fetch, transcribe=lambda v: "", keyframes=lambda v: [], ocr=lambda ims: "GIFT GUIDE",
                    extract=extract_fn, find_products=find, media_dir=tmp_path / "media",
                    thumbs_dir=tmp_path / "thumbs")


def finder(calls):
    """Finds the pen and the mug on their own slides, a tiny box each; never the scarf."""
    def find(images, words):
        calls.append((len(images), list(words)))
        return {"fountain pen": [Hit(0, (100, 100, 200, 300), 0.4)],
                "ceramic mug": [Hit(1, (0, 0, 50, 50), 0.6), Hit(2, (10, 10, 110, 60), 0.3)]}
    return find


def test_claude_lists_products_only_for_shopping():
    class Resp:
        stop_reason = "end_turn"

        def __init__(self, d):
            self.content = [type("B", (), {"type": "text", "text": json.dumps(d)})()]
            self.usage = None

    class Client:
        def __init__(self, d):
            self.d = d
            self.messages = self

        def create(self, **kw):
            return Resp(self.d)

    things = [dict(g, kind="shopping", city="") for g in GUIDE] + [{"kind": "places", "name": "Brutto shop",
                                                                     "city": "Milan", "slide": "0"}]
    shop = X.extract({"model": "m"}, client=Client({"suggested_type": "shopping", "things": things}))
    assert [p["name"] for p in shop.products] == ["Kaweco Sport", "Wool scarf", "Tea mug"]  # not the shop itself
    old_form = X.extract({"model": "m"}, client=Client({"suggested_type": "shopping", "products": GUIDE}))
    assert [p["name"] for p in old_form.products] == ["Kaweco Sport", "Wool scarf", "Tea mug"]
    film = X.extract({"model": "m"}, client=Client({"suggested_type": "films_tv", "things": things}))
    assert film.products == [] and len(film.things) == 4
    assert "things" in X.SCHEMA["properties"] and "things" not in X.SCHEMA_CAPTION["properties"]
    assert "looks_like" in X.SYSTEM and "several products" in X.CAPTION_ONLY


def test_each_product_gets_an_entry_and_its_own_picture(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    pid, calls = ids["GHI789"], []
    out = P.understand_post(conn, pid, stages(tmp_path, EX, find=finder(calls)))
    assert out == {"ok": True, "error": ""}
    rows = PR.for_post(conn, pid)
    assert [(r["idx"], r["name"], r["price"]) for r in rows] == [(1, "Kaweco Sport", "€25"), (2, "Wool scarf", "€60"),
                                                                 (3, "Tea mug", "")]
    # the detector gets every slide and the short descriptions, not the product names
    assert calls == [(3, ["fountain pen", "scarf", "ceramic mug"])]
    pen, scarf, mug = rows
    assert pen["found_by"] == "detector" and pen["image"] == "GHI789-p1.webp"
    with Image.open(tmp_path / "thumbs" / pen["image"]) as im:  # cut out, with a little room around it
        assert im.size[0] < 200 and im.size[1] < 260
    assert scarf["found_by"] == "slide"  # not found: its whole slide
    with Image.open(tmp_path / "thumbs" / scarf["image"]) as im:
        assert im.getpixel((5, 5))[1] > 100  # slide 2 is the green one
    assert mug["found_by"] == "detector"  # on its own slide 3, though slide 2 scored higher
    with Image.open(tmp_path / "thumbs" / mug["image"]) as im:
        assert im.size[0] > im.size[1] and im.getpixel((5, 5))[2] > 100
    assert not (tmp_path / "media" / "GHI789").exists()  # downloads still cleaned up


def test_no_detector_means_whole_slides_and_unknown_slides_get_no_picture(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    items = [dict(GUIDE[0], slide="2"), dict(GUIDE[1], slide="0")]
    P.understand_post(conn, pid, stages(tmp_path, Extraction(suggested_type="shopping", products=items),
                                        find=lambda ims, words: {}))
    a, b = PR.for_post(conn, pid)
    assert a["found_by"] == "slide" and b["image"] == ""  # never another product's slide


def test_detector_errors_never_fail_the_post(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)

    def broken(images, words):
        raise RuntimeError("torch went away")
    out = P.understand_post(conn, ids["GHI789"], stages(tmp_path, EX, find=broken))
    assert out["ok"] and [r["found_by"] for r in PR.for_post(conn, ids["GHI789"])] == ["slide"] * 3


def test_a_new_read_keeps_your_edits_and_statuses(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    PR.save(conn, pid, GUIDE)
    PR.set_status(conn, pid, 2, "bought")
    PR.save(conn, pid, list(reversed(GUIDE)))
    assert {r["name"]: r["status"] for r in PR.for_post(conn, pid)}["Wool scarf"] == "bought"
    PR.edit(conn, pid, 1, name="Tea mug, blue")
    assert PR.save(conn, pid, GUIDE[:1]) is None  # yours now: not replaced
    assert len(PR.for_post(conn, pid)) == 3 and PR.for_post(conn, pid)[0]["name"] == "Tea mug, blue"
    PR.remove(conn, pid, 3)
    assert len(PR.for_post(conn, pid)) == 2


def test_no_nothing_to_call_it_doubt_when_products_are_listed(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    with conn:
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'shopping')", (pid,))
    save_card(conn, pid, fields={"shop": "brutto.studio"}, sources={"shop": "ai"})
    CK.run_checks(conn, pid)
    flags = lambda: {r[0] for r in conn.execute("SELECT \"check\" FROM flags WHERE post_id = ? AND status = 'open'", (pid,))}
    assert flags() == {"no_name"}  # the brutto.studio / posterstudio case before this change
    PR.save(conn, pid, GUIDE)
    CK.run_checks(conn, pid)
    assert flags() == set()


def test_left_alone_and_hidden_posts_never_get_products(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    alone = D.create_box(conn, "Poster inspo", "shopping")
    D.set_leave_alone(conn, alone, True)
    pid = ids["ABC123"]  # only in Workouts in the fixture: move it to the left-alone box only
    with conn:
        conn.execute("DELETE FROM post_collections WHERE post_id = ?", (pid,))
    D.add_to_box(conn, pid, alone)
    assert PR.save(conn, pid, GUIDE) is None and PR.for_post(conn, pid) == []
    calls = []
    P._product_pictures(conn, pid, "ABC123", [Image.new("RGB", (10, 10))], stages(tmp_path, EX, find=finder(calls)),
                        lock=__import__("contextlib").nullcontext())
    assert calls == []  # nothing to look for: the detector is never run on it
    # hidden: products of a post only in a hidden box never go up to the phone
    vis = ids["GHI789"]
    PR.save(conn, vis, GUIDE)
    s = build_snapshot(conn, hidden_boxes=[shop], now=1)
    assert vis not in s.cards and not any(t.startswith("GHI789-p") for t in s.thumbs)


def test_phone_gets_one_row_per_product(tmp_path, export_data):
    conn, ids, shop = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    PR.save(conn, pid, GUIDE)
    with conn:
        conn.execute("UPDATE post_products SET image = 'GHI789-p1.webp' WHERE post_id = ? AND idx = 1", (pid,))
    s = build_snapshot(conn, hidden_boxes=[], now=1)
    entry = next(p for p in s.index["posts"] if p["id"] == pid)
    assert [x["n"] for x in entry["pr"]] == ["Kaweco Sport", "Wool scarf", "Tea mug"]
    assert entry["title"].startswith("3 products") and "kaweco" in entry["s"]
    assert "GHI789-p1" in s.thumbs and "GHI789-p2" not in s.thumbs


def test_box_and_post_pages_show_products(tmp_path, export_data):
    db = tmp_path / "lib.db"
    conn, ids, shop = lib(tmp_path, export_data)
    pid = ids["GHI789"]
    PR.save(conn, pid, GUIDE)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8765")
    r = c.get(f"/collections/{shop}")
    assert r.status_code == 200 and "Kaweco Sport" in r.text and "Wool scarf" in r.text and "1 of 3" in r.text
    r = c.post(f"/posts/{pid}/products/2/status", data={"status": "bought"}, headers={"origin": "http://127.0.0.1:8765"},
               follow_redirects=False)
    assert r.status_code == 303 and PR.for_post(conn, pid)[1]["status"] == "bought"
    assert c.post(f"/posts/{pid}/products/2/status", data={"status": "nope"},
                  headers={"origin": "http://127.0.0.1:8765"}).status_code == 400
    c.post(f"/posts/{pid}/products/3", data={"name": "Tea mug", "brand": "Iittala", "price": "€19", "shop": ""},
           headers={"origin": "http://127.0.0.1:8765"}, follow_redirects=False)
    row = PR.for_post(conn, pid)[2]
    assert row["price"] == "€19" and row["edited"] == 1
    r = c.get(f"/posts/{pid}")
    assert "Products (3)" in r.text and "€19" in r.text


def test_detect_finds_the_best_box_per_word_and_picture(monkeypatch, tmp_path):
    class Boxes:
        def __init__(self, rows):
            self.xyxy = type("T", (), {"tolist": lambda s: [r[0] for r in rows]})()
            self.conf = type("T", (), {"tolist": lambda s: [r[1] for r in rows]})()
            self.cls = type("T", (), {"tolist": lambda s: [r[2] for r in rows]})()

    class Model:
        def __init__(self):
            self.classes, self.n = None, 0

        def set_classes(self, words):
            self.classes = words

        def predict(self, im, conf, verbose):
            self.n += 1
            rows = [[(0, 0, 10, 10), 0.2, 0], [(5, 5, 20, 20), 0.5, 0]] if self.n == 1 else [[(1, 1, 2, 2), 0.3, 1]]
            return [type("R", (), {"boxes": Boxes(rows)})()]

    m = Model()
    monkeypatch.setattr(detect, "_model", {"m": m, "classes": None})
    got = detect.find([Image.new("RGB", (30, 30))] * 2, ["pen", "mug", "pen", " "], tmp_path)
    assert m.classes == ["pen", "mug"]
    assert got["pen"] == [Hit(0, (5.0, 5.0, 20.0, 20.0), 0.5)] and got["mug"] == [Hit(1, (1.0, 1.0, 2.0, 2.0), 0.3)]
    assert detect.find([], ["pen"], tmp_path) == {}
