"""Publishing to the phone by itself: every 2 hours at most, only when posts were filed, never because of
Leave alone, hidden or phone-hidden boxes."""
import json
import threading

from fastapi.testclient import TestClient

from sorter import auto_publish as AP, db as D
from sorter import settings as ST
from sorter.importer import import_export
from sorter.status import lines
from sorter.web import create_app

T0 = 1_800_000_000  # a fixed "now" for the tests
HOUR = 3600


def lib(tmp_path, export_data, project="my-saves"):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    conn.execute("UPDATE post_collections SET added_at = ?", (T0 - 10 * HOUR,))  # the import: long ago
    conn.commit()
    if project:
        (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": project}), encoding="utf-8")
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def published_at(conn, at):
    D.set_state(conn, "last_publish", "https://my-saves.pages.dev")
    conn.execute("UPDATE app_state SET at = ? WHERE key = 'last_publish'", (at,))
    conn.commit()


def file_at(conn, post, box, at):
    D.add_to_box(conn, post, box)
    conn.execute("UPDATE post_collections SET added_at = ? WHERE post_id = ? AND collection_id = ?", (at, post, box))
    conn.commit()


def run(conn, tmp_path, now, publish=None):
    calls = []
    def fake():
        calls.append(now)
        if publish:
            publish()
        published_at(conn, now)  # what the real publish does when it works
    msg = AP.tick(conn, tmp_path, lock=threading.RLock(), publishing=threading.Lock(), publish=fake, now=now)
    return calls, msg


def test_publishes_when_posts_were_filed_and_two_hours_passed(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - HOUR)
    calls, msg = run(conn, tmp_path, T0)
    assert calls == [T0] and "1 new" in msg


def test_nothing_filed_means_no_publish(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    assert run(conn, tmp_path, T0) == ([], "")


def test_waits_two_hours_after_the_last_publish(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - HOUR)
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - 60)
    assert run(conn, tmp_path, T0)[0] == []
    assert run(conn, tmp_path, T0 + HOUR + 1)[0] == [T0 + HOUR + 1]
    assert run(conn, tmp_path, T0 + 2 * HOUR)[0] == []  # just published, nothing new since


def test_hours_setting_and_off(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - HOUR)
    ST.save(tmp_path, auto_publish_hours=4)
    assert run(conn, tmp_path, T0)[0] == []
    ST.save(tmp_path, auto_publish_hours=0)
    assert run(conn, tmp_path, T0 + 10 * HOUR)[0] == []
    assert ST.load(tmp_path / "nowhere")["auto_publish_hours"] == 2.0


def test_no_cloudflare_project_means_no_publish(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data, project="")
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - HOUR)
    assert run(conn, tmp_path, T0)[0] == []


def test_leave_alone_hidden_and_phone_hidden_boxes_never_count(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    alone = D.create_box(conn, "Book inspo")
    D.set_leave_alone(conn, alone, True)
    hidden = D.create_box(conn, "Private board")
    D.set_hidden(conn, hidden, True)
    inside_hidden = D.create_subbox(conn, hidden, "Inside")
    off_phone = D.create_box(conn, "Not on phone")
    inside_off_phone = D.create_subbox(conn, off_phone, "Also not")
    (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": "my-saves",
                                                       "hidden_boxes": [off_phone]}), encoding="utf-8")
    for box in (alone, hidden, inside_hidden, off_phone, inside_off_phone):
        file_at(conn, ids["GHI789"], box, T0 - HOUR)
    assert AP.new_filings(conn, tmp_path, T0 - 3 * HOUR) == 0
    assert run(conn, tmp_path, T0)[0] == []
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - HOUR)
    assert AP.new_filings(conn, tmp_path, T0 - 3 * HOUR) == 1


def test_failure_waits_for_the_next_interval_and_shows_on_home(tmp_path, export_data):
    import time
    now = time.time()  # the failure is stored with the real clock, so use it here
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, int(now) - 3 * HOUR)
    file_at(conn, ids["GHI789"], boxes["Workouts"], int(now) - HOUR)
    calls = []
    def failing():
        calls.append(1)
        raise RuntimeError("wrangler is signed out")
    lock = threading.RLock()
    msg = AP.tick(conn, tmp_path, lock=lock, publishing=threading.Lock(), publish=failing, now=now)
    assert "failed" in msg and calls == [1]
    assert AP.tick(conn, tmp_path, lock=lock, publishing=threading.Lock(), publish=failing, now=now + 600) == ""
    assert calls == [1]  # not retried every 10 minutes
    phone = [x for x in lines(conn, tmp_path, run={}, sync={}, schedule_on=None, now=now) if x["what"] == "Phone"][0]
    assert phone["ok"] is False and "wrangler is signed out" in phone["text"]


