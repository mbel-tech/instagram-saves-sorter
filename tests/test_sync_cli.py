from sorter import sync as S
from sorter import sync_cli as C
from sorter import __main__ as M


def fake(status, new=0, msg="m"):
    return lambda conn, data_dir: S.SyncResult(status, new_posts=new, message=msg)


def test_new_posts_go_to_the_open_sorter_first(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    read = []
    code = C.run(sync=fake("ok", 3, "3 new saves."), ask=lambda: True, reader=lambda: read.append(1))
    assert code == 0 and not read
    assert "open sorter is reading" in capsys.readouterr().out


def test_reads_here_when_sorter_is_closed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    code = C.run(sync=fake("ok", 2), ask=lambda: False, reader=lambda: "All posts are read.")
    assert code == 0 and "All posts are read." in capsys.readouterr().out


def test_nothing_new_reads_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    called = []
    assert C.run(sync=fake("ok", 0), ask=lambda: called.append(1), reader=lambda: called.append(2)) == 0
    assert called == []


def test_paused_exits_1_and_scheduled_logs_to_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    assert C.run(scheduled=True, sync=fake("paused", msg="Paused: check")) == 1
    assert "Paused: check" in (tmp_path / "sync.log").read_text(encoding="utf-8")


def test_resume_clears_pause(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    S._save_state(tmp_path, True, "x")
    C.run(resume=True, sync=fake("ok"))
    assert S.load_state(tmp_path)["paused"] is False


def test_cli_wires_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    seen = {}
    monkeypatch.setattr(C, "run", lambda **kw: seen.update(kw) or 0)
    try:
        M.main(["sync", "--resume"])
    except SystemExit as e:
        assert e.code == 0
    assert seen == {"resume": True, "scheduled": False}


def test_ask_open_app_when_nothing_listens():
    assert C.ask_open_app_to_read(port=1) is False


def test_handoff_ignores_proxies_and_does_not_follow_the_redirect(monkeypatch):
    import http.server, threading
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.path)
            self.send_response(303); self.send_header("Location", "/"); self.end_headers()

        def do_GET(self):
            hits.append("GET " + self.path)
            self.send_response(200); self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # a dead proxy must not matter
    try:
        assert C.ask_open_app_to_read(port=srv.server_address[1]) is True
    finally:
        srv.shutdown()
    assert hits == ["/understand/all"]


def test_another_program_on_the_port_is_not_the_sorter(monkeypatch):
    import http.server, threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200); self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert C.ask_open_app_to_read(port=srv.server_address[1]) is False
    finally:
        srv.shutdown()


def test_cli_collection_teaches_an_id(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    from sorter import config, db as D, importer as I, sync as S
    from sorter.export_parser import CollectionEntry, ExportData, SavedPost
    conn = D.connect(config.db_path())
    I.import_export(conn, ExportData([], [CollectionEntry("Altri posti", None, [SavedPost("A", "u", "x", 1)])]))
    M.main(["collection", "https://www.instagram.com/u/saved/altri-posti/18037490605750450/"])
    assert "Altri posti is collection 18037490605750450" in capsys.readouterr().out
    assert S.load_state(config.data_dir())["ids"] == {"18037490605750450": "Altri posti"}
