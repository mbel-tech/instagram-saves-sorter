"""The AI box: every post about AI (not AI art) goes into one big AI box, old posts too, and posts in
Leave alone or hidden boxes never do."""
import json

import pytest

from sorter import ai_box as AI, box_setup as BS, db as D, extract as X
from sorter.cards import save_card
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch, extra=()):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    for name in extra:  # boxes the person already has, made before the AI box
        D.create_box(conn, name)
    f = tmp_path / "setup.json"
    rules = BS.load_setup()["boxes"]
    f.write_text(json.dumps({"boxes": {n: rules[n] for n in ("AI", "AI video tools",
                                                             "Claude plugins, connectors and tips", "Claude tips")}}),
                 encoding="utf-8")
    monkeypatch.setenv("SORTER_BOX_SETUP", str(f))
    BS.create_missing(conn, BS.load_setup())
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["path"]: b["id"] for b in D.flat_boxes(conn, include_hidden=True)}
    return conn, ids, boxes


def _read(conn, pid, *, summary="", tags="", caption="", fields=None, box=""):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                 "VALUES (?, 'done', 'resources', ?)", (pid, box))
    conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                 "read_at INTEGER)")
    conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption, answer, read_at) VALUES (?, ?, '{}', 0)",
                 (pid, caption))
    conn.commit()
    save_card(conn, pid, summary=summary, tags=tags, fields=fields or {})


def _in_box(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def test_setup_makes_a_top_ai_box_and_moves_the_ai_boxes_inside(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch, extra=("AI video tools", "Claude tips"))
    assert "AI" in boxes and D.get_collection(conn, boxes["AI"])["parent_id"] is None
    assert D.effective_type(conn, boxes["AI"]) == "resources"
    assert "AI > AI video tools" in boxes
    assert "AI > Claude plugins, connectors and tips" in boxes
    assert "AI > Claude plugins, connectors and tips > Claude tips" in boxes
    assert BS.create_missing(conn, BS.load_setup()) == []  # nothing made or moved twice


def test_claude_is_told_about_the_ai_box_and_ai_art():
    assert '"AI"' in X.SYSTEM and "AI art is not an AI post" in X.SYSTEM


@pytest.mark.parametrize("read", [
    dict(summary="A list of five AI tools that write your emails."),
    dict(tags="ai tools, productivity"),
    dict(caption="Come uso ChatGPT per studiare"),
    dict(caption="Prova Claude Code sul tuo progetto"),
    dict(caption="L'intelligenza artificiale spiegata semplice"),
    dict(fields={"title": "NotebookLM", "kind": "AI app"}),
    dict(box="AI"),
])
def test_ai_posts_are_found(tmp_path, export_data, monkeypatch, read):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], **read)
    assert AI.is_ai_post(conn, ids["GHI789"])


@pytest.mark.parametrize("read", [
    dict(caption="Grazie ai miei amici per la cena", summary="A dinner with friends."),  # Italian "ai"
    dict(summary="A café in Oslo.", caption="CIAO AI RAGAZZI"),  # shouting Italian, not Claude's words
    dict(summary="A painting by Claude Monet."),
    dict(summary="AI art: dreamy portraits made with Midjourney.", tags="ai art"),
    dict(tags="ai, digital art", caption="made with stable diffusion"),
    dict(summary="An AI artist shares AI-generated images of castles."),
])
def test_not_ai_posts_and_ai_art_stay_out(tmp_path, export_data, monkeypatch, read):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], **read)
    assert not AI.is_ai_post(conn, ids["GHI789"])


def test_backfill_files_old_ai_posts_next_to_their_boxes(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], summary="How to build an AI agent.")  # To sort
    _read(conn, ids["DEF456"], caption="Il bar usa ChatGPT per il menu")  # in Cafés
    _read(conn, ids["ABC123"], summary="A leg workout.")
    assert AI.backfill(conn) == 2
    assert _in_box(conn, ids["GHI789"], boxes["AI"]) and _in_box(conn, ids["DEF456"], boxes["AI"])
    assert _in_box(conn, ids["DEF456"], boxes["Cafés"])  # stays where it was too
    assert not _in_box(conn, ids["ABC123"], boxes["AI"])
    assert AI.backfill(conn) == 0  # running again adds nothing


def test_posts_already_in_an_ai_sub_box_are_not_added_again(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch, extra=("AI video tools",))
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, boxes["AI > AI video tools"])
    _read(conn, pid, summary="An AI video tool.")
    assert AI.backfill(conn) == 0 and not _in_box(conn, pid, boxes["AI"])


def test_backfill_never_puts_back_a_post_you_took_out(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, summary="An AI tool.")
    conn.execute("INSERT INTO hidden_memberships (post_id, collection_id, hidden_at) VALUES (?, ?, 0)",
                 (pid, boxes["AI"]))
    conn.commit()
    assert AI.backfill(conn) == 0 and AI.file_one(conn, pid) is False


def test_backfill_is_undoable_as_auto_filed(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], summary="An AI tool.")
    AI.backfill(conn)
    how = conn.execute("SELECT how FROM post_collections WHERE post_id = ? AND collection_id = ?",
                       (ids["GHI789"], boxes["AI"])).fetchone()[0]
    assert how == "auto"
    assert conn.execute("SELECT COUNT(*) FROM batches WHERE kind = 'auto'").fetchone()[0] == 1


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_posts_never_go_into_ai(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    for name in ("Workouts", "Cafés"):  # DEF456 is in Cafés: skipped even if it were in other boxes too
        if how == "leave_alone":
            D.set_leave_alone(conn, boxes[name], True)
        else:
            BS.hide_box(conn, boxes[name])
    for code in ("ABC123", "DEF456"):
        _read(conn, ids[code], summary="An AI tool.", tags="ai", box="AI")
    assert AI.backfill(conn) == 0
    assert AI.file_one(conn, ids["ABC123"]) is False
    assert not _in_box(conn, ids["ABC123"], boxes["AI"]) and not _in_box(conn, ids["DEF456"], boxes["AI"])


def test_art_inspiration_posts_never_go_into_ai(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch, extra=("Art inspiration",))
    pid = ids["GHI789"]
    D.add_to_box(conn, pid, boxes["Art inspiration"])
    _read(conn, pid, summary="A collage made with an AI tool.")
    assert AI.backfill(conn) == 0 and not _in_box(conn, pid, boxes["AI"])


def test_an_ai_box_left_alone_takes_nothing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    D.set_leave_alone(conn, boxes["AI"], True)
    _read(conn, ids["GHI789"], summary="An AI tool.")
    assert AI.backfill(conn) == 0 and AI.file_one(conn, ids["GHI789"]) is False


def test_a_post_just_read_goes_into_ai_too(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    pid = ids["DEF456"]  # in Cafés
    _read(conn, pid, summary="A café that takes orders through an AI assistant.")
    assert AI.file_one(conn, pid) is True
    assert _in_box(conn, pid, boxes["AI"]) and _in_box(conn, pid, boxes["Cafés"])


def test_app_start_backfills(tmp_path, export_data, monkeypatch):
    from sorter.web import create_app
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], summary="An AI tool.")
    conn.close()
    create_app(tmp_path / "lib.db", auto_understand=False)
    conn = D.connect(tmp_path / "lib.db")
    assert _in_box(conn, ids["GHI789"], boxes["AI"])
