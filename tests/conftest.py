import json
from pathlib import Path

import pytest

from sorter.export_parser import ExportData, parse_collections, parse_saved_posts

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def export_data():
    posts = parse_saved_posts(json.loads((FIX / "saved_posts.json").read_text(encoding="utf-8")))
    cols = parse_collections(json.loads((FIX / "saved_collections.json").read_text(encoding="utf-8")))
    return ExportData(posts, cols)


import os
os.environ.setdefault("SORTER_AUTO_UNDERSTAND", "0")  # tests never start real downloads by themselves
os.environ.setdefault("SORTER_INSTAGRAM_LOGIN", "1")  # off for real users until they turn it on; tests use fakes
os.environ.setdefault("SORTER_CHECK_PLACES", "0")  # tests never look places up online by themselves
os.environ.setdefault("SORTER_AUTO_PUBLISH", "0")  # tests never upload to Cloudflare by themselves


@pytest.fixture(autouse=True)
def _no_clip_download(monkeypatch):
    """Tests never load or download the CLIP model, even on a PC with the vision extra."""
    monkeypatch.setattr("sorter.pictures.clip_scorer", lambda: None)


@pytest.fixture(autouse=True)
def _own_pace_file(monkeypatch, tmp_path):
    """Each test counts Instagram requests and push-back stops in its own file, never the real library's."""
    monkeypatch.setenv("SORTER_PACE_FILE", str(tmp_path / "instagram-pace.json"))


@pytest.fixture(autouse=True)
def _no_films_of_your_own(monkeypatch, tmp_path):
    """The repo's own my_films.json never adds films to a test library."""
    monkeypatch.setattr("sorter.my_films.FILE", tmp_path / "no-films.json")

os.environ.setdefault("SORTER_BOX_SETUP", str(FIX / "box_setup.json"))  # a full example setup for the tests
