import builtins
import json

import numpy as np
import pytest

from sorter import db as D
from sorter import vision as V
from sorter.publish import snapshot as SN


class FakeImage:
    """Pretends to be CLIP: the vector comes from the file name (shortcode)."""
    def __init__(self, table):
        self.table, self.seen = table, []

    def embed(self, items):
        for it in items:
            name = getattr(it, "stem", None) or str(it)
            self.seen.append(name)
            yield np.array(self.table.get(name, [1, 0, 0]), dtype=np.float32)


class FakeText:
    def __init__(self, table):
        self.table = table

    def embed(self, texts):
        for t in texts:
            yield np.array(self.table[t.replace("a photo of ", "")], dtype=np.float32)


@pytest.fixture
def lib(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    (tmp_path / "thumbs").mkdir()
    ids = {}
    for sc in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        ids[sc] = conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES "
                               "(?, ?, 'a', 1, 1)", (sc, f"https://www.instagram.com/p/{sc}/")).lastrowid
        (tmp_path / "thumbs" / f"{sc}.webp").write_bytes(b"x")
    conn.commit()
    return conn, tmp_path, ids


VEC = {"AAA": [1, 0, 0], "BBB": [0.95, 0.31, 0], "CCC": [0.9, 0.43, 0], "DDD": [0, 1, 0], "EEE": [0.99, 0.1, 0]}


def test_embed_skips_existing_and_missing_thumbs(lib):
    conn, d, ids = lib
    (d / "thumbs" / "EEE.webp").unlink()
    m = FakeImage(VEC)
    assert V.embed_thumbs(conn, d, model=m) == 4
    assert V.embed_thumbs(conn, d, model=m) == 0  # nothing new
    assert sorted(m.seen) == ["AAA", "BBB", "CCC", "DDD"]
    dim, blob = conn.execute("SELECT dim, vec FROM vectors WHERE post_id=?", (ids["BBB"],)).fetchone()
    v = np.frombuffer(blob, dtype=np.float32)
    assert dim == 3 and abs(float(np.linalg.norm(v)) - 1) < 1e-5


def test_neighbours_excludes_self_hidden_and_merged(lib):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    published = {ids["AAA"], ids["BBB"], ids["CCC"], ids["DDD"]}  # EEE is hidden or merged: not published
    nb = V.neighbours(conn, published, k=8)
    assert nb[ids["AAA"]] == [ids["BBB"], ids["CCC"]]  # most alike first; not itself, not EEE, not DDD
    assert ids["EEE"] not in nb and all(ids["EEE"] not in v for v in nb.values())


def test_neighbours_threshold(lib):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    nb = V.neighbours(conn, set(ids.values()), k=8, min_score=0.97)
    assert nb[ids["AAA"]] == [ids["EEE"]]
    assert nb.get(ids["DDD"], []) == []
    assert V.neighbours(conn, set(ids.values()), k=1)[ids["AAA"]] == [ids["EEE"]]


def test_picture_words(lib):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    words = {"sofa": [1, 0, 0], "beach": [0, 1, 0], "dog": [0, 0, 1]}
    out = V.picture_words(conn, {ids["AAA"], ids["DDD"]}, list(words), model=FakeText(words))
    assert out[ids["AAA"]] == ["sofa"] and out[ids["DDD"]] == ["beach"]


def test_snapshot_adds_looks_like_and_picture_words(lib, monkeypatch):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    words = {"sofa": [1, 0, 0], "beach": [0, 1, 0]}
    V.cache_word_vectors(conn, list(words), model=FakeText(words))
    snap = SN.build_snapshot(conn, hidden_boxes=[], now=1)
    card = snap.cards[ids["AAA"]]
    assert [x["sc"] for x in card["looks_like"]][:2] == ["EEE", "BBB"]
    assert set(card["looks_like"][0]) == {"id", "title", "sc"}
    s = next(p["s"] for p in snap.index["posts"] if p["id"] == ids["DDD"])
    assert "beach" in s


def test_snapshot_without_vision_extra(lib, monkeypatch):
    conn, d, ids = lib
    real = builtins.__import__

    def no_numpy(name, *a, **kw):
        if name == "numpy" or name.startswith("fastembed"):
            raise ImportError("not installed")
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_numpy)
    snap = SN.build_snapshot(conn, hidden_boxes=[], now=1)
    assert all("looks_like" not in c for c in snap.cards.values()) and len(snap.cards) == 5


