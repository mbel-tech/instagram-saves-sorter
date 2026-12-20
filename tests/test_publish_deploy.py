"""Deploying the dashboard to Cloudflare Pages with wrangler (faked here: nothing goes online in tests)."""
import json
import subprocess

import pytest

from sorter import db as D
from sorter.importer import import_export
from sorter.publish import deploy as DP


class Fake:
    def __init__(self, code=0, out="✨ Deployment complete! Take a peek over at https://abc123.my-saves.pages.dev\n",
                 err=""):
        self.calls, self.code, self.out, self.err = [], code, out, err

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, self.code, self.out, self.err)


def test_deploy_runs_wrangler_with_exact_arguments(tmp_path, monkeypatch):
    monkeypatch.setattr(DP.sys, "platform", "linux")
    f = Fake()
    url = DP.deploy(tmp_path, "my-saves", runner=f)
    argv, kw = f.calls[0]
    assert argv == ["npx", "--yes", "wrangler@4", "pages", "deploy", tmp_path.name, "--project-name", "my-saves",
                    "--branch", "main", "--commit-dirty=true"]
    assert kw["capture_output"] and kw["text"]
    assert url == "https://abc123.my-saves.pages.dev"


def test_windows_uses_npx_cmd(tmp_path, monkeypatch):
    monkeypatch.setattr(DP.sys, "platform", "win32")
    f = Fake()
    DP.deploy(tmp_path, "my-saves", runner=f)
    assert f.calls[0][0][0] == "npx.cmd"


def test_failed_deploy_shows_wranglers_error(tmp_path):
    with pytest.raises(RuntimeError, match="Authentication error"):
        DP.deploy(tmp_path, "my-saves", runner=Fake(code=1, err="✘ [ERROR] Authentication error [code: 10000]"))


def test_missing_node_says_how_to_fix(tmp_path):
    def gone(argv, **kw):
        raise FileNotFoundError("npx")
    with pytest.raises(RuntimeError, match="nodejs.org"):
        DP.deploy(tmp_path, "my-saves", runner=gone)


def test_bad_project_name_refused(tmp_path):
    with pytest.raises(ValueError):
        DP.deploy(tmp_path, "bad name; rm -rf", runner=Fake())


def test_publish_builds_only_without_a_project(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    f = Fake()
    res = DP.publish(conn, tmp_path, tmp_path / "site", runner=f)
    assert f.calls == [] and res.url == "" and res.summary.posts >= 1 and "Cloudflare" in res.note
    assert (tmp_path / "site" / "index.html").exists()


def test_publish_deploys_when_project_is_set(tmp_path, export_data):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, export_data)
    (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": "my-saves"}))
    f = Fake()
    res = DP.publish(conn, tmp_path, tmp_path / "site", runner=f)
    deploys = [c for c in f.calls if "deploy" in c[0]]
    assert len(deploys) == 1 and res.url == "https://my-saves.pages.dev"
    assert f.calls[0][0][-3:] == ["kv", "namespace", "list"]  # the phone's taps are collected first


def test_cli_publish_build_only(tmp_path, monkeypatch, export_data, capsys):
    from sorter import __main__ as M
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    import_export(D.connect(tmp_path / "library.db"), export_data)
    (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": "my-saves"}))
    called = []
    monkeypatch.setattr(DP, "deploy", lambda *a, **k: called.append(a) or "x")
    M.main(["publish", "--build-only"])
    assert called == [] and "posts" in capsys.readouterr().out


def test_web_publish_deploys_and_shows_the_address(tmp_path, monkeypatch, export_data):
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    import_export(D.connect(tmp_path / "library.db"), export_data)
    (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": "my-saves"}))
    monkeypatch.setattr(DP, "deploy", lambda site, project, runner=None: "https://abc.my-saves.pages.dev")
    c = TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765")
    r = c.post("/publish")
    assert r.status_code == 200 and "https://my-saves.pages.dev" in r.text
    monkeypatch.setattr(DP, "deploy", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Authentication error")))
    r = c.post("/publish")
    assert r.status_code == 502 and "Authentication error" in r.text


def test_background_run_publishes_when_done(tmp_path, monkeypatch, export_data):
    import threading, time
    from sorter import pipeline as P
    from sorter.runner import Runner
    import_export(D.connect(tmp_path / "lib.db"), export_data)
    done = []

    def ok(c, pid, s, lock=None):
        with c:
            c.execute("INSERT OR REPLACE INTO analysis (post_id, status) VALUES (?, 'done')", (pid,))
        return {"ok": True, "error": ""}
    r = Runner(tmp_path / "lib.db", P.Stages(), threading.Lock(), understand=ok,
               on_done=lambda: done.append(1) or "Published to your phone.")
    r.start()
    for _ in range(200):
        if not r.status()["running"]:
            break
        time.sleep(0.02)
    assert done == [1] and "Published to your phone." in r.status()["message"]


def test_deploy_runs_from_the_parent_folder_with_no_input_and_handles_timeouts(tmp_path, monkeypatch):
    monkeypatch.setattr(DP.sys, "platform", "linux")
    site = tmp_path / "site"
    site.mkdir()
    f = Fake()
    DP.deploy(site, "my-saves", runner=f)
    argv, kw = f.calls[0]
    assert argv[5] == "site" and kw["cwd"] == str(tmp_path) and kw["stdin"] == subprocess.DEVNULL

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 900)
    with pytest.raises(RuntimeError, match="took too long"):
        DP.deploy(site, "my-saves", runner=hang)


def test_project_name_with_newline_refused(tmp_path):
    with pytest.raises(ValueError):
        DP.deploy(tmp_path, "my-saves\n", runner=Fake())


def test_one_publish_at_a_time(tmp_path, monkeypatch, export_data):
    import threading
    from fastapi.testclient import TestClient
    from sorter.web import create_app
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    import_export(D.connect(tmp_path / "library.db"), export_data)
    (tmp_path / "publish.json").write_text(json.dumps({"cloudflare_project": "my-saves"}))
    gate, entered = threading.Event(), threading.Event()

    def slow(site, project, runner=None):
        entered.set()
        gate.wait(5)
        return "x"
    monkeypatch.setattr(DP, "deploy", slow)
    c = TestClient(create_app(tmp_path / "library.db"), base_url="http://127.0.0.1:8765")
    first = threading.Thread(target=lambda: c.post("/publish"))
    first.start()
    entered.wait(5)
    r = c.post("/publish")
    assert r.status_code == 409 and "already" in r.text
    assert c.post("/publish/build", follow_redirects=False).status_code == 409
    gate.set()
    first.join(5)
