"""The Profumi box: perfume posts go into Shopping > Profumi by themselves, with no Claude call or Instagram
request, and posts in Leave alone or hidden boxes never do."""
import pytest

from sorter import box_setup as BS, db as D, products as PR, profumi as PF
from sorter.cards import save_card
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    shop = D.create_box(conn, "Shopping", "shopping")
    return conn, ids, boxes, shop


def _read(conn, pid, stype="shopping", summary="", tags="", fields=None, caption=""):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', ?)",
                 (pid, stype))
    conn.commit()
    save_card(conn, pid, fields=fields or {}, summary=summary, tags=tags)
    if caption:
        conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                     "read_at INTEGER)")
        conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption) VALUES (?, ?)", (pid, caption))
        conn.commit()


def _in(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def test_profumi_is_made_once_inside_shopping(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    row = D.get_collection(conn, cid)
    assert row["name"] == "Profumi" and row["parent_id"] == shop and D.effective_type(conn, cid) == "shopping"
    assert PF.ensure_box(conn) == cid
    with conn:
        conn.execute("UPDATE collections SET name = 'Fragranze' WHERE id = ?", (cid,))  # you renamed it
    assert PF.ensure_box(conn) is None and len(D.children(conn, shop)) == 1  # not made again


def test_no_shopping_box_means_no_profumi_yet(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    assert PF.ensure_box(conn) is None
    shop = D.create_box(conn, "Shopping", "shopping")
    assert D.get_collection(conn, PF.ensure_box(conn))["parent_id"] == shop  # made on the next start


def test_perfume_posts_are_filed_after_a_read_and_by_the_backfill(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    perfume, candle, museum = ids["GHI789"], ids["DEF456"], ids["ABC123"]
    _read(conn, perfume, summary="A niche fragrance from Le Labo, Santal 33 eau de parfum.", tags="perfume")
    _read(conn, candle, summary="A scented candle with a lovely fragrance.", tags="candles")
    _read(conn, museum, stype="places", summary="A perfume museum in Grasse.")
    assert PF.file_one(conn, perfume) and _in(conn, perfume, cid)
    assert not PF.file_one(conn, candle) and not PF.file_one(conn, museum)
    with conn:
        conn.execute("DELETE FROM post_collections WHERE collection_id = ?", (cid,))
    assert PF.backfill(conn) == 1 and _in(conn, perfume, cid)
    assert PF.backfill(conn) == 0  # cheap to run again


def test_italian_caption_counts_only_without_a_summary(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    pid = ids["GHI789"]
    _read(conn, pid, caption="Il mio profumo preferito per l'inverno")
    assert PF.file_one(conn, pid)
    other = ids["DEF456"]
    _read(conn, other, summary="A winter coat from COS.", caption="Abbinato al mio profumo preferito")
    assert not PF.file_one(conn, other)


def test_a_gift_guide_goes_in_only_when_most_products_are_perfume(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    guide, set_ = ids["GHI789"], ids["DEF456"]
    _read(conn, guide, summary="A Christmas gift guide with a perfume and other gifts.")
    PR.save(conn, guide, [{"name": "Santal 33", "looks_like": "perfume bottle"},
                          {"name": "Wool scarf", "looks_like": "scarf"}, {"name": "Mug", "looks_like": "mug"}])
    _read(conn, set_, summary="Three summer scents.")
    PR.save(conn, set_, [{"name": "Acqua di Parma Colonia", "looks_like": "cologne bottle"},
                         {"name": "Byredo Gypsy Water eau de parfum", "looks_like": "perfume bottle"}])
    assert not PF.file_one(conn, guide) and PF.file_one(conn, set_)


def test_a_post_you_took_out_is_never_put_back(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    pid = ids["GHI789"]
    _read(conn, pid, summary="An eau de toilette review.", tags="perfume")
    assert PF.file_one(conn, pid)
    D.remove_from_box(conn, pid, cid)
    assert PF.backfill(conn) == 0 and not _in(conn, pid, cid)


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_posts_never_go_into_profumi(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]  # in Workouts
    D.add_to_box(conn, pid, shop)  # also in Shopping: still never looked at
    _read(conn, pid, summary="A niche perfume haul.", tags="perfume")
    assert not PF.file_one(conn, pid) and PF.backfill(conn) == 0 and not _in(conn, pid, cid)


def test_a_profumi_box_left_alone_takes_nothing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, shop = _lib(tmp_path, export_data, monkeypatch)
    cid = PF.ensure_box(conn)
    D.set_leave_alone(conn, cid, True)
    pid = ids["GHI789"]
    _read(conn, pid, summary="A perfume.", tags="perfume")
    assert PF.profumi_box(conn) is None and not PF.file_one(conn, pid) and PF.backfill(conn) == 0


def test_claude_may_pick_profumi_itself():
    assert BS.load_setup()["boxes"]["Profumi"] == {"auto_file": True}
