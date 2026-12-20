"""Phone taps: the PC collects them through wrangler, checks each one, applies it, and clears the store."""
import json
import time
from pathlib import Path
from types import SimpleNamespace

from sorter import checks as CK
from sorter import db as D
from sorter import taps as TP
from sorter.cards import get_card, save_card
from sorter.publish.snapshot import build_snapshot


def setup(tmp_path):
    conn = D.connect(tmp_path / "library.db")
    with conn:
        places = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Places', 'places', 'user')").lastrowid
    with conn:
        pid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES ('abc', 'u', 'a', 1, 1)").lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, places))
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (pid,))
    save_card(conn, pid, fields={"name": "Luini", "city": "Milan", "status": "want to go"}, sources={"name": "ai"})
    return conn, pid


class Wrangler:
    """Stands in for `npx wrangler@4 kv ...`."""

    def __init__(self, taps, namespaces=None):
        self.store = {f"tap:{t['t']}:{i}": t for i, t in enumerate(taps)}
        self.namespaces = namespaces if namespaces is not None else [{"id": "ns1", "title": "my-saves-taps"}]
        self.calls = []

    def __call__(self, cmd, **kw):
        args = cmd[3:]
        self.calls.append(args)
        if args[:3] == ["kv", "namespace", "list"]:
            out = json.dumps(self.namespaces)
        elif args[:3] == ["kv", "key", "list"]:
            assert "--remote" in args and args[args.index("--namespace-id") + 1] == "ns1"
            out = "banner line\n" + json.dumps([{"name": k, "metadata": v} for k, v in self.store.items()])
        elif args[:3] == ["kv", "bulk", "delete"]:
            assert "--force" in args
            for k in json.loads((Path(kw["cwd"]) / args[3]).read_text()):
                self.store.pop(k, None)
            out = "deleted"
        else:
            raise AssertionError(args)
        return SimpleNamespace(returncode=0, stdout=out, stderr="")


def now():
    return int(time.time())


def test_a_status_tap_is_applied_and_the_store_is_cleared(tmp_path):
    conn, pid = setup(tmp_path)
    t = now() + 5
    w = Wrangler([{"k": "status", "p": pid, "t": t, "v": "been"}])
    res = TP.collect(conn, "my-saves", runner=w)
    assert res == {"applied": 1, "skipped": 0, "error": ""}
    card = get_card(conn, pid)
    assert card["fields"]["status"] == "been" and card["sources"]["status"] == "you"
    assert w.store == {} and TP.seen(conn) == t


def test_bad_taps_are_skipped_and_cleared_too(tmp_path):
    conn, pid = setup(tmp_path)
    w = Wrangler([{"k": "status", "p": pid, "t": now(), "v": "bought"},  # not a place status
                  {"k": "status", "p": 9999, "t": now(), "v": "been"},   # no such post
                  {"k": "drop table", "p": pid, "t": now()},
                  {"k": "status", "p": "x", "t": "y"},
                  {"k": "status", "p": pid, "t": now() + 86400, "v": "been"}])  # from the future
    res = TP.collect(conn, "my-saves", runner=w)
    assert res["applied"] == 0 and res["skipped"] == 5 and w.store == {}
    assert get_card(conn, pid)["fields"]["status"] == "want to go"


def test_the_pc_wins_when_you_changed_it_there_after_the_tap(tmp_path):
    conn, pid = setup(tmp_path)
    tap_time = now() - 100
    save_card(conn, pid, fields={**get_card(conn, pid)["fields"], "status": "loved"}, sources={"status": "you"})
    assert TP.apply(conn, {"k": "status", "p": pid, "t": tap_time, "v": "been"}) == "changed on the PC since"
    assert get_card(conn, pid)["fields"]["status"] == "loved"


def test_keep_letgo_wrong_and_answers(tmp_path):
    conn, pid = setup(tmp_path)
    assert TP.apply(conn, {"k": "letgo", "p": pid, "t": now()}) == "applied"
    assert conn.execute("SELECT mark FROM post_marks WHERE post_id = ?", (pid,)).fetchone()[0] == "let_go"
    assert TP.apply(conn, {"k": "wrong", "p": pid, "t": now(), "v": "  wrong   city  "}) == "applied"
    f = [x for x in CK.for_post(conn, pid) if x["check"] == "phone_wrong"][0]
    assert "wrong city" in f["message"]
    assert TP.apply(conn, {"k": "right", "p": pid, "t": now() + 1, "f": 99999}) == "no such doubt"
    assert TP.apply(conn, {"k": "ignore", "p": pid, "t": now() + 1, "f": f["id"]}) == "applied"
    assert CK.get_flag(conn, f["id"])["status"] == "ignored"
    assert TP.apply(conn, {"k": "right", "p": pid, "t": now() + 2, "f": f["id"]}) == "already answered"


