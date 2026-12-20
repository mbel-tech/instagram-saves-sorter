"""The Repos sub-box: posts about a code repository go into their own Repos box by themselves,
and posts in Leave alone or hidden boxes never do."""
import json

import pytest

from sorter import box_setup as BS, db as D, extract as X
from sorter.bulk import auto_file_after_read
from sorter.importer import import_export


def _lib(tmp_path, export_data, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    ids = {r["shortcode"]: r["id"] for r in conn.execute("SELECT id, shortcode FROM posts")}
    boxes = {b["name"]: b["id"] for b in D.list_collections(conn)}
    return conn, ids, boxes


def _read_as_repo(conn, pid, box="Repos"):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                 "VALUES (?, 'done', 'resources', ?)", (pid, box))
    conn.commit()


def _in_box(conn, pid, cid):
    return conn.execute("SELECT 1 FROM post_collections WHERE post_id = ? AND collection_id = ?",
                        (pid, cid)).fetchone() is not None


def test_repo_setup_has_the_repos_sub_box():
    rule = BS.load_setup()["boxes"]["Repos"]
    assert rule == {"create": True, "type": "resources", "auto_file": True}  # a top box, inside nothing


def test_repos_is_made_once_as_a_top_box(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    setup = {"boxes": {"Repos": BS.load_setup()["boxes"]["Repos"]}}
    assert BS.create_missing(conn, setup) == ["Repos"]
    paths = {b["path"]: b["id"] for b in D.flat_boxes(conn)}
    assert "Repos" in paths and D.get_collection(conn, paths["Repos"])["parent_id"] is None
    assert D.effective_type(conn, paths["Repos"]) == "resources"
    assert BS.create_missing(conn, setup) == []  # never made twice
    assert sum(1 for p in paths if p.endswith("Repos")) == 1


def test_claude_is_told_about_repos():
    assert '"Repos"' in X.SYSTEM and 'kind "repo"' in X.SYSTEM
    assert "kind" in X.FIELD_KEYS and "url" in X.FIELD_KEYS


def _setup_file(tmp_path, monkeypatch):
    f = tmp_path / "setup.json"
    f.write_text(json.dumps({"boxes": {"Repos": BS.load_setup()["boxes"]["Repos"]}}), encoding="utf-8")
    monkeypatch.setenv("SORTER_BOX_SETUP", str(f))


def test_a_repo_post_in_to_sort_is_filed_into_repos(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _setup_file(tmp_path, monkeypatch)
    BS.create_missing(conn, BS.load_setup())
    repos = {b["path"]: b["id"] for b in D.flat_boxes(conn)}["Repos"]
    pid = ids["GHI789"]  # in the To sort inbox
    _read_as_repo(conn, pid)
    assert auto_file_after_read(conn, pid, tmp_path)["id"] == repos
    assert _in_box(conn, pid, repos)


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_leave_alone_and_hidden_posts_never_go_into_repos(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _setup_file(tmp_path, monkeypatch)
    BS.create_missing(conn, BS.load_setup())
    repos = {b["path"]: b["id"] for b in D.flat_boxes(conn)}["Repos"]
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Workouts"])
    pid = ids["ABC123"]  # only in Workouts
    assert pid in D.left_alone_posts(conn)
    _read_as_repo(conn, pid)
    assert auto_file_after_read(conn, pid, tmp_path) is None
    assert BS.refile_suggested(conn) == 0
    assert not _in_box(conn, pid, repos)


def test_a_repos_box_left_alone_takes_nothing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _setup_file(tmp_path, monkeypatch)
    BS.create_missing(conn, BS.load_setup())
    repos = {b["path"]: b["id"] for b in D.flat_boxes(conn)}["Repos"]
    D.set_leave_alone(conn, repos, True)
    pid = ids["GHI789"]
    _read_as_repo(conn, pid)
    assert auto_file_after_read(conn, pid, tmp_path) is None
    assert not _in_box(conn, pid, repos)


# -- backfill: posts read before the Repos box existed ------------------------------------------------
from sorter import repos as RP
from sorter.cards import save_card


def _read(conn, pid, caption="", fields=None, screen_text=None):
    conn.execute("INSERT OR REPLACE INTO analysis (post_id, status, suggested_type, suggested_box) "
                 "VALUES (?, 'done', 'resources', '')", (pid,))
    conn.execute("CREATE TABLE IF NOT EXISTS post_raw (post_id INTEGER PRIMARY KEY, caption TEXT, answer TEXT, "
                 "read_at INTEGER)")
    conn.execute("INSERT OR REPLACE INTO post_raw (post_id, caption, answer, read_at) VALUES (?, ?, '{}', 0)",
                 (pid, caption))
    conn.commit()
    if fields is not None or screen_text is not None:
        save_card(conn, pid, fields=fields, screen_text=screen_text)


def _with_repos(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _setup_file(tmp_path, monkeypatch)
    BS.create_missing(conn, BS.load_setup())
    repos = {b["path"]: b["id"] for b in D.flat_boxes(conn)}["Repos"]
    return conn, ids, boxes, repos


def test_repo_links_found_and_non_repo_pages_ignored():
    assert RP.repo_links("try https://github.com/firassziedan/postshelf now") == ["github.com/firassziedan/postshelf"]
    assert RP.repo_links("huggingface.co/openai/whisper-large-v3.") == ["huggingface.co/openai/whisper-large-v3"]
    assert RP.repo_links("gitlab.com/a/b and www.GitHub.com/c/d") == ["gitlab.com/a/b", "github.com/c/d"]
    assert RP.repo_links("see github.com/features/copilot or github.com") == []
    assert RP.repo_links("instagram.com/p/ABC/ nothing here") == []


def test_backfill_files_old_repo_posts_from_caption_fields_or_screen(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], caption="Link in bio: github.com/someone/cool-tool")  # To sort
    _read(conn, ids["DEF456"], fields={"title": "A tool", "kind": "repo"})  # also in Cafés
    _read(conn, ids["ABC123"], caption="just a workout")  # not a repo
    assert RP.backfill(conn) == 2
    assert _in_box(conn, ids["GHI789"], repos) and _in_box(conn, ids["DEF456"], repos)
    assert not _in_box(conn, ids["ABC123"], repos)
    assert _in_box(conn, ids["DEF456"], boxes["Cafés"])  # stays where it was too
    assert RP.backfill(conn) == 0  # running again adds nothing


def test_backfill_reads_screen_text_and_url_field(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], screen_text="codeberg.org/forgejo/forgejo")
    assert RP.backfill(conn) == 1


def test_backfill_never_puts_back_a_post_you_took_out(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    pid = ids["GHI789"]
    _read(conn, pid, caption="github.com/a/b")
    conn.execute("INSERT INTO hidden_memberships (post_id, collection_id, hidden_at) VALUES (?, ?, 0)", (pid, repos))
    conn.commit()
    assert RP.backfill(conn) == 0 and not _in_box(conn, pid, repos)


def test_backfill_is_undoable_as_auto_filed(tmp_path, export_data, monkeypatch):
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], caption="github.com/a/b")
    RP.backfill(conn)
    how = conn.execute("SELECT how FROM post_collections WHERE post_id = ? AND collection_id = ?",
                       (ids["GHI789"], repos)).fetchone()[0]
    assert how == "auto"
    assert conn.execute("SELECT COUNT(*) FROM batches WHERE kind = 'auto'").fetchone()[0] == 1


@pytest.mark.parametrize("how", ["leave_alone", "hidden"])
def test_backfill_skips_leave_alone_and_hidden_posts(tmp_path, export_data, monkeypatch, how):
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    # Cafés holds DEF456, which is also in another box: still skipped, the board is never touched
    if how == "leave_alone":
        D.set_leave_alone(conn, boxes["Cafés"], True)
        D.set_leave_alone(conn, boxes["Workouts"], True)
    else:
        BS.hide_box(conn, boxes["Cafés"])
        BS.hide_box(conn, boxes["Workouts"])
    for code in ("ABC123", "DEF456"):
        _read(conn, ids[code], caption="github.com/a/b", fields={"kind": "repo"})
    assert RP.backfill(conn) == 0
    assert not _in_box(conn, ids["ABC123"], repos) and not _in_box(conn, ids["DEF456"], repos)


def test_backfill_does_nothing_when_repos_is_left_alone_or_missing(tmp_path, export_data, monkeypatch):
    conn, ids, boxes = _lib(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], caption="github.com/a/b")
    assert RP.backfill(conn) == 0  # no Repos box yet
    _setup_file(tmp_path, monkeypatch)
    BS.create_missing(conn, BS.load_setup())
    repos = {b["path"]: b["id"] for b in D.flat_boxes(conn)}["Repos"]
    D.set_leave_alone(conn, repos, True)
    assert RP.backfill(conn) == 0


def test_app_start_backfills(tmp_path, export_data, monkeypatch):
    from sorter.web import create_app
    conn, ids, boxes, repos = _with_repos(tmp_path, export_data, monkeypatch)
    _read(conn, ids["GHI789"], caption="github.com/a/b")
    conn.close()
    create_app(tmp_path / "lib.db", auto_understand=False)
    conn = D.connect(tmp_path / "lib.db")
    assert _in_box(conn, ids["GHI789"], repos)
