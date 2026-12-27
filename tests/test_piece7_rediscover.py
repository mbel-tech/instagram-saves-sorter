"""Using the saves: daily picks, digest, still want it, saved again, stats, spot check, ask in words, read again."""
import json
import time
from datetime import date
from types import SimpleNamespace

from fastapi.testclient import TestClient

from sorter import db as D
from sorter import finder as FD
from sorter import rediscover as RD
from sorter.cards import get_card, save_card
from sorter.web import create_app

YEAR = 365 * 86400


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Places', 'places', 'user')").lastrowid
        films = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Films', 'films_tv', 'user')").lastrowid
    return conn, places, films


def post(conn, code, box, fields=None, saved=None, imported=1, sources=None, stype="places"):
    saved = int(time.time()) - 10 * 86400 if saved is None else saved
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES (?, 'u', ?, ?, ?)",
                           (code, f"acc{code[0]}", imported, saved)).lastrowid
        if box:
            conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, box))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', ?)", (pid, stype))
    if fields:
        save_card(conn, pid, fields=fields, sources=sources or {k: "ai" for k in fields})
    return pid


def client(tmp_path):
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1")


def test_daily_picks_are_things_still_to_do_and_stable_per_day(tmp_path):
    conn, places, films = setup(tmp_path)
    todo = [post(conn, f"t{i}", places, {"name": f"P{i}"}) for i in range(5)]
    post(conn, "b", places, {"name": "Been", "status": "been"})
    wish = post(conn, "w", films, {"title": "Heat", "status": "to watch"}, stype="films_tv")
    post(conn, "x", None, {"name": "Unsorted"})
    pool = {p for p, _ in RD.still_to_do(conn)}
    assert pool == set(todo) | {wish}
    day = date(2026, 12, 21)
    a = RD.picks(RD.still_to_do(conn), day)
    assert len(a) == 3 == len(set(a)) and a == RD.picks(RD.still_to_do(conn), day)
    days = RD.pick_days(conn, day)
    assert len(days) == 14 and all(len(v) == 3 for v in days.values())


def test_picks_lean_towards_older_saves(tmp_path):
    conn, places, _ = setup(tmp_path)
    now = int(time.time())
    old = post(conn, "o", places, {"name": "Old"}, saved=now - 3 * YEAR)
    new = [post(conn, f"n{i}", places, {"name": f"N{i}"}, saved=now - 86400) for i in range(5)]
    pool = RD.still_to_do(conn)
    hits = sum(old in RD.picks(pool, date.fromordinal(date.today().toordinal() + i), n=1) for i in range(200))
    assert hits > 100  # 1 of 6 posts, but picked most days


def test_snapshot_and_widget_carry_picks_digest_and_times_saved(tmp_path):
    from sorter.publish.snapshot import build_snapshot, widget_data
    conn, places, _ = setup(tmp_path)
    a = post(conn, "a", places, {"name": "Bar Basso"})
    b = post(conn, "b", places, {"name": "Bar Basso"})
    with conn:
        conn.execute("INSERT INTO merges (post_id, into_id) VALUES (?, ?)", (b, a))
    now = int(time.time())
    snap = build_snapshot(conn, hidden_boxes=[], now=now)
    today = date.today().isoformat()
    assert snap.index["picks"][today] == [a]
    assert snap.cards[a]["saved_times"] == 2 and next(p for p in snap.index["posts"] if p["id"] == a)["n"] == 2
    assert widget_data(snap, today)["picks"][today] == ["Bar Basso"]


def test_weekly_digest(tmp_path):
    conn, places, films = setup(tmp_path)
    now = int(time.time())
    post(conn, "old", places, {"name": "Lulu"}, imported=now - 30 * 86400)
    post(conn, "p1", places, {"name": "Lulu"}, imported=now)
    post(conn, "p2", places, {"name": "Other"}, imported=now)
    post(conn, "f1", films, {"title": "Heat"}, imported=now, stype="films_tv")
    with conn:
        conn.execute("INSERT INTO sync_runs (started_at, finished_at, status, new_posts, pages, message) "
                     "VALUES (?, ?, 'ok', 3, 1, '')", (now - 2, now + 2))
    d = RD.digest(conn)
    assert d["new"] == 3 and d["by_type"][0] == ("Places", 2) and d["again"] == 1
    assert RD.digest_text(d) == "3 new saves: 2 places, 1 films and tv, 1 you had already saved."
    assert "Last weekly check: 3 new saves" in client(tmp_path).get("/").text


