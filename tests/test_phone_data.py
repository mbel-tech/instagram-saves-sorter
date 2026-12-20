"""data/phone/*: one file per box group for the Scriptable box views. Hidden and Leave alone boxes never leak."""
import json

from sorter import db as D
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.phone import DONE, GROUPS, phone_data
from sorter.publish.snapshot import build_snapshot
from sorter.types import STATUSES


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def add_post(conn, sc, saved_at=100):
    with conn:
        cur = conn.execute("INSERT INTO posts (shortcode, url, author, saved_at, imported_at) VALUES (?, ?, 'a', ?, 1)",
                           (sc, f"https://www.instagram.com/p/{sc}/", saved_at))
    return cur.lastrowid


def build(conn, tmp_path, widget=("media", "places", "food")):
    snap = build_snapshot(conn, hidden_boxes=[], now=5)
    return phone_data(conn, snap, tmp_path / "thumbs", list(widget))


def test_groups_by_type_and_media_merges_films_and_books(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    films, books = D.create_box(conn, "Films", "films_tv"), D.create_box(conn, "Books", "books")
    D.add_to_box(conn, ids["ABC123"], films)
    save_card(conn, ids["ABC123"], fields={"title": "Alien", "kind": "film", "status": "to watch"})
    D.add_to_box(conn, ids["DEF456"], books)
    save_card(conn, ids["DEF456"], fields={"title": "Dune", "status": "to read"})
    index, groups = build(conn, tmp_path)
    media = {p["title"]: p for p in groups["media"]["posts"]}
    assert media["Alien"]["type"] == "films_tv" and media["Dune"]["type"] == "books"
    assert groups["media"]["view"] == "list" and media["Alien"]["done"] == "watched"
    assert media["Alien"]["url"].startswith("https://www.instagram.com/")
    assert index["v"] == 2 and index["updated_at"] == 5


def test_hidden_and_leave_alone_never_leak(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    a = D.create_box(conn, "SecretHiddenBox", "places")
    b = D.create_box(conn, "SecretAloneBox", "places")
    visible = D.create_box(conn, "Trips", "places")
    D.set_hidden(conn, a, True)
    D.set_leave_alone(conn, b, True)
    D.add_to_box(conn, ids["ABC123"], a)
    D.add_to_box(conn, ids["DEF456"], b)
    D.add_to_box(conn, ids["GHI789"], b)
    D.add_to_box(conn, ids["GHI789"], visible)
    for sc in ids:
        save_card(conn, ids[sc], fields={"name": f"Place {sc}"})
    clean = add_post(conn, "CLEAN1")
    D.add_to_box(conn, clean, visible)
    index, groups = build(conn, tmp_path)
    shown = {p["id"] for g in groups.values() for p in g["posts"]}
    # GHI789 is also in a Leave alone box: the PC refuses taps on it, so it stays off the phone entirely
    assert shown == {clean}
    text = json.dumps([index, groups])
    assert "SecretHiddenBox" not in text and "SecretAloneBox" not in text
    assert "Place ABC123" not in text and "Place DEF456" not in text


def test_empty_group_left_out_of_index_and_widget(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    D.add_to_box(conn, ids["ABC123"], D.create_box(conn, "Trips", "places"))
    index, groups = build(conn, tmp_path)
    assert index["widget"] == ["places"]
    assert [g["id"] for g in index["groups"]] == ["places"] and set(groups) == {"places"}


def test_done_value_is_an_allowed_status():
    for t, v in DONE.items():
        assert v in STATUSES[t], t
    assert {t for g in GROUPS.values() for t in g[1]} == set(DONE)


def test_thumb_embedded_missing_or_big_is_blank(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    box = D.create_box(conn, "Chairs", "furniture")
    for sc in ids:
        D.add_to_box(conn, ids[sc], box)
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "ABC123.webp").write_bytes(b"RIFF" + b"x" * 1000)
    (thumbs / "DEF456.webp").write_bytes(b"RIFF" + b"x" * (61 * 1024))
    pics = tmp_path / "pics"
    pics.mkdir()
    (pics / "ABC123.webp").write_bytes(b"RIFFpicture")
    _, groups = build(conn, tmp_path)
    by = {p["sc"]: p for p in groups["furniture"]["posts"]}
    assert by["ABC123"]["thumb"].startswith("data:image/webp;base64,")
    import base64
    assert base64.b64decode(by["ABC123"]["thumb"].split(",", 1)[1]) == b"RIFFpicture"  # pics/ wins over thumbs/
    assert by["DEF456"]["thumb"] == "" and by["GHI789"]["thumb"] == ""


def test_media_todo_count(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    films, books = D.create_box(conn, "Films", "films_tv"), D.create_box(conn, "Books", "books")
    rows = [("F1", films, "to watch"), ("F2", films, "To watch"), ("F3", films, "watched"), ("B1", books, "to read"),
            ("F4", films, "")]  # no status yet counts as to do
    for sc, box, status in rows:
        pid = add_post(conn, sc)
        D.add_to_box(conn, pid, box)
        save_card(conn, pid, fields={"title": sc, "status": status})
    index, _ = build(conn, tmp_path)
    media = next(g for g in index["groups"] if g["id"] == "media")
    assert media["count"] == 5 and media["todo"] == 4


def test_widget_order_follows_setting_and_newest_first(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    D.add_to_box(conn, ids["ABC123"], D.create_box(conn, "Trips", "places"))
    furn = D.create_box(conn, "Chairs", "furniture")
    old, new = add_post(conn, "OLD1", 10), add_post(conn, "NEW1", 999999)
    D.add_to_box(conn, old, furn)
    D.add_to_box(conn, new, furn)
    index, groups = build(conn, tmp_path, widget=("furniture", "places"))
    assert index["widget"] == ["furniture", "places"]
    scs = [p["sc"] for p in groups["furniture"]["posts"]]
    assert scs.index("NEW1") < scs.index("OLD1")


def test_big_picture_falls_back_to_the_post_thumb(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    box = D.create_box(conn, "Chairs", "furniture")
    D.add_to_box(conn, ids["ABC123"], box)
    (tmp_path / "thumbs").mkdir()
    (tmp_path / "pics").mkdir()
    (tmp_path / "pics" / "ABC123.webp").write_bytes(b"RIFF" + b"x" * (61 * 1024))
    (tmp_path / "thumbs" / "ABC123.webp").write_bytes(b"RIFFthumb")
    _, groups = build(conn, tmp_path)
    import base64
    assert base64.b64decode(groups["furniture"]["posts"][0]["thumb"].split(",", 1)[1]) == b"RIFFthumb"


def test_box_file_pictures_stop_at_the_budget(tmp_path, export_data, monkeypatch):
    from sorter.publish import phone as PH
    monkeypatch.setattr(PH, "MAX_GROUP_PICTURES", 3000)
    conn, _ = lib(tmp_path, export_data)
    box = D.create_box(conn, "Chairs", "furniture")
    (tmp_path / "thumbs").mkdir()
    for i in range(5):
        pid = add_post(conn, f"C{i}", saved_at=1000 - i)  # C0 newest
        D.add_to_box(conn, pid, box)
        (tmp_path / "thumbs" / f"C{i}.webp").write_bytes(b"RIFF" + b"x" * 1000)  # ~1.4 KB as base64
    _, groups = build(conn, tmp_path)
    posts = groups["furniture"]["posts"]
    assert [p["sc"] for p in posts] == ["C0", "C1", "C2", "C3", "C4"]  # every post still listed
    assert [bool(p["thumb"]) for p in posts] == [True, True, False, False, False]  # newest keep their pictures
