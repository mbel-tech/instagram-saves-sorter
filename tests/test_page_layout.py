"""How the pages are laid out: posts before box settings, names on the cards, one Save for every setting."""
import re

from fastapi.testclient import TestClient

from sorter import db as D
from sorter import settings as ST
from sorter.web import create_app
from tests.test_piece1_needs_a_look import post, setup


def web(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn, places, films, inspo = setup(tmp_path)
    return TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765"), conn, places, films, inspo


def test_a_card_is_named_after_the_thing_with_the_account_below(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "a", places, fields={"name": "Bar <Basso>", "city": "Milan"})
    page = c.get(f"/collections/{places}").text
    assert f'<a href="/posts/{pid}">Bar &lt;Basso&gt;</a>' in page and "me · " in page
    assert "<h1>Bar &lt;Basso&gt;</h1>" in c.get(f"/posts/{pid}").text


def test_box_settings_are_folded_and_say_what_is_on(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    post(conn, "a", places)
    post(conn, "b", inspo, done=False)
    page = c.get(f"/collections/{places}").text
    summary = r'<details class="box" id="box-settings" data-keep><summary>(.*?)</summary>'
    assert "Left alone" not in re.search(summary, page).group(1)
    folded = page[page.index('id="box-settings"'):page.index("</details>", page.index('id="box-settings"'))]
    for action in ("publish", "leave-alone", "hide", "move", "children", "about", "export.csv"):
        assert f"/collections/{places}/{action}" in folded
    alone = c.get(f"/collections/{inspo}").text
    assert "Left alone" in re.search(summary, alone).group(1)
    assert "export.kml" not in alone  # a left-alone box still offers no pins


def test_a_left_alone_post_gets_no_name_from_the_sorter(tmp_path, monkeypatch):
    c, conn, places, films, inspo = web(tmp_path, monkeypatch)
    pid = post(conn, "b", inspo, done=False)
    assert f'<a href="/posts/{pid}">me</a>' in c.get(f"/collections/{inspo}").text
    assert conn.execute("SELECT COUNT(*) FROM analysis WHERE post_id = ?", (pid,)).fetchone()[0] == 0


def test_every_setting_belongs_to_the_one_save_form(tmp_path, monkeypatch):
    c, *_ = web(tmp_path, monkeypatch)
    page = c.get("/settings").text
    fields = re.findall(r'<input form="save"[^>]* name="(\w+)" value="([^"]*)"', page)
    assert {k for k, _ in fields} == {"backup_dir", "price_input", "price_output", "price_search", "tmdb_api_key",
                                     "tmdb_region", "recipes_dir", "igdb_client_id", "igdb_client_secret",
                                     "auto_publish_hours"}
    r = c.post("/settings/save", data={**dict(fields), "auto_publish_hours": "6"}, follow_redirects=False)
    assert r.status_code == 303 and ST.load(tmp_path)["auto_publish_hours"] == 6
