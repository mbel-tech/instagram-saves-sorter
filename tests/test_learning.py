"""The sorter learns from the way the person files: local author/tag rules and Claude's filing history."""
import pytest

from sorter import bulk as BK
from sorter import db as D
from sorter import extract as X
from sorter import learning as LR
from sorter import sorting as S
from sorter.cards import save_card


def lib(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        cafes = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Cafes', 'places', 'user')").lastrowid
        diy = conn.execute("INSERT INTO collections (name, type, source) VALUES ('DIY', 'diy', 'user')").lastrowid
        inspo = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Poster inspo', 'none', 'instagram')").lastrowid
    return conn, cafes, diy, inspo


def post(conn, code, author, *, box=None, how="hand", sbox="", stype="", summary="", tags=""):
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at) VALUES (?, 'u', ?, 1)",
                           (code, author)).lastrowid
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type, suggested_box, new_box_name) "
                     "VALUES (?, 'done', ?, ?, '')", (pid, stype, sbox))
        if box:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, ?)", (pid, box, how))
    if summary or tags:
        save_card(conn, pid, summary=summary, tags=tags)
    return pid


def test_author_rule_sets_yes_and_groups_to_sort(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    for i in range(3):
        post(conn, f"c{i}", "beanbar", box=cafes, how=("hand", "bulk", "instagram")[i])
    new = post(conn, "n", "beanbar", stype="diy", sbox="DIY")
    ch = S.choices(conn, new)
    assert ch["yes"]["id"] == cafes
    assert "3 posts by @beanbar" in ch["why"] and "Cafes" in ch["why"]
    assert ch["chips"][0]["id"] == diy  # the AI's box stays one tap away
    g = {x["key"]: x for x in BK.inbox_groups(conn)}
    assert new in g[f"box:{cafes}"]["ids"] and f"box:{diy}" not in g


def test_too_few_or_mixed_posts_teach_nothing(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    post(conn, "a", "few", box=cafes)
    post(conn, "b", "few", box=cafes)
    for i, b in enumerate((cafes, cafes, diy, diy)):
        post(conn, f"m{i}", "mixed", box=b)
    for author in ("few", "mixed"):
        new = post(conn, f"n-{author}", author, stype="diy", sbox="DIY")
        assert S.choices(conn, new)["yes"]["id"] == diy and S.choices(conn, new)["why"] == ""


def test_auto_filed_posts_do_not_count(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    for i in range(3):
        post(conn, f"c{i}", "beanbar", box=cafes, how="auto")
    new = post(conn, "n", "beanbar", stype="diy", sbox="DIY")
    assert S.choices(conn, new)["yes"]["id"] == diy


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_are_never_learned_from(tmp_path, how):
    conn, cafes, diy, inspo = lib(tmp_path)
    (D.set_leave_alone if how == "leave_alone" else D.set_hidden)(conn, inspo, True)
    for i in range(3):
        post(conn, f"k{i}", "silkhouse", box=inspo, how="instagram", summary=f"secret poster board {i}", tags="poster")
    # also in another box: still left out completely, because it touches the private board
    both = post(conn, "both", "beanbar", box=cafes, summary="secret both", tags="poster")
    with conn:
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'instagram')", (both, inspo))
    assert all(r[0] != both and r[1] != inspo for r in LR.filed(conn))
    new = post(conn, "n", "silkhouse", stype="diy", sbox="DIY", tags="poster")
    ch = S.choices(conn, new)
    assert ch["yes"]["id"] == diy and ch["why"] == "" and all(b["id"] != inspo for b in ch["chips"])
    text = LR.examples_text(conn)
    assert "Poster" not in text and "secret" not in text and "silkhouse" not in text
    assert all(g.get("box_id") != inspo for g in BK.inbox_groups(conn))


def test_tags_you_use_in_a_box_add_it_to_the_chips(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    for i in range(3):
        post(conn, f"c{i}", f"shop{i}", box=cafes, tags="flat white, coffee")
    new = post(conn, "n", "someone", stype="diy", sbox="DIY", tags="coffee")
    ch = S.choices(conn, new)
    assert ch["yes"]["id"] == diy and ch["chips"][0]["id"] == cafes


def test_examples_text_for_claude(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    for i in range(2):
        post(conn, f"c{i}", "beanbar", box=cafes, summary=f"A tiny espresso bar {i}")
    post(conn, "fix", "maker", box=cafes, sbox="DIY", summary="Coffee cart you can build")
    post(conn, "auto", "bot", box=diy, how="auto", summary="filed by the app")
    text = LR.examples_text(conn)
    assert "- Cafes (3 filed); often from @beanbar" in text
    assert "Coffee cart you can build (Claude had guessed another box)" in text
    assert text.index("Coffee cart") < text.index("tiny espresso")  # corrections first
    assert "filed by the app" not in text and "DIY" not in text
    req = X.build_request(author="a", caption="c", boxes=[("Cafes", "places")], history=text)
    cached = req["system"][1]
    assert "<filing_history>" in cached["text"] and cached["cache_control"] == {"type": "ephemeral"}
    assert "<filing_history>" not in X.build_request(author="a", caption="c")["system"][1]["text"]


def test_examples_text_is_capped(tmp_path, monkeypatch):
    conn, cafes, diy, _ = lib(tmp_path)
    monkeypatch.setattr(LR, "MAX_CHARS", 300)
    for i in range(20):
        post(conn, f"c{i}", "beanbar", box=cafes, summary="x" * 130)
    assert len(LR.examples_text(conn)) <= 300


def test_no_auto_filing_when_your_filing_says_another_box(tmp_path):
    conn, cafes, diy, _ = lib(tmp_path)
    for i in range(3):
        post(conn, f"c{i}", "beanbar", box=cafes)
    new = post(conn, "n", "beanbar", stype="diy", sbox="DIY")
    assert BK.auto_file_after_read(conn, new, tmp_path) is None
    assert D.inbox_count(conn) == 1
    other = post(conn, "o", "stranger", stype="diy", sbox="DIY")
    assert BK.auto_file_after_read(conn, other, tmp_path)["id"] == diy
