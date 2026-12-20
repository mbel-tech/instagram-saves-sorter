from sorter import db as D, dupes
from sorter.cards import get_card, save_card, search
from sorter.importer import import_export


def lib(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    return conn, ids


def test_keys():
    assert dupes.keys_for({"name": "Café Lulu", "city": "Lisboa "}, {"places"}) == {"place:cafelulu"}
    assert dupes.keys_for({"artist": "@InkBy.Mia"}, {"tattoo_artists"}) == {"artist:inkbymia"}
    assert dupes.keys_for({"title": "Dune", "year": "2021"}, {"films_tv"}) == {"title:films_tv:dune"}
    assert dupes.keys_for({"url": "https://www.Example.com/a/?utm_source=x&id=2"}, {"resources"}) == \
        {"link:example.com/a?id=2"}
    assert dupes.keys_for({"exercise": "squat"}, {"workouts"}) == set()


def test_find_merge_unmerge(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    a, b, c = ids["ABC123"], ids["DEF456"], ids["GHI789"]
    for pid in (a, c):
        save_card(conn, pid, fields={"name": "Café Lulu", "city": "Lisbon"})
    conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (a,))
    conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'places')", (c,))
    conn.commit()
    groups = dupes.find_duplicates(conn)
    assert [g["ids"] for g in groups] == [sorted([a, c])] and "Lulu" in groups[0]["reason"]
    assert dupes.matches_for(conn, c) == [a]
    save_card(conn, c, fields={"name": "Café Lulu", "city": "Lisbon", "opening_hours": "8-16"}, tags="coffee")
    conn.execute("INSERT INTO events (post_id, title, kind, start_date) VALUES (?, 'Market', 'market', '2027-01-02')", (c,))
    conn.commit()
    workouts = [x["id"] for x in D.list_collections(conn) if x["name"] == "Workouts"][0]
    before = len(D.list_posts(conn, workouts))
    dupes.merge(conn, keep=a, other=c)
    assert get_card(conn, a)["fields"]["opening_hours"] == "8-16" and "coffee" in get_card(conn, a)["tags"]
    assert conn.execute("SELECT post_id FROM events").fetchone()[0] == a
    assert c not in [p["id"] for p in D.list_posts(conn, None)]  # GHI789 was the inbox post
    assert D.inbox_count(conn) == 0 and len(D.list_posts(conn, workouts)) == before
    assert c not in [p["id"] for p in search(conn, "Lulu")]
    assert dupes.find_duplicates(conn) == [] and dupes.merged_into(conn, c) == a
    dupes.unmerge(conn, c)
    assert dupes.merged_into(conn, c) is None and D.inbox_count(conn) == 1


def test_merge_guards_and_dismiss(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    a, b, c = ids["ABC123"], ids["DEF456"], ids["GHI789"]
    for pid in (a, b, c):
        save_card(conn, pid, fields={"artist": "mia"})
        conn.execute("INSERT INTO analysis (post_id, status, suggested_type) VALUES (?, 'done', 'tattoo_artists')", (pid,))
    conn.commit()
    import pytest
    with pytest.raises(ValueError):
        dupes.merge(conn, keep=a, other=a)
    dupes.merge(conn, keep=b, other=c)
    with pytest.raises(ValueError):
        dupes.merge(conn, keep=c, other=a)  # c is already merged away
    dupes.merge(conn, keep=a, other=b)  # chains re-point: c now merges into a
    assert dupes.merged_into(conn, c) == a
    dupes.unmerge(conn, b)
    dupes.dismiss(conn, a, b)
    assert dupes.find_duplicates(conn) == [] and dupes.matches_for(conn, b) == []


def test_cache_sees_writes_from_another_connection(tmp_path, export_data):
    conn, ids = lib(tmp_path, export_data)
    assert dupes.find_duplicates(conn) == []
    other = D.connect(tmp_path / "lib.db")
    for pid in (ids["ABC123"], ids["GHI789"]):
        save_card(other, pid, fields={"url": "https://example.com/x"})
    assert len(dupes.find_duplicates(conn)) == 1


def test_looser_keys_for_common_cases():
    assert dupes.keys_for({"title": "Dune", "year": "2021"}, {"films_tv"}) == \
        dupes.keys_for({"title": "Dune"}, {"films_tv"})
    assert dupes.keys_for({"name": "Lulu"}, {"places"}) == {"place:lulu"}
    assert dupes.keys_for({"product": "lipstick"}, {"shopping"}) == set()
    assert dupes.keys_for({"product": "lipstick", "shop": "Boots"}, {"shopping"}) == {"product:boots|lipstick"}
