import xml.dom.minidom

import pytest

from sorter import schedule as SC


def test_task_xml_weekly_sunday_with_random_delay_and_catch_up():
    x = SC.task_xml(r"C:\Python\pythonw.exe", "-m sorter sync --scheduled", r"C:\code\sorter")
    doc = xml.dom.minidom.parseString(x.encode("utf-16"))
    t = lambda tag: doc.getElementsByTagName(tag)[0].firstChild.data
    assert t("StartBoundary").endswith("T10:00:00")
    assert doc.getElementsByTagName("Sunday")
    assert t("RandomDelay") == "PT4H"
    assert t("StartWhenAvailable") == "true"
    assert t("Command") == r"C:\Python\pythonw.exe"
    assert t("Arguments") == "-m sorter sync --scheduled"
    assert t("WorkingDirectory") == r"C:\code\sorter"
    assert t("LogonType") == "InteractiveToken"  # runs as you, only while you're logged in; no password stored


def test_xml_escapes_paths():
    x = SC.task_xml(r"C:\A&B\pythonw.exe", "-m sorter sync", r"C:\<odd>")
    assert "A&amp;B" in x and "&lt;odd&gt;" in x


def test_install_calls_schtasks_with_xml(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        assert open(argv[argv.index("/XML") + 1], encoding="utf-16").read().startswith("<?xml")

        class R: returncode = 0; stdout = "SUCCESS"; stderr = ""
        return R()
    SC.install(runner=run, platform="win32", python=r"C:\Py\python.exe", tmp_dir=tmp_path)
    assert calls[0][:3] == ["schtasks", "/Create", "/TN"] and calls[0][3] == SC.TASK_NAME and "/F" in calls[0]


def test_remove_and_non_windows():
    calls = []

    def run(argv, **kw):
        calls.append(argv)

        class R: returncode = 0; stdout = ""; stderr = ""
        return R()
    SC.remove(runner=run, platform="win32")
    assert calls == [["schtasks", "/Delete", "/TN", SC.TASK_NAME, "/F"]]
    with pytest.raises(RuntimeError, match="Windows"):
        SC.install(runner=run, platform="linux")


def test_prefers_pythonw_so_no_window_pops_up(tmp_path):
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    assert SC.quiet_python(str(tmp_path / "python.exe")).endswith("pythonw.exe")
    other = tmp_path / "other"; other.mkdir()
    assert SC.quiet_python(str(other / "python.exe")) == str(other / "python.exe")
