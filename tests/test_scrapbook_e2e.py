"""The scrapbook in a real browser (iPhone 13 size). Skipped when Playwright isn't installed."""
import functools
import http.server
import json
import os
import threading
from datetime import datetime, timezone

import pytest

pw = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")

from sorter import db as D
from sorter import scrapbook as SB
from sorter.cards import save_card
from sorter.publish.site import write_site


def at(day, hour):
    return int(datetime(2026, 12, day, hour - 1, 5, tzinfo=timezone.utc).timestamp())


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("book")
    conn = D.connect(tmp / "library.db")
    boxes = {n: D.create_box(conn, n, t) for n, t in (("Places", "places"), ("Shopping", "shopping"),
                                                      ("Food", "recipes"), ("Private", "places"))}
    D.set_leave_alone(conn, boxes["Private"], True)
    ids = {}

    def post(code, box, photo=True, **fields):
        with conn:
            ids[code] = conn.execute("INSERT INTO posts (shortcode, url, author, imported_at, saved_at) "
                                     "VALUES (?, 'u', 'a', 1, 1)", (code,)).lastrowid
        D.add_to_box(conn, ids[code], boxes[box])
        save_card(conn, ids[code], fields=fields)
        for folder, size in (("thumbs", (320, 400)), ("big", (1080, 1350))) if photo else ():
            (tmp / folder).mkdir(exist_ok=True)
            Image.new("RGB", size, "teal").save(tmp / folder / f"{code}.webp")
    post("ramen", "Places", name="Ramen bar")
    post("nopic", "Places", photo=False, name="<b>No photo</b> place")
    post("eggs", "Food", title="Ramen eggs", ingredients="\n".join(f"{i} eggs" for i in range(1, 31)), steps="Boil\n" + "Peel slowly and with care. " * 60)
    post("lamp", "Shopping", product="Lamp")
    post("secret", "Private", name="Secret")
    for code, d, h in (("ramen", 25, 13), ("nopic", 25, 17), ("eggs", 20, 19)):
        SB.on_status(conn, ids[code], "been", at(d, h))
    out = tmp / "site"
    write_site(conn, tmp, out)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/", ids
    srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    exe = "/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe)
        yield p, b
        b.close()