def test_skips_while_a_publish_is_running(tmp_path, export_data):
    conn, ids, boxes = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    file_at(conn, ids["GHI789"], boxes["Workouts"], T0 - HOUR)
    busy = threading.Lock()
    busy.acquire()
    calls = []
    assert AP.tick(conn, tmp_path, lock=threading.RLock(), publishing=busy, publish=lambda: calls.append(1),
                   now=T0) == ""
    assert calls == []


def test_settings_page_saves_the_hours(tmp_path, monkeypatch, export_data):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    dbp = tmp_path / "library.db"
    import_export(D.connect(dbp), export_data)
    c = TestClient(create_app(dbp), base_url="http://127.0.0.1:8765")
    assert 'name="auto_publish_hours"' in c.get("/settings").text
    r = c.post("/settings/save", data={"tmdb_region": "IT", "price_input": "0.1", "price_output": "0.5",
                                       "price_search": "0.01", "auto_publish_hours": "3"}, follow_redirects=False)
    assert r.status_code == 303 and ST.load(tmp_path)["auto_publish_hours"] == 3.0
    r = c.post("/settings/save", data={"tmdb_region": "IT", "price_input": "0.1", "price_output": "0.5",
                                       "price_search": "0.01", "auto_publish_hours": "-1"})
    assert r.status_code == 400


# --- the scrapbook: a tap on the phone is a reason to publish ------------------------------------------------------

def look(conn, tmp_path, now, scraps=0):
    looked, published = [], []

    def collect():
        looked.append(now)
        if scraps:
            D.set_state(conn, "scrap_waiting", str(scraps))

    def publish():
        published.append(now)
        published_at(conn, now)
        D.clear_state(conn, "scrap_waiting")
    AP.tick(conn, tmp_path, lock=threading.RLock(), publishing=threading.Lock(), publish=publish, collect=collect,
            now=now)
    if looked:
        conn.execute("UPDATE app_state SET at = ? WHERE key = 'taps_looked'", (now,))
    return looked, published


def test_a_scrapbook_tap_publishes_but_other_taps_do_not(tmp_path, export_data):
    conn, _, _ = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)
    assert look(conn, tmp_path, T0) == ([T0], [])
    assert look(conn, tmp_path, T0 + 600, scraps=1) == ([], [])  # looks again only after half an hour
    assert look(conn, tmp_path, T0 + 1800, scraps=1) == ([T0 + 1800], [T0 + 1800])


def test_no_look_for_taps_within_two_hours_or_when_off(tmp_path, export_data):
    conn, _, _ = lib(tmp_path, export_data)
    published_at(conn, T0 - HOUR)
    assert look(conn, tmp_path, T0, scraps=1) == ([], [])
    ST.save(tmp_path, auto_publish_hours=0)
    assert look(conn, tmp_path, T0 + 9 * HOUR, scraps=1) == ([], [])


def test_collecting_notes_scrapbook_taps(tmp_path):
    from tests.test_piece8_taps import Wrangler, now, setup
    from sorter import taps as TP
    conn, pid = setup(tmp_path)
    TP.collect(conn, "my-saves", runner=Wrangler([{"k": "keep", "p": pid, "t": now()}]))
    assert AP.scraps_waiting(conn) == 0
    TP.collect(conn, "my-saves", runner=Wrangler([{"k": "status", "p": pid, "t": now() + 5, "v": "been"},
                                                     {"k": "scrap", "p": pid, "t": now() + 6, "v": "st:star"}]))
    assert AP.scraps_waiting(conn) == 2


def test_a_look_that_fails_is_shown_and_clears_when_it_works(tmp_path, export_data):
    conn, _, _ = lib(tmp_path, export_data)
    published_at(conn, T0 - 3 * HOUR)

    def go(now, error):
        AP.tick(conn, tmp_path, lock=threading.RLock(), publishing=threading.Lock(), publish=lambda: None,
                collect=lambda: {"applied": 0, "skipped": 0, "error": error}, now=now)
        conn.execute("UPDATE app_state SET at = ? WHERE key = 'taps_looked'", (now,))
        return D.get_state(conn, "auto_publish_error")
    assert "wrangler failed" in go(T0, "wrangler failed: log in")["value"]
    assert go(T0 + 3600, "") is None
