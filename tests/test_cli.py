from sorter import __main__ as M, pipeline as P


def test_understand_command(tmp_path, monkeypatch, export_data, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    from sorter import db as D
    from sorter.importer import import_export
    import_export(D.connect(tmp_path / "library.db"), export_data)
    seen = {}

    def fake_batch(conn, stages, *, limit, box, redo, **kw):
        seen.update(limit=limit, box=box, redo=redo)
        return {"done": 2, "failed": 1, "errors": ["X: nope"]}
    monkeypatch.setattr(P, "run_batch", fake_batch)
    M.main(["understand", "--limit", "5", "--redo"])
    assert seen == {"limit": 5, "box": None, "redo": True}
    assert "2 understood, 1 failed" in capsys.readouterr().out


def test_understand_reads_all_by_default_with_breaks(tmp_path, monkeypatch, export_data, capsys):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    from sorter import db as D
    D.connect(tmp_path / "library.db")
    seen = {}

    def fake_batch(conn, stages, *, limit, box, redo, **kw):
        seen.update(limit=limit, pause_every=kw.get("pause_every"), pause_s=kw.get("pause_s"))
        return {"done": 0, "failed": 0, "errors": [], "stopped": ""}
    monkeypatch.setattr(P, "run_batch", fake_batch)
    M.main(["understand"])
    assert seen == {"limit": None, "pause_every": 50, "pause_s": 300.0}