def test_still_want_it_keep_and_let_go(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, _ = setup(tmp_path)
    now = int(time.time())
    old = [post(conn, f"o{i}", places, {"name": f"O{i}"}, saved=now - 3 * YEAR) for i in range(3)]
    post(conn, "t", places, {"name": "Touched"}, saved=now - 3 * YEAR, sources={"name": "you"})
    post(conn, "s", places, {"name": "Been", "status": "been"}, saved=now - 3 * YEAR)
    post(conn, "n", places, {"name": "New"})
    assert RD.stale(conn) == old
    c = client(tmp_path)
    assert "(3)" in c.get("/still-want").text.split("<h1>")[1].split("</h1>")[0]
    c.post(f"/still-want/{old[0]}/keep")
    c.post(f"/still-want/{old[1]}/letgo")
    assert RD.stale(conn) == [old[2]]
    assert old[1] not in {p["id"] for p in D.posts_in_boxes(conn, [places])}
    assert old[1] not in {p["id"] for p, in [(r,) for r in FD.find(conn, {"q": "O1"})[0]]}
    assert [r["id"] for r in FD.find(conn, {"letgo": "1"})[0]] == [old[1]]
    assert "Bring it back" in c.get(f"/posts/{old[1]}").text
    c.post(f"/posts/{old[1]}/bring-back")
    assert old[1] in {p["id"] for p in D.posts_in_boxes(conn, [places])}


def test_let_go_is_off_the_phone(tmp_path):
    from sorter.publish.snapshot import build_snapshot
    conn, places, _ = setup(tmp_path)
    a = post(conn, "a", places, {"name": "A"})
    RD.mark(conn, a, "let_go")
    assert a not in {p["id"] for p in build_snapshot(conn, hidden_boxes=[], now=1).index["posts"]}


def test_stats_page(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, _ = setup(tmp_path)
    for i in range(3):
        post(conn, f"a{i}", places, {"name": f"A{i}"})
    st = RD.stats(conn)
    assert st["total"] == 3 and sum(n for _, n in st["weeks"]) == 3 and st["authors"][0] == ("acca", 3)
    assert st["growing"][0] == ("Places", 3)
    assert "Accounts you save most" in client(tmp_path).get("/stats").text


def test_spot_check(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, _ = setup(tmp_path)
    a = post(conn, "a", places, {"name": "Bar Basso", "city": "Milan"})
    post(conn, "b", places, {"name": "Mine"}, sources={"name": "you"})
    sample = RD.spot_sample(conn, seed=1)
    assert [x["id"] for x in sample] == [a] and sample[0]["guessed"] == {"name": "Bar Basso", "city": "Milan"}
    c = client(tmp_path)
    assert "Bar Basso" in c.get("/spot-check").text
    c.post(f"/spot-check/{a}/right", data={"kind": "places"})
    assert RD.spot_score(conn) == [{"type": "places", "label": "Places", "right": 1, "total": 1}]
    assert RD.spot_sample(conn) == []


def test_ask_in_words(tmp_path):
    conn, places, _ = setup(tmp_path)
    post(conn, "a", places, {"name": "Café", "city": "Copenhagen"})
    opts = FD.options(conn)
    sent = []

    def call(req):
        sent.append(req)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(
            {"words": "working", "type": "places", "city": "copenhagen", "status": "", "box": "Nope"}))])
    assert RD.ask(conn, "cafés in Copenhagen good for working", opts, call=call) == {
        "q": "working", "type": "places", "city": "Copenhagen"}
    assert "Copenhagen" in sent[0]["messages"][0]["content"] and sent[0]["max_tokens"] <= 400


def test_read_again_with_a_hint_replaces_guessed_fields_only(tmp_path):
    from sorter import extract as X
    from sorter import pipeline as PL
    conn, places, _ = setup(tmp_path)
    pid = post(conn, "a", places, {"name": "Hotel Lux", "city": "Milan", "address": "Via X 1"},
               sources={"name": "ai", "city": "you", "address": "ai"})
    ex = X.Extraction(suggested_type="places", fields={"name": "Bar Lux", "city": "Rome", "address": "Via Y 2"},
                      named_in_post=True)
    PL._apply(conn, pid, D.get_post(conn, pid), ex, comments=[], transcript="", screen="", colours="", caption="",
              lock=None or __import__("contextlib").nullcontext(), replace_guessed=True)
    f = get_card(conn, pid)["fields"]
    assert f["name"] == "Bar Lux" and f["address"] == "Via Y 2" and f["city"] == "Milan"
    req = X.build_request(author="a", caption="c", hint="it's the bar, not the hotel")
    assert "<owner_hint>it's the bar, not the hotel</owner_hint>" in req["messages"][0]["content"][-1]["text"]
