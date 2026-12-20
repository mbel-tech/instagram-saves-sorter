import pytest

from sorter import db as D
from sorter.cards import get_card, save_card
from sorter.types import TYPES
from tests.test_web import client_with


def setup(tmp_path, export_data):
    c, dbp = client_with(tmp_path, export_data)
    conn = D.connect(dbp)
    ids = {x["name"]: x["id"] for x in D.list_collections(conn)}
    D.set_collection_type(conn, ids["Cafés"], "resources")
    pid = conn.execute("SELECT id FROM posts WHERE shortcode='DEF456'").fetchone()[0]
    return c, conn, ids["Cafés"], pid


def test_resource_fields_and_groups():
    t = TYPES["resources"]
    assert [f.key for f in t.fields] == ["title", "kind", "url", "topic", "cost", "status"]
    assert t.group_by == ["topic", "kind", "status"]


def test_reading_list_page(tmp_path, export_data):
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"title": "Learn D3", "url": "https://d3js.org/", "topic": "dataviz",
                                 "kind": "website", "status": "to try"})
    r = c.get(f"/collections/{box}/reading")
    assert r.status_code == 200
    assert 'href="https://d3js.org/"' in r.text and "Learn D3" in r.text and "dataviz" in r.text
    assert "Open the reading list" in c.get(f"/collections/{box}").text


def test_reading_list_hides_unsafe_links(tmp_path, export_data):
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"title": "Bad", "url": "javascript:alert(1)"})
    r = c.get(f"/collections/{box}/reading")
    assert 'href="javascript:' not in r.text


def test_reading_list_filters(tmp_path, export_data):
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"title": "Learn D3", "status": "done", "topic": "dataviz"})
    assert "Learn D3" not in c.get(f"/collections/{box}/reading?group=status&value=to+try").text
    assert "Learn D3" in c.get(f"/collections/{box}/reading?group=status&value=done").text


def test_set_status_inline(tmp_path, export_data):
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"title": "X"})
    r = c.post(f"/posts/{pid}/status", data={"status": "tried"}, follow_redirects=False)
    assert r.status_code == 303 and get_card(conn, pid)["fields"]["status"] == "tried"
    assert get_card(conn, pid)["fields"]["title"] == "X"
    assert c.post(f"/posts/{pid}/status", data={"status": "nonsense"}).status_code == 400


def test_fetch_title(tmp_path, export_data, monkeypatch):
    import sorter.linkinfo as L
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, fields={"url": "https://d3js.org/"})
    monkeypatch.setattr(L, "_fetch_once", lambda u, d: (200, {"content-type": "text/html; charset=utf-8"},
                        b'<html><head><title> D3 &amp; you </title>'
                        b'<meta property="og:description" content="Charts &quot;fast&quot;"></head></html>'))
    r = c.post(f"/posts/{pid}/fetch-link", follow_redirects=False)
    assert r.status_code == 303
    card = get_card(conn, pid)
    assert card["fields"]["title"] == "D3 & you"
    assert card["summary"] == 'Charts "fast"'


def test_fetch_keeps_existing_title(tmp_path, export_data, monkeypatch):
    import sorter.linkinfo as L
    c, conn, box, pid = setup(tmp_path, export_data)
    save_card(conn, pid, summary="mine", fields={"url": "https://x.org/", "title": "My title"})
    monkeypatch.setattr(L, "_fetch_once", lambda u, d: (200, {"content-type": "text/html"}, b"<title>Theirs</title>"))
    c.post(f"/posts/{pid}/fetch-link")
    card = get_card(conn, pid)
    assert card["fields"]["title"] == "My title" and card["summary"] == "mine"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1:8765/", "http://localhost/",
                                 "http://192.168.1.1/", "http://169.254.169.254/latest", "ftp://x.org/"])
def test_link_info_refuses_unsafe_urls(url):
    from sorter.linkinfo import link_info
    with pytest.raises(ValueError):
        link_info(url)


# --- review fixes ---
import time


def test_hostile_html_is_fast():
    from sorter.linkinfo import parse_head
    t = time.monotonic()
    parse_head(("<meta " * 200_000 + "<title>" * 50_000).encode())
    assert time.monotonic() - t < 2


def test_parse_head_ignores_svg_title_and_prefers_og():
    from sorter.linkinfo import parse_head
    doc = b'<html><head><meta content="OG T" property="og:title"><meta name="description" content="D &amp; E"></head><body><svg><title>x</title></svg></body>'
    assert parse_head(doc) == {"title": "OG T", "description": "D & E"}
    assert parse_head(b"<title>  Plain\n title </title>")["title"] == "Plain title"


@pytest.mark.parametrize("url", ["http://x.org:22/", "http://[64:ff9b::7f00:1]/", "http://[::1]/"])
def test_more_unsafe_urls(url):
    from sorter.linkinfo import link_info
    with pytest.raises(ValueError):
        link_info(url)


def test_redirects_rechecked_and_limited(monkeypatch):
    import sorter.linkinfo as L
    calls = []

    def fake(url, deadline):
        calls.append(url)
        return 302, {"location": "/again"}, b""
    monkeypatch.setattr(L, "_fetch_once", fake)
    with pytest.raises(ValueError, match="redirects"):
        L.link_info("https://example.org/start")
    assert len(calls) == L.MAX_REDIRECTS + 1

    def to_private(url, deadline):
        if "example" in url:
            return 301, {"location": "http://127.0.0.1/admin"}, b""
        L._resolve_public_real("127.0.0.1", 80)  # what the real fetch does first
        raise AssertionError("should not fetch the private address")
    monkeypatch.setattr(L, "_fetch_once", to_private)
    with pytest.raises(ValueError):
        L.link_info("https://example.org/")


def test_non_html_skipped_and_bad_charset(monkeypatch):
    import sorter.linkinfo as L
    monkeypatch.setattr(L, "_fetch_once", lambda u, d: (200, {"content-type": "application/pdf"}, b"%PDF"))
    with pytest.raises(ValueError, match="not a web page"):
        L.link_info("https://example.org/x.pdf")
    monkeypatch.setattr(L, "_fetch_once", lambda u, d: (200, {"content-type": "text/html; charset=bogus"}, b"<title>Hi</title>"))
    assert L.link_info("https://example.org/")["title"] == "Hi"


def test_url_with_space_and_accent_is_encoded(monkeypatch):
    import sorter.linkinfo as L
    seen = []
    monkeypatch.setattr(L, "_fetch_once", lambda u, d: (seen.append(u), (200, {"content-type": "text/html"}, b"<title>t</title>"))[1])
    L.link_info("https://example.org/a b/café?q=é")
    assert seen == ["https://example.org/a%20b/caf%C3%A9?q=%C3%A9"]


def test_status_only_for_resources(tmp_path, export_data):
    c, conn, box, pid = setup(tmp_path, export_data)
    other = conn.execute("SELECT id FROM posts WHERE shortcode='GHI789'").fetchone()[0]  # in no box
    assert c.post(f"/posts/{other}/status", data={"status": "tried"}).status_code == 400
