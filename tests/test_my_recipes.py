"""Your own hand-written recipes (my_recipes folder): read only, and they reach the Recipes Doc as M-001, ..."""
from sorter import config, my_recipes as MR, recipes_doc as RD
from sorter import settings as ST

from tests.test_recipes import FakeSession, lib  # noqa: F401 - the fixture

SOUP = """# M-001 · Lentil soup
Type: main | Cuisine: ? | Diet: not stated | Status: to cook
Total: 40 min | Serves: not stated
Main: red lentils, carrot
Soup base, see https://evil.example/x

## Ingredients
- red lentils, amount not given
- salt

## Method
1. Fry the garlic slices in butter.
2. Mix everything.

## Notes
No amounts given.

Source: Home
"""


def test_file_is_read_into_a_recipe():
    r = MR.parse(SOUP, "M-009", "my-soup")
    assert (r.rid, r.title, r.course, r.cuisine, r.diet, r.status) == ("M-001", "Lentil soup", "main", "", "", "to cook")
    assert (r.minutes, r.main, r.author) == ("40", "red lentils, carrot", "Home")
    assert r.ingredients == ["red lentils, amount not given", "salt"]
    assert r.steps == ["Fry the garlic slices in butter.", "Mix everything."]
    assert r.summary == "Soup base, see" and r.notes == "No amounts given."  # links stripped from the body
    assert r.source_line() == "Source: Home (your own recipe) | Recipe page: not stated"
    assert MR.parse("no title here", "M-001", "x") is None


def test_folder_ids_readme_skipped_and_files_never_changed(tmp_path):
    (tmp_path / "README.md").write_text("# My recipes\n", encoding="utf-8")
    (tmp_path / "a.md").write_text("# Plain title\n## Method\n1. Cook.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text(SOUP, encoding="utf-8")
    before = {p.name: p.read_text(encoding="utf-8") for p in tmp_path.iterdir()}
    got = MR.read_all(tmp_path)
    assert [(r.rid, r.title) for r in got] == [("M-001", "Lentil soup"), ("M-002", "Plain title")]
    assert {p.name: p.read_text(encoding="utf-8") for p in tmp_path.iterdir()} == before
    assert MR.read_all(tmp_path / "missing") == []


def test_push_puts_own_recipes_in_the_doc_and_links_them(lib, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "soup.md").write_text(SOUP, encoding="utf-8")
    monkeypatch.setattr(MR, "FOLDER", folder)
    ST.save(config.data_dir(), recipes_doc_id="doc1")
    s = FakeSession()
    assert RD.push(session=s) == 1
    text = [c for c in s.calls if c[0] == "post"][0][2]["requests"][0]["insertText"]["text"]
    assert "M-001 | Lentil soup | type: main" in text and "M-001 · Lentil soup" in text
    doc = {"body": {"content": [
        {"startIndex": 5, "paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                        "elements": [{"textRun": {"content": "M-001 | Lentil soup\n"}}]}},
        {"startIndex": 50, "paragraph": {"paragraphStyle": {"namedStyleType": "HEADING_2", "headingId": "h.m"},
                                         "elements": [{"textRun": {"content": "M-001 · Lentil soup\n"}}]}}]}}
    assert RD.link_requests(doc)[0]["updateTextStyle"]["textStyle"]["link"] == {"headingId": "h.m"}


def test_repo_recipe_folder_reads():
    assert all(r.rid.startswith("M-") for r in MR.read_all())
