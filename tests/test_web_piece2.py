import csv
import io
import json

from sorter import db as D
from sorter.cards import get_card, save_card
from tests.test_web import client_with


def setup(tmp_path, export_data):
    c, dbp = client_with(tmp_path, export_data)
    conn = D.connect(dbp)
    ids = {x["name"]: x["id"] for x in D.list_collections(conn)}
    pid = conn.execute("SELECT id FROM posts WHERE shortcode='DEF456'").fetchone()[0]
    return c, conn, ids, pid


def test_post_page_and_save_card(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    r = c.get(f"/posts/{pid}")
    assert r.status_code == 200 and "Opening hours" in r.text
    r = c.post(f"/posts/{pid}/card", data={"summary": "Cosy", "notes": "n", "tags": "coffee",
                                           "f_city": "Bergen", "f_name": "Lulu"}, follow_redirects=False)
    assert r.status_code == 303
    card = get_card(conn, pid)
    assert card["summary"] == "Cosy" and card["fields"]["city"] == "Bergen"
    assert c.get("/posts/99999").status_code == 404


def test_create_subbox_shows_in_sidebar(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    r = c.post(f"/collections/{ids['Cafés']}/children", data={"name": "Bergen"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Bergen" in c.get("/").text
    assert c.post(f"/collections/{ids['Cafés']}/children", data={"name": "  "}).status_code == 400


def test_add_post_to_subbox_and_remove(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    sub = D.create_subbox(conn, ids["Cafés"], "Bergen")
    r = c.post(f"/posts/{pid}/boxes", data={"collection_id": sub, "action": "add"}, follow_redirects=False)
    assert r.status_code == 303 and sub in [b["id"] for b in D.boxes_for_post(conn, pid)]
    c.post(f"/posts/{pid}/boxes", data={"collection_id": sub, "action": "remove"})
    assert sub not in [b["id"] for b in D.boxes_for_post(conn, pid)]
    c.post(f"/posts/{pid}/boxes", data={"collection_id": ids["Cafés"], "action": "remove"})
    assert ids["Cafés"] not in [b["id"] for b in D.boxes_for_post(conn, pid)]  # hidden there, not on Instagram


def test_auto_groups_on_collection_page(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    save_card(conn, pid, fields={"city": "Bergen", "country": "Norway"})
    r = c.get(f"/collections/{ids['Cafés']}")
    assert "Bergen (1)" in r.text and "Norway (1)" in r.text
    r = c.get(f"/collections/{ids['Cafés']}?group=city&value=Oslo")
    assert "cafe_lulu" not in r.text


def test_search_page(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    save_card(conn, pid, notes="<b>brunch</b>")
    r = c.get("/search?q=brunch")
    assert "cafe_lulu" in r.text and "<b>brunch</b>" not in r.text
    assert c.get('/search?q=%22*%3A').status_code == 200


def test_csv_export(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    save_card(conn, pid, notes='a,"b"\nc', fields={"name": "Café Lulu"})
    r = c.get(f"/collections/{ids['Cafés']}/export.csv")
    assert r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0]["notes"] == 'a,"b"\nc' and rows[0]["name"] == "Café Lulu"


def test_places_json_and_map(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    sub = D.create_subbox(conn, ids["Cafés"], "Bergen")
    D.add_to_box(conn, pid, sub)
    save_card(conn, pid, summary="Cosy", fields={"name": "Lulu", "lat": "60.39", "lon": "5.32", "city": "Bergen"})
    data = c.get(f"/collections/{ids['Cafés']}/places.json").json()
    assert data == [{"id": pid, "name": "Lulu", "lat": 60.39, "lon": 5.32, "city": "Bergen",
                     "summary": "Cosy", "author": "cafe_lulu", "url": "https://www.instagram.com/p/DEF456/"}]
    assert c.get(f"/collections/{sub}/places.json").json()[0]["id"] == pid
    r = c.get(f"/collections/{ids['Cafés']}/map")
    assert r.status_code == 200 and "leaflet" in r.text.lower()


def test_geocode(tmp_path, export_data, monkeypatch):
    import sorter.geocode as G
    c, conn, ids, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"name": "Lulu", "city": "Bergen"})
    monkeypatch.setattr(G, "_fetch", lambda q: [{"lat": "60.1", "lon": "5.2"}])
    r = c.post(f"/posts/{pid}/geocode", follow_redirects=False)
    assert r.status_code == 303
    f = get_card(conn, pid)["fields"]
    assert (f["lat"], f["lon"]) == ("60.1", "5.2")


def test_new_routes_refuse_cross_origin(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    r = c.post(f"/posts/{pid}/card", data={"summary": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


# --- review fixes ---
def test_group_counts_are_distinct_posts(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    sub = D.create_subbox(conn, ids["Cafés"], "Norway")
    D.add_to_box(conn, pid, sub)
    save_card(conn, pid, fields={"city": "Bergen"})
    assert "Bergen (1)" in c.get(f"/collections/{ids['Cafés']}").text


def test_group_filter_with_comma_value(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.set_collection_type(conn, ids["Cafés"], "places")
    save_card(conn, pid, fields={"city": "Washington, D.C."})
    r = c.get(f"/collections/{ids['Cafés']}", params={"group": "city", "value": "Washington, D.C."})
    assert "cafe_lulu" in r.text


def test_null_and_other_port_origin_refused(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    for o in ["null", "http://localhost:3000"]:
        r = c.post(f"/posts/{pid}/card", data={"summary": "x"}, headers={"origin": o})
        assert r.status_code == 403, o


def test_csv_formula_cells_neutralised(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    save_card(conn, pid, notes="=HYPERLINK(1)", summary="+1", tags="@x")
    rows = list(csv.DictReader(io.StringIO(c.get(f"/collections/{ids['Cafés']}/export.csv").content.decode("utf-8-sig"))))
    assert rows[0]["notes"] == "'=HYPERLINK(1)" and rows[0]["summary"] == "'+1" and rows[0]["tags"] == "'@x"


def test_add_picker_offers_every_box_but_left_alone_ones(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    sub = D.create_subbox(conn, ids["Cafés"], "Bergen")
    D.set_leave_alone(conn, ids["Workouts"], True)
    r = c.get(f"/posts/{pid}")
    assert f'<option value="{sub}">' in r.text and f'<option value="{ids["Workouts"]}">' not in r.text


def test_subbox_inherits_type_dynamically(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    sub = D.create_subbox(conn, ids["Cafés"], "Bergen")
    D.set_collection_type(conn, ids["Cafés"], "places")
    D.add_to_box(conn, pid, sub)
    assert "Open the map" in c.get(f"/collections/{sub}").text


def test_mixed_type_post_shows_both_field_sets(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)  # DEF456 is in Workouts and Cafés
    D.set_collection_type(conn, ids["Cafés"], "places")
    D.set_collection_type(conn, ids["Workouts"], "workouts")
    r = c.get(f"/posts/{pid}")
    assert "Opening hours" in r.text and "Body part" in r.text


def test_duplicate_subbox_error_is_a_page(tmp_path, export_data):
    c, conn, ids, pid = setup(tmp_path, export_data)
    D.create_subbox(conn, ids["Cafés"], "Bergen")
    r = c.post(f"/collections/{ids['Cafés']}/children", data={"name": "Bergen"})
    assert r.status_code == 400 and "<html" in r.text and "already" in r.text
