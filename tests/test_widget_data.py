"""data/widget.json for the Scriptable Home Screen widget: next 10 things coming up and the to-do counts."""
import json
from datetime import date, timedelta

from sorter import db as D
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.site import write_site
from sorter.publish.snapshot import build_snapshot, widget_data


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def test_widget_data_next_10_soonest_first_past_dropped(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    today = date(2027, 1, 10)
    rows = [("Old", "2027-01-01", None), ("Ongoing", "2027-01-08", "2027-01-12")]
    rows += [(f"E{i:02d}", (today + timedelta(days=i)).isoformat(), None) for i in range(12, 0, -1)]
    for t, s, e in rows:
        conn.execute("INSERT INTO events (post_id, title, kind, city, start_date, end_date) VALUES (?, ?, 'market', 'Oslo', ?, ?)",
                     (ids["DEF456"], t, s, e))
    conn.commit()
    snap = build_snapshot(conn, hidden_boxes=[], now=1)
    w = widget_data(snap, today.isoformat(), site_url="https://my-saves.pages.dev")
    titles = [c["title"] for c in w["coming"]]
    assert len(titles) == 10 and titles[0] == "Ongoing" and "Old" not in titles and titles[1] == "E01"
    assert set(w["coming"][0]) == {"start", "end", "title", "city", "kind"}
    assert w["url"] == "https://my-saves.pages.dev/#/coming-up" and w["v"] == 1 and w["updated_at"] == 1


def test_widget_counts_match_todo_rules(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    films = D.create_box(conn, "Films", "films_tv")
    sub = D.create_subbox(conn, films, "Horror")
    books = D.create_box(conn, "Books", "books")
    D.add_to_box(conn, ids["ABC123"], sub)
    save_card(conn, ids["ABC123"], fields={"title": "Alien", "status": "To watch"})
    D.add_to_box(conn, ids["DEF456"], books)
    save_card(conn, ids["DEF456"], fields={"title": "Dune", "status": "reading"})
    D.add_to_box(conn, ids["GHI789"], books)
    save_card(conn, ids["GHI789"], fields={"title": "Done", "status": "read"})
    w = widget_data(build_snapshot(conn, hidden_boxes=[], now=1), "2027-01-01")
    assert w["to_watch"] == 1 and w["to_read"] == 1 and w["url"] == "#/coming-up"


def test_widget_data_has_no_private_text(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    save_card(conn, ids["DEF456"], fields={"name": "Lulu"}, notes="SECRET-NOTE", transcript="SECRET-TRANSCRIPT",
              summary="SECRET-SUMMARY")
    conn.execute("INSERT INTO events (post_id, title, kind, start_date) VALUES (?, 'Market', 'market', '2099-01-01')",
                 (ids["DEF456"],))
    conn.commit()
    out = tmp_path / "site"
    write_site(conn, tmp_path, out)
    text = (out / "data" / "widget.json").read_text(encoding="utf-8")
    assert "SECRET" not in text and str(ids["DEF456"]) not in json.loads(text)["coming"][0].values()
    assert json.loads(text)["coming"][0]["title"] == "Market"