def test_answer_on_a_doubt_of_another_post_is_refused(tmp_path):
    conn, pid = setup(tmp_path)
    CK.raise_phone_doubt(conn, pid, "")
    fid = CK.for_post(conn, pid)[0]["id"]
    with conn:
        other = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES ('o', 'u', 'a', 1, 1)").lastrowid
    assert TP.apply(conn, {"k": "right", "p": other, "t": now() + 1, "f": fid}) == "no such doubt"


def test_no_store_yet_or_wrangler_fails_never_breaks_publish(tmp_path):
    conn, pid = setup(tmp_path)
    assert TP.collect(conn, "my-saves", runner=Wrangler([], namespaces=[])) == {"applied": 0, "skipped": 0, "error": ""}

    def broken(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="Not logged in")
    res = TP.collect(conn, "my-saves", runner=broken)
    assert res["applied"] == 0 and "Not logged in" in res["error"]
    assert TP.collect(conn, "", runner=broken)["error"] == ""


def test_snapshot_carries_statuses_doubts_and_taps_seen(tmp_path):
    conn, pid = setup(tmp_path)
    CK.raise_phone_doubt(conn, pid, "closed now")
    D.set_state(conn, TP.STATE, "1234")
    snap = build_snapshot(conn, hidden_boxes=[], now=now())
    assert "been" in snap.cards[pid]["statuses"]
    assert snap.index["taps_seen"] == 1234
    assert any(f["post"] == pid and "closed now" in f["msg"] for f in snap.index["flags"])


def test_the_worker_file_ships_with_the_site(tmp_path):
    from sorter.publish.site import APP_DIR
    js = (APP_DIR / "_worker.js").read_text(encoding="utf-8")
    assert "env.TAPS" in js and "Cf-Access-Jwt-Assertion" in js and "env.ASSETS.fetch" in js


def test_left_alone_and_hidden_boxes_are_never_touched(tmp_path):
    conn, pid = setup(tmp_path)
    with conn:
        inspo = conn.execute("INSERT INTO collections (name, type, source, leave_alone) VALUES ('Inspo', 'none', 'user', 1)").lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (pid, inspo))
    for tap in ({"k": "status", "p": pid, "t": now(), "v": "been"}, {"k": "wrong", "p": pid, "t": now()},
                {"k": "letgo", "p": pid, "t": now()}):
        assert TP.apply(conn, tap) == "left alone"
    assert get_card(conn, pid)["fields"]["status"] == "want to go" and CK.for_post(conn, pid) == []
    with conn:
        conn.execute("UPDATE collections SET leave_alone = 0 WHERE id = ?", (inspo,))
    D.ensure_hidden(conn)
    with conn:
        conn.execute("INSERT INTO box_hidden (collection_id) VALUES (?)", (inspo,))
    assert TP.apply(conn, {"k": "status", "p": pid, "t": now(), "v": "been"}) == "left alone"


def test_done_status_from_phone_applies(tmp_path):
    """The phone's Done button sends phone.DONE[type]: it must be a status the PC accepts."""
    from sorter.publish.phone import DONE
    conn, pid = setup(tmp_path)
    assert TP.apply(conn, {"k": "status", "p": pid, "t": now() + 5, "v": DONE["places"]}) == "applied"
    assert get_card(conn, pid)["fields"]["status"] == "been"
    with conn:
        food = conn.execute("INSERT INTO collections (name, type, source) VALUES ('Food', 'recipes', 'user')").lastrowid
        rid = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) VALUES ('rec', 'u', 'a', 1, 1)").lastrowid
        conn.execute("INSERT INTO post_collections (post_id, collection_id, how) VALUES (?, ?, 'hand')", (rid, food))
    save_card(conn, rid, fields={"title": "Pasta", "status": "to cook"})
    assert TP.apply(conn, {"k": "status", "p": rid, "t": now() + 5, "v": DONE["recipes"]}) == "applied"
    assert get_card(conn, rid)["fields"]["status"] == "cooked"
