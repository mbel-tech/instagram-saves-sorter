"""`py -m sorter` replaces an older sorter that still holds the port, and never touches another program."""
import threading

import pytest
from fastapi.testclient import TestClient

from sorter import __main__ as M
from sorter import instances as INST
from sorter.web import create_app

PORT = 8765


class Port:
    """A fake port: held until `free()` is called."""
    def __init__(self, held=True):
        self.held = held

    def __call__(self, port):
        return self.held


def clock():
    t = [0.0]

    def now():
        return t[0]

    def sleep(s):
        t[0] += s
    return now, sleep


# -- what holds the port ----------------------------------------------------------------------------------------
def test_free_port():
    assert INST.check(PORT, in_use=Port(False), get=lambda u: pytest.fail("no request")).kind == "free"


def test_same_and_older_sorter_told_apart_by_code():
    me = {"app": "instagram-sorter", "code": "abc", "pid": 42}
    get = lambda u: me if u.endswith("/api/whoami") else None
    assert INST.check(PORT, in_use=Port(), get=get, mine="abc").kind == "same"
    found = INST.check(PORT, in_use=Port(), get=get, mine="new")
    assert found.kind == "older" and found.is_older_sorter and found.info["pid"] == 42


def test_sorter_from_before_the_check_is_recognised_by_its_status_answer():
    status = {"running": False, "done": 0, "left": 12, "failed_total": 0}
    get = lambda u: status if u.endswith("/understand/status") else None
    assert INST.check(PORT, in_use=Port(), get=get).kind == "legacy"


def test_another_program_is_other():
    get = lambda u: {"running": True} if u.endswith("/understand/status") else {"app": "something-else"}
    found = INST.check(PORT, in_use=Port(), get=get)
    assert found.kind == "other" and not found.is_older_sorter


def test_code_id_changes_when_a_file_changes(tmp_path):
    (tmp_path / "a.py").write_text("x = 1")
    before = INST.code_id(tmp_path)
    assert INST.code_id(tmp_path) == before
    (tmp_path / "a.py").write_text("x = 2")
    assert INST.code_id(tmp_path) != before


def test_commit_read_from_git_files(tmp_path):
    (tmp_path / ".git" / "refs" / "heads").mkdir(parents=True)
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (tmp_path / ".git" / "refs" / "heads" / "main").write_text("f1bd6ae0123456789\n")
    assert INST.commit(tmp_path) == "f1bd6ae"
    assert INST.commit(tmp_path / "nothing") == ""


# -- which program holds the port -------------------------------------------------------------------------------
NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1100
  TCP    127.0.0.1:18765        0.0.0.0:0              LISTENING       999
  TCP    127.0.0.1:8765         127.0.0.1:50123        ESTABLISHED     777
  TCP    127.0.0.1:8765         0.0.0.0:0              LISTENING       5312