def test_snapshot_survives_a_vision_error(lib, monkeypatch):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    monkeypatch.setattr(V, "neighbours", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(V, "text_model", lambda: (_ for _ in ()).throw(ImportError("no fastembed")))
    snap = SN.build_snapshot(conn, hidden_boxes=[], now=1)
    assert len(snap.cards) == 5


def test_search_by_picture_returns_nearest(lib):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    hits = V.search_picture(conn, "DDD", model=FakeImage(VEC), k=2)
    assert [pid for pid, _ in hits] == [ids["DDD"], ids["CCC"]]


def test_words_file_is_reasonable():
    w = V.load_words()
    assert 150 <= len(w) <= 600 and len(set(w)) == len(w) and all(x == x.strip() and x for x in w)


def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")


def _png():
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(b, "PNG")
    return b.getvalue()


def test_picture_search_page(lib, monkeypatch):
    import sys, types
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    monkeypatch.setitem(sys.modules, "fastembed", types.ModuleType("fastembed"))
    monkeypatch.setattr(V, "image_model", lambda: FakeImage({"query": [0, 1, 0]}))
    monkeypatch.setattr(V, "refresh", lambda *a, **k: "")
    c = _client(d, monkeypatch)
    assert "Search by picture" in c.get("/search?q=x").text
    r = c.post("/search/picture", files={"picture": ("q.png", _png(), "image/png")})
    assert r.status_code == 200
    assert r.text.index("/posts/%d" % ids["DDD"]) < r.text.index("/posts/%d" % ids["AAA"])


def test_picture_search_refuses_non_pictures_and_explains_missing_extra(lib, monkeypatch):
    import sys, types
    conn, d, ids = lib
    c = _client(d, monkeypatch)
    monkeypatch.setitem(sys.modules, "fastembed", None)  # not installed
    r = c.post("/search/picture", files={"picture": ("q.png", _png(), "image/png")})
    assert r.status_code == 501 and "vision extra" in r.text
    monkeypatch.setitem(sys.modules, "fastembed", types.ModuleType("fastembed"))
    r = c.post("/search/picture", files={"picture": ("x.png", b"not a picture", "image/png")})
    assert r.status_code == 400
    assert c.post("/search/picture", files={"picture": ("q.png", _png(), "image/png")},
                  headers={"Origin": "https://evil.example"}).status_code == 403


# -- review fixes ------------------------------------------------------------------------------------------
def test_one_bad_thumbnail_does_not_block_the_rest(lib):
    conn, d, ids = lib

    class Picky(FakeImage):
        def embed(self, items):
            items = list(items)
            if any(getattr(i, "stem", "") == "CCC" for i in items):
                raise ValueError("cannot identify image file")
            yield from super().embed(items)
    m = Picky(VEC)
    assert V.embed_thumbs(conn, d, model=m) == 4
    assert V.embed_thumbs(conn, d, model=m) == 0  # the bad one is not retried every publish
    assert ids["CCC"] not in V.neighbours(conn, set(ids.values()))


def test_snapshot_never_loads_a_model_and_uses_cached_word_vectors(lib, monkeypatch):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    words = {"sofa": [1, 0, 0], "beach": [0, 1, 0]}
    monkeypatch.setattr(V, "load_words", lambda: list(words))
    monkeypatch.setattr(V, "text_model", lambda: (_ for _ in ()).throw(AssertionError("loaded a model")))
    snap = SN.build_snapshot(conn, hidden_boxes=[], now=1)  # no cached word vectors yet: no words, no model
    assert "beach" not in next(p["s"] for p in snap.index["posts"] if p["id"] == ids["DDD"])
    V.cache_word_vectors(conn, list(words), model=FakeText(words))
    snap = SN.build_snapshot(conn, hidden_boxes=[], now=1)
    assert "beach" in next(p["s"] for p in snap.index["posts"] if p["id"] == ids["DDD"])


def test_snapshot_hidden_and_merged_never_in_looks_like(lib):
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    hidden = D.create_box(conn, "Private", "none")
    D.add_to_box(conn, ids["EEE"], hidden)
    conn.execute("INSERT INTO merges (post_id, into_id) VALUES (?, ?)", (ids["BBB"], ids["AAA"]))
    conn.commit()
    snap = SN.build_snapshot(conn, hidden_boxes=[hidden], now=1)
    sc = [x["sc"] for c in snap.cards.values() for x in c.get("looks_like", [])]
    assert "EEE" not in sc and "BBB" not in sc and "CCC" in sc


def test_picture_search_takes_the_lock_for_the_library(lib):
    import threading
    conn, d, ids = lib
    V.embed_thumbs(conn, d, model=FakeImage(VEC))
    held = []

    class Spy:
        def __enter__(self):
            held.append(True)
        def __exit__(self, *a):
            held.append(False)
    V.search_picture(conn, "DDD", model=FakeImage(VEC), lock=Spy())
    assert held and held[0] is True


def test_publish_note_mentions_a_vision_problem(tmp_path, monkeypatch):
    from sorter.publish import deploy as DP
    conn = D.connect(tmp_path / "library.db")
    monkeypatch.setattr(V, "refresh", lambda *a, **k: "Look-alikes skipped this time (boom).")
    res = DP.publish(conn, tmp_path, tmp_path / "site", build_only=True)
    assert "boom" in res.note
