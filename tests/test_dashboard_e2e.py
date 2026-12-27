"""Phone dashboard in a real browser (iPhone 13 size). Skipped when Playwright isn't installed."""
import functools
import http.server
import os
import threading
from datetime import date, timedelta

import pytest

pw = pytest.importorskip("playwright.sync_api")

from sorter import db as D
from sorter.cards import save_card
from sorter.importer import import_export
from sorter.publish.site import write_site


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    from tests.conftest import FIX
    import json
    from sorter.export_parser import ExportData, parse_collections, parse_saved_posts
    tmp = tmp_path_factory.mktemp("dash")
    data = ExportData(parse_saved_posts(json.loads((FIX / "saved_posts.json").read_text(encoding="utf-8"))),
                      parse_collections(json.loads((FIX / "saved_collections.json").read_text(encoding="utf-8"))))
    conn = D.connect(tmp / "lib.db")
    import_export(conn, data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    places = D.create_box(conn, "Places", "places")
    norway = D.create_subbox(conn, places, "Norway")
    bergen = D.create_subbox(conn, norway, "Bergen")
    D.add_to_box(conn, ids["DEF456"], bergen)
    save_card(conn, ids["DEF456"], fields={"name": "Café Løv", "country": "Norway", "city": "Bergen",
                                           "lat": "60.39", "lon": "5.32"},
              notes="<img src=x onerror=alert(1)>", summary="Cosy café")
    pal = D.create_box(conn, "Palettes", "palettes")
    D.add_to_box(conn, ids["GHI789"], pal)
    save_card(conn, ids["GHI789"], fields={"name": "Forest", "colors": "#2f5d50, #c2562f, nope"})
    past = (date.today() - timedelta(days=3)).isoformat()
    soon = (date.today() + timedelta(days=4)).isoformat()
    conn.execute("INSERT INTO events (post_id, title, kind, city, start_date) VALUES (?, 'Old market', 'market', 'Oslo', ?)",
                 (ids["DEF456"], past))
    conn.execute("INSERT INTO events (post_id, title, kind, city, start_date) VALUES (?, 'Xmas market', 'market', 'Bergen', ?)",
                 (ids["DEF456"], soon))
    tat = D.create_box(conn, "Tattoo", "tattoo_artists")
    D.add_to_box(conn, ids["ABC123"], tat)
    save_card(conn, ids["ABC123"], fields={"artist": "Mia Ink", "city": "Oslo", "lat": "59.91", "lon": "10.75"},
              tags="fine line, oslo")
    save_card(conn, ids["DEF456"], tags="coffee, oslo")
    conn.execute("INSERT INTO events (post_id, title, kind, city, start_date, end_date, lat, lon) "
                 "VALUES (?, 'Mia guest spot', 'guest_spot', 'Trondheim', ?, ?, 63.43, 10.39)",
                 (ids["ABC123"], soon, (date.today() + timedelta(days=6)).isoformat()))
    from sorter import vision as V
    import numpy as np
    V.ensure_table(conn)
    for sc, v in {"DEF456": [1, 0], "ABC123": [0.95, 0.31], "GHI789": [0, 1]}.items():
        u = (np.array(v) / np.linalg.norm(v)).astype(np.float32)
        conn.execute("INSERT INTO vectors (post_id, dim, vec, model, updated_at) VALUES (?, 2, ?, ?, 1)",
                     (ids[sc], u.tobytes(), V.IMAGE_MODEL))
    conn.commit()
    out = tmp / "site"
    write_site(conn, tmp, out)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/", ids
    srv.shutdown()


@pytest.fixture(scope="module")
def pw_browser():
    exe = "/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=exe)
        yield p, browser
        browser.close()


@pytest.fixture(scope="module")
def page(site, pw_browser):
    p, browser = pw_browser
    ctx = browser.new_context(**p.devices["iPhone 13"])
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("dialog", lambda d: (errors.append("dialog:" + d.message), d.dismiss()))
    pg.errors = errors
    yield pg
    ctx.close()


def test_home_and_drilldown(site, page):
    url, ids = site
    page.goto(url)
    page.get_by_text("Updated").wait_for()
    assert page.locator(".tile", has_text="Places").inner_text().split()[-1] == "1"
    assert page.get_by_role("link", name="Coming up").inner_text().split()[-1] == "2"  # not the past market
    assert page.get_by_text("Old market").count() == 0
    page.locator(".tile", has_text="Places").click()
    page.locator(".chip.box", has_text="Norway").wait_for()
    page.locator(".chip", has_text="Norway").last.click()
    page.locator(".chip", has_text="Bergen").wait_for()
    page.locator(".row", has_text="Café Løv").click()
    link = page.get_by_role("link", name="Open in Instagram")
    link.wait_for()
    assert link.get_attribute("href") == "https://www.instagram.com/p/DEF456/"
    assert page.get_by_text("<img src=x onerror=alert(1)>").count() == 1
    assert page.get_by_role("link", name="Open in Maps").count() == 1
    assert page.get_by_role("button", name="Add to calendar").count() == 2
    assert page.errors == []


def test_search_and_palette(site, page):
    url, ids = site
    page.goto(url + "#/search?q=cafe")
    page.locator(".row", has_text="Café Løv").wait_for()
    page.goto(url + f"#/card/{ids['GHI789']}")
    page.locator(".hero .sw").first.wait_for()
    assert page.locator(".hero .sw").count() == 2
    assert page.locator('[aria-label="#2f5d50"]').count() == 1
    page.goto(url + "#/coming-up")
    page.get_by_text("Xmas market").wait_for()
    assert page.get_by_text("Old market").count() == 0
    page.screenshot(path=str(os.environ.get("DASH_SHOTS", "/tmp")) + "/coming-up.png")
    assert page.errors == []


def test_dark_and_light_mode(site, page):
    url, _ = site
    bg = {}
    for scheme in ("dark", "light"):
        page.emulate_media(color_scheme=scheme)
        page.goto(url)
        page.get_by_text("Updated").wait_for()
        bg[scheme] = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert bg == {"dark": "rgb(0, 0, 0)", "light": "rgb(242, 242, 247)"}


def test_maps(site, page):
    url, ids = site
    places = None
    page.goto(url)
    page.get_by_text("Updated").wait_for()
    page.locator(".tile", has_text="Places").click()
    page.locator(".seg").get_by_role("link", name="Map").click()
    page.locator(".leaflet-marker-icon").first.wait_for()
    assert page.locator(".leaflet-marker-icon.pin").count() == 1
    page.locator(".leaflet-marker-icon.pin").first.click()
    page.get_by_role("link", name="Open card").wait_for()
    page.goto(url)
    page.locator(".tile", has_text="Tattoo").click()
    page.locator(".seg").get_by_role("link", name="Map").click()
    page.locator(".leaflet-marker-icon").first.wait_for()
    page.wait_for_timeout(300)
    assert page.locator(".pin-event").count() + page.locator(".marker-cluster").count() >= 1
    assert page.locator(".pin").count() + page.locator(".marker-cluster").count() >= 1
    page.goto(url)
    page.locator(".tile", has_text="Workouts").click()
    page.locator(".row").first.wait_for()
    assert page.locator(".seg").get_by_role("link", name="Map").count() == 0
    assert not page.errors


def test_works_offline_after_one_visit(site, pw_browser):
    url, ids = site
    p, browser = pw_browser
    if True:
        ctx = browser.new_context(**p.devices["iPhone 13"])
        pg = ctx.new_page()
        pg.goto(url)
        pg.get_by_text("Updated").wait_for()
        pg.evaluate("navigator.serviceWorker.ready.then(() => true)")
        pg.goto(url + f"#/card/{ids['DEF456']}")
        pg.get_by_role("link", name="Open in Instagram").wait_for()  # the card, not Home's lists, which name it too
        pg.get_by_text("Cosy café").wait_for()
        pg.reload()  # now controlled by the service worker
        pg.get_by_text("Cosy café").wait_for()
        pg.wait_for_function("caches.keys().then(k => k.includes('saves-thumbs'))")
        ctx.set_offline(True)
        pg.goto(url)
        pg.get_by_text("Updated").wait_for()
        assert pg.locator(".tile", has_text="Places").count() == 1
        pg.goto(url + f"#/card/{ids['DEF456']}")
        pg.reload()
        pg.get_by_text("Cosy café").wait_for()
        ctx.close()


def test_home_screen_bits(site, page):
    url, _ = site
    page.goto(url)
    assert page.locator('link[rel="manifest"]').count() == 1
    assert page.locator('link[rel="apple-touch-icon"]').get_attribute("href") == "icon-180.png"


def test_card_back_from_a_deep_link_stays_on_the_dashboard(site, pw_browser):
    url, ids = site
    p, browser = pw_browser
    ctx = browser.new_context(**p.devices["iPhone 13"])
    pg = ctx.new_page()
    pg.goto("about:blank")
    pg.goto(url + f"#/card/{ids['DEF456']}")
    pg.get_by_text("Cosy café").wait_for()
    pg.locator(".back").first.click()
    pg.wait_for_function("location.hash.startsWith('#/box/')")
    assert pg.url.startswith(url)
    ctx.close()


def test_looks_like_row(site, page):
    url, ids = site
    page.goto(f"{url}#/card/{ids['DEF456']}")
    page.get_by_text("Looks like").wait_for()
    links = page.locator(".alike a")
    assert links.count() == 1 and links.first.get_attribute("href") == f"#/card/{ids['ABC123']}"
    links.first.click()
    page.get_by_role("heading", name="Mia Ink").wait_for()
    page.goto(f"{url}#/card/{ids['GHI789']}")
    page.get_by_role("link", name="Open in Instagram").wait_for()
    assert page.get_by_text("Looks like").count() == 0
    assert page.errors == []


def test_tags_filter(site, page):
    url, ids = site
    page.goto(url)
    page.locator(".chip.tag", has_text="#oslo 2").click()
    page.get_by_role("heading", name="#oslo").wait_for()
    assert page.locator(".row").count() == 2
    page.locator(".chip.tag", has_text="#fine line").click()
    page.get_by_role("heading", name="#fine line").wait_for()
    assert page.locator(".row").count() == 1
    page.locator(".row").first.click()
    page.locator(".chip.tag", has_text="#oslo").wait_for()
    assert page.errors == []