"""


def test_listening_pid_on_windows_reads_netstat():
    assert INST.listening_pid(PORT, run=lambda cmd: NETSTAT, platform="win32") == 5312
    assert INST.listening_pid(9999, run=lambda cmd: NETSTAT, platform="win32") == 0


def test_listening_pid_elsewhere_reads_lsof():
    assert INST.listening_pid(PORT, run=lambda cmd: "4321\n", platform="darwin") == 4321
    assert INST.listening_pid(PORT, run=lambda cmd: "", platform="darwin") == 0


@pytest.mark.parametrize("program, ok", [
    (r"C:\Users\you\AppData\Local\Programs\Python\Python312\python.exe", True),
    (r"C:\Python312\pythonw.exe", True),
    ("/usr/bin/python3 -m sorter", True),
    (r"C:\Program Files\Docker\Docker.exe", False),
    ("node server.js", False),
    ("", False),
])
def test_only_python_counts(program, ok):
    assert INST.is_python(program) is ok


# -- closing the older sorter -----------------------------------------------------------------------------------
def test_older_sorter_is_asked_and_closes_by_itself():
    port, (now, sleep) = Port(), clock()
    asked, said = [], []

    def post(url):
        asked.append(url)
        port.held = False  # it lets go of the port
        return {"closing": True, "busy": True}
    ok = INST.replace(PORT, INST.Found("older", {"pid": 42, "commit": "0b05810"}), say=said.append, post=post,
                      in_use=port, run=lambda c: pytest.fail("nothing is stopped by force"), sleep=sleep, clock=now,
                      kill=lambda *a: pytest.fail("nothing is stopped by force"))
    assert ok and asked == [f"http://127.0.0.1:{PORT}/api/quit"]
    assert any("0b05810" in s for s in said) and any("finishes the post" in s for s in said)


def test_legacy_sorter_is_stopped_by_process_number_on_windows(monkeypatch):
    port, (now, sleep) = Port(), clock()
    ran = []
    monkeypatch.setattr(INST, "program_of", lambda pid, **kw: r"C:\Python312\python.exe" if pid == 5312 else "")

    def run(cmd):
        ran.append(cmd)
        if cmd[0] == "taskkill":
            port.held = False
        return NETSTAT if cmd[0] == "netstat" else ""
    ok = INST.replace(PORT, INST.Found("legacy"), say=lambda s: None, post=lambda u: pytest.fail("can't be asked"),
                      in_use=port, run=run, platform="win32", sleep=sleep, clock=now)
    assert ok and ["taskkill", "/PID", "5312", "/T", "/F"] in ran


def test_legacy_sorter_gets_a_clean_stop_signal_elsewhere(monkeypatch):
    port, (now, sleep) = Port(), clock()
    killed = []
    monkeypatch.setattr(INST, "program_of", lambda pid, **kw: "/usr/bin/python3 -m sorter")

    def kill(pid, sig):
        killed.append((pid, sig))
        port.held = False
    ok = INST.replace(PORT, INST.Found("legacy"), say=lambda s: None, in_use=port, run=lambda c: "4321\n",
                      platform="darwin", kill=kill, sleep=sleep, clock=now)
    assert ok and killed == [(4321, INST.signal.SIGTERM)]


def test_a_program_that_is_not_python_is_never_stopped(monkeypatch):
    monkeypatch.setattr(INST, "program_of", lambda pid, **kw: r"C:\Program Files\Other\other.exe")
    said = []
    ok = INST.replace(PORT, INST.Found("legacy"), say=said.append, in_use=Port(),
                      run=lambda c: NETSTAT if c[0] == "netstat" else pytest.fail(f"ran {c}"), platform="win32",
                      kill=lambda *a: pytest.fail("killed"))
    assert not ok and "nothing was stopped" in said[-1]


def test_other_program_is_never_replaced():
    assert INST.replace(PORT, INST.Found("other"), post=lambda u: pytest.fail("asked"),
                        run=lambda c: pytest.fail("ran"), kill=lambda *a: pytest.fail("killed")) is False


def test_older_sorter_that_does_not_close_is_stopped_by_its_own_process_number(monkeypatch):
    port, (now, sleep) = Port(), clock()
    stopped = []
    monkeypatch.setattr(INST, "program_of", lambda pid, **kw: r"C:\Python312\python.exe")

    def run(cmd):
        if cmd[0] == "taskkill":
            stopped.append(cmd[2])
            port.held = False
        return ""
    ok = INST.replace(PORT, INST.Found("older", {"pid": 42}), say=lambda s: None, post=lambda u: {"closing": True},
                      in_use=port, run=run, platform="win32", sleep=sleep, clock=now)
    assert ok and stopped == ["42"]


# -- the sorter's own answers -----------------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    return TestClient(create_app(tmp_path / "library.db", auto_understand=False), base_url="http://127.0.0.1:8765")


def test_whoami_names_the_sorter_and_its_code(client):
    me = client.get("/api/whoami").json()
    assert me["app"] == "instagram-sorter" and me["code"] == INST.code_id() and me["pid"] > 0


def test_quit_needs_the_sorters_own_header(client, monkeypatch):
    monkeypatch.setattr(INST.os, "_exit", lambda code: pytest.fail("closed"))
    assert client.post("/api/quit").status_code == 403


def test_quit_from_a_web_page_is_refused(client, monkeypatch):
    monkeypatch.setattr(INST.os, "_exit", lambda code: pytest.fail("closed"))
    r = client.post("/api/quit", headers={INST.QUIT_HEADER: "1", "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_quit_closes_the_app(client, monkeypatch):
    import sorter.web as W
    closed = threading.Event()
    monkeypatch.setattr(W.os, "_exit", lambda code: closed.set())
    r = client.post("/api/quit", headers={INST.QUIT_HEADER: "1"})
    assert r.status_code == 200 and r.json()["closing"] is True
    assert closed.wait(5)


# -- py -m sorter -----------------------------------------------------------------------------------------------
@pytest.fixture
def no_server(monkeypatch, tmp_path):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    started = []
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: started.append(kw.get("port")))
    return started


def test_start_replaces_an_older_sorter(monkeypatch, no_server, capsys):
    monkeypatch.setattr(INST, "check", lambda port: INST.Found("older", {"pid": 42}))
    monkeypatch.setattr(INST, "replace", lambda port, found: True)
    M.main([])
    assert no_server == [8765] and "older sorter closed" in capsys.readouterr().out


def test_start_with_the_same_sorter_running_does_nothing(monkeypatch, no_server, capsys):
    monkeypatch.setattr(INST, "check", lambda port: INST.Found("same", {}))
    monkeypatch.setattr(INST, "replace", lambda *a: pytest.fail("replaced"))
    M.main([])
    assert no_server == [] and "same version" in capsys.readouterr().out


def test_start_with_another_program_on_the_port_stops(monkeypatch, no_server):
    monkeypatch.setattr(INST, "check", lambda port: INST.Found("other"))
    monkeypatch.setattr(INST, "replace", lambda *a: pytest.fail("replaced"))
    with pytest.raises(SystemExit, match="not the sorter"):
        M.main([])
    assert no_server == []


def test_start_says_so_when_the_older_sorter_would_not_close(monkeypatch, no_server):
    monkeypatch.setattr(INST, "check", lambda port: INST.Found("legacy"))
    monkeypatch.setattr(INST, "replace", lambda port, found: False)
    with pytest.raises(SystemExit, match="Close its window"):
        M.main([])
    assert no_server == []


def test_publish_warns_about_an_older_sorter(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    from types import SimpleNamespace
    from sorter.publish import deploy as DP
    monkeypatch.setattr(INST, "check", lambda port: INST.Found("legacy"))
    monkeypatch.setattr(DP, "publish", lambda *a, **kw: SimpleNamespace(
        summary=SimpleNamespace(posts=1, thumbs=0, files=3), url="https://example.pages.dev", note=""))
    M.main(["publish"])
    out = capsys.readouterr().out
    assert "older sorter is still open" in out and "py -m sorter" in out