@pytest.fixture
def page(browser):
    p, b = browser
    ctx = b.new_context(**p.devices["iPhone 13"], service_workers="block")
    pg = ctx.new_page()
    pg.set_default_timeout(8000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    assert errors == []
    ctx.close()


def taps(page):
    return [t["v"] for t in json.loads(page.evaluate("localStorage.getItem('phone-taps') || '[]'")) if t["k"] == "scrap"]


def fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_opens_on_the_newest_page_and_turns(site, page):
    url, _ = site
    page.goto(url)
    page.get_by_role("link", name="Scrapbook").click()
    page.locator("h1.date", has_text="Fri 25 Dec").wait_for()
    assert page.locator(".scrap").count() == 2 and fits(page)
    page.locator(".label", has_text="<b>No photo</b> place").wait_for()  # a paper label, as plain text
    page.get_by_role("link", name="Older page, 20 Dec").click()
    page.locator("h1.date", has_text="Sun 20 Dec").wait_for()
    assert page.locator(".squared .ln").count() == 6 + 2 + 1 and fits(page)  # 30 ingredients: the start, and "the rest"
    assert page.locator(".squared").bounding_box()["height"] < 664  # one very long step doesn't fill screens
    page.evaluate("""() => { const n = document.querySelector('.book'); const t = (x) => new Touch({ identifier: 1, target: n, clientX: x, clientY: 300 });
      n.dispatchEvent(new TouchEvent('touchstart', { touches: [t(300)], changedTouches: [t(300)] }));
      n.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t(100)] })); }""")
    page.locator("h1.date", has_text="Fri 25 Dec").wait_for()


def test_sticker_line_day_and_taking_out(site, page):
    url, _ = site
    page.goto(url + "#/scrapbook")
    page.locator(".scrap", has_text="Ramen bar").click()
    page.get_by_role("button", name="Heart").click()
    page.get_by_label("Your line").fill("best broth")
    page.get_by_role("button", name="Done").click()
    page.locator(".scrap .pen", has_text="best broth").wait_for()
    assert page.locator(".scrap .sticker.on").count() == 1 and taps(page) == ["st:heart", "ln:best broth"]
    page.locator(".scrap", has_text="Ramen bar").click()
    page.wait_for_timeout(350)  # the sheet has slid in
    b = page.get_by_role("button", name="Done").bounding_box()
    page.mouse.click(b["x"] + 20, b["y"] + b["height"] + 8)  # just beside a button: the sheet stays open
    page.get_by_label("Day", exact=True).fill("2026-12-20")
    page.get_by_role("button", name="Done").click()
    page.locator("h1.date", has_text="Sun 20 Dec").wait_for()
    moved = page.locator(".scrap", has_text="best broth")
    assert moved.locator(".wh").inner_text() == "been"  # no time on a day you set by hand
    moved.click()
    page.get_by_role("button", name="Take it out").click()
    page.get_by_role("button", name="Tap again to take out").click()
    moved.wait_for(state="detached")
    assert taps(page)[-1] == "out"


def test_stamps_then_rough_cut_then_whole(site, page):
    url, _ = site
    page.goto(url + "#/scrapbook")

    def cutter():
        page.locator(".scrap", has_text="Ramen bar").click()
        page.get_by_role("button", name="Cut the photo").click()
        page.locator(".cbar .btn:enabled").wait_for() if page.locator(".cseg [data-m=rough][aria-pressed=true]").count() == 0 else None
    cutter()
    page.get_by_role("button", name="Stamp", exact=True).click()
    page.get_by_role("button", name="Zoom in").click()
    page.get_by_role("button", name="Cut this stamp and one more").click()
    box = page.locator(".stage").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(cx, cy)
    page.mouse.down()
    page.mouse.move(cx + 40, cy + 30, steps=4)
    page.mouse.up()
    page.get_by_role("button", name="Cut and tape it in").click()
    page.locator(".stamps.n2 .stamp").first.wait_for()
    v = taps(page)
    assert [x[:7] for x in v] == ["c1:1250", "c2:1250"] and v[0][3:] != v[1][3:] and fits(page)
    assert all(SB._cut(x[:2], x[3:]) for x in v)  # what the phone sends is what the PC takes
    cutter()
    page.get_by_role("button", name="Rough cut").click()
    page.wait_for_timeout(100)
    box = page.locator(".stage").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(cx - 70, cy - 70)
    page.mouse.down()
    for x, y in ((70, -60), (80, 60), (0, 85), (-75, 60)):
        page.mouse.move(cx + x, cy + y, steps=12)
    page.mouse.up()
    page.get_by_role("button", name="Cut and tape it in").click()
    page.locator(".roughcut .rough").wait_for()
    v = taps(page)[-1]
    assert v.startswith("cr:1250:") and len(v) <= 200 and SB._cut("cr", v[3:])
    cutter()
    page.get_by_role("button", name="Whole photo").click()
    page.get_by_role("button", name="Tape it in").click()
    page.locator(".scrap", has_text="Ramen bar").locator(".print").wait_for()
    assert taps(page)[-1] == "cw"


def test_tape_it_in_from_a_card_but_never_from_a_leave_alone_box(site, page):
    url, ids = site
    page.goto(url + f"#/card/{ids['lamp']}")
    page.get_by_role("button", name="Tape it in").click()
    page.get_by_role("button", name="Done").click()
    page.get_by_role("link", name="In your scrapbook").click()
    page.locator(".scrap", has_text="Lamp").locator(".wh", has_text="wishlist").wait_for()
    page.goto(url + f"#/card/{ids['secret']}")
    page.locator("h1", has_text="Secret").wait_for()
    assert page.get_by_role("button", name="Tape it in").count() == 0
    page.get_by_role("button", name="been").click()
    assert page.get_by_role("link", name="In your scrapbook").count() == 0


def test_an_empty_scrapbook_says_how_to_fill_it(site, page):
    url, _ = site
    page.route("**/data/scrapbook.json", lambda r: r.fulfill(json={"scraps": [], "out": [], "never": []}))
    page.goto(url + "#/scrapbook")
    page.get_by_text("Nothing in here yet.").wait_for()
    assert page.locator(".example", has_text="Example").count() == 1 and fits(page)


def test_works_without_signal_after_one_visit(site, browser):
    url, _ = site
    p, b = browser
    ctx = b.new_context(**p.devices["iPhone 13"])
    pg = ctx.new_page()
    pg.goto(url + "#/scrapbook")
    pg.evaluate("navigator.serviceWorker.ready.then(() => true)")
    pg.reload()
    pg.locator(".scrap .print img").first.wait_for()
    pg.wait_for_function("caches.open('saves-big').then(c => c.keys()).then(k => k.length > 0)")
    ctx.set_offline(True)
    pg.reload()
    pg.locator(".scrap", has_text="Ramen bar").wait_for()
    pg.wait_for_function("(() => { const i = document.querySelector('.print img'); return i && i.naturalWidth === 1080; })()")
    ctx.close()
