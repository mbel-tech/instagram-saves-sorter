"""Mac support: data folder, browser choice, Keychain key, weekly check (launchd), desktop launcher, starter boxes."""
import json
import plistlib
import sqlite3
from pathlib import Path

import pytest

from sorter import box_setup as BS
from sorter import config
from sorter import db as D
from sorter import schedule as SC
from sorter import shortcut as SH

REPO = Path(__file__).resolve().parent.parent


class R:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


def test_mac_data_dir_is_application_support(monkeypatch, tmp_path):
    monkeypatch.delenv("SORTER_DATA_DIR", raising=False)
    monkeypatch.setattr(config.sys, "platform", "darwin")
    monkeypatch.setattr(config.Path, "home", classmethod(lambda cls: tmp_path))
    assert config.data_dir() == tmp_path / "Library" / "Application Support" / "instagram-sorter"
    (tmp_path / ".instagram-sorter").mkdir()  # an older Mac install keeps its folder
    assert config.data_dir() == tmp_path / ".instagram-sorter"


def test_browser_from_env_then_settings_then_firefox(monkeypatch, tmp_path):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SORTER_BROWSER", raising=False)
    assert config.browser() == "firefox" and config.browser_label() == "Firefox"
    (tmp_path / "settings.json").write_text(json.dumps({"browser": "Chrome"}))
    assert config.browser() == "chrome" and config.browser_label() == "Chrome"
    monkeypatch.setenv("SORTER_BROWSER", "safari")
    assert config.browser_label() == "Safari"
    monkeypatch.setenv("SORTER_BROWSER", "netscape")  # unknown: back to the default
    assert config.browser() == "firefox"


def test_keychain_key_loaded_only_on_mac_and_only_if_missing(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return R(0, "sk-ant-test\n")
    assert config.load_mac_keys(run=run, platform="win32") == [] and not calls
    assert config.load_mac_keys(run=run, platform="darwin") == ["ANTHROPIC_API_KEY"]
    assert calls[0][:2] == ["security", "find-generic-password"] and "instagram-sorter" in calls[0]
    assert config.os.environ["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert config.load_mac_keys(run=run, platform="darwin") == []  # already set: the Keychain isn't asked again
    assert len(calls) == 1


def test_keychain_missing_key_sets_nothing(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert config.load_mac_keys(run=lambda a, **k: R(44, "", "not found"), platform="darwin") == []
    assert "ANTHROPIC_API_KEY" not in config.os.environ


def test_mac_weekly_check_plist_and_launchctl(monkeypatch, tmp_path):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path / "data"))
    calls = []
    run = lambda argv, **kw: (calls.append(argv), R())[1]
    msg = SC.install(runner=run, platform="darwin", python="/x/.venv/bin/python", home=tmp_path)
    assert "Sundays at 10:00" in msg
    plist = plistlib.loads(SC.mac_plist_path(tmp_path).read_bytes())
    assert plist["ProgramArguments"] == ["/x/.venv/bin/python", "-m", "sorter", "sync", "--scheduled"]
    assert plist["StartCalendarInterval"] == {"Weekday": 0, "Hour": 10, "Minute": 0}
    assert "/opt/homebrew/bin" in plist["EnvironmentVariables"]["PATH"]  # ffmpeg from Homebrew
    assert [c[:2] for c in calls] == [["launchctl", "bootout"], ["launchctl", "bootstrap"]]
    assert SC.is_on(platform="darwin", home=tmp_path) is True
    assert SC.remove(runner=run, platform="darwin", home=tmp_path) == "The weekly check is off."
    assert SC.is_on(platform="darwin", home=tmp_path) is False


def test_mac_weekly_check_reports_launchctl_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path / "data"))
    run = lambda argv, **kw: R(5, "", "Bootstrap failed") if argv[1] == "bootstrap" else R()
    with pytest.raises(RuntimeError, match="Bootstrap failed"):
        SC.install(runner=run, platform="darwin", python="/py", home=tmp_path)


def test_mac_desktop_launcher_and_login_item(tmp_path):
    made = SH.make(True, platform="darwin", python="/x/.venv/bin/python", home=tmp_path)
    cmd = tmp_path / "Desktop" / SH.MAC_NAME
    assert str(cmd) in made and cmd.stat().st_mode & 0o111
    assert "-m sorter --open" in cmd.read_text() and "/x/.venv/bin/python" in cmd.read_text()
    agent = tmp_path / "Library" / "LaunchAgents" / f"{SH.MAC_LOGIN_LABEL}.plist"
    assert plistlib.loads(agent.read_bytes())["RunAtLoad"] is True
    SH.make(False, platform="darwin", python="/py", home=tmp_path)  # no: the login item goes away
    assert not agent.exists() and cmd.exists()


def test_install_script_is_valid_bash_and_never_writes_the_key_to_a_file():
    import shutil
    import subprocess
    script = REPO / "mac" / "install.sh"
    if shutil.which("bash"):
        assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    text = script.read_text()
    assert "security add-generic-password" in text and 'echo "$KEY' not in text and "> \"$KEY" not in text
    assert ".[ai,products,gdocs]" in text and "python@3.12" in text


def test_box_setup_prefers_data_folder_then_repo_then_starter(monkeypatch, tmp_path):
    monkeypatch.delenv("SORTER_BOX_SETUP", raising=False)
    monkeypatch.setenv("SORTER_DATA_DIR", str(tmp_path))
    repo = tmp_path / "repo"; repo.mkdir()
    monkeypatch.setattr(BS, "REPO", repo)
    assert BS.setup_path() == repo / "box_setup.starter.json"
    (repo / "box_setup.json").write_text("{}")
    assert BS.setup_path() == repo / "box_setup.json"
    (tmp_path / "box_setup.json").write_text("{}")
    assert BS.setup_path() == tmp_path / "box_setup.json"


def test_starter_setup_makes_boxes_with_no_collections(tmp_path):
    setup = BS.load_setup(REPO / "box_setup.starter.json")
    names = set(setup["boxes"])
    assert {"Places", "Food and recipes", "Workouts", "Shopping"} <= names
    assert all(r.get("create") is True and r.get("auto_file") is True for r in setup["boxes"].values())
    assert not any(r.get("leave_alone") or r.get("hide") for r in setup["boxes"].values())
    conn = D.connect(tmp_path / "lib.db")
    made = BS.create_missing(conn, setup)
    assert set(made) == names
    types = dict(conn.execute("SELECT name, type FROM collections").fetchall())
    assert types["Places"] == "places" and types["Food and recipes"] == "recipes"
    assert BS.create_missing(conn, setup) == []  # made once only


def test_export_with_only_all_posts_goes_to_to_sort(tmp_path):
    """Someone with no collections: the zip has saved_posts.json only, and every post lands in To sort."""
    import shutil
    import zipfile
    from sorter.export_parser import read_export
    from sorter.importer import import_export
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(REPO / "tests" / "fixtures" / "saved_posts.json", "your_instagram_activity/saved/saved_posts.json")
    data = read_export(z)
    assert data.collections == [] and len(data.posts) > 0
    conn = D.connect(tmp_path / "lib.db")
    s = import_export(conn, data)
    assert s.new_posts == len(data.posts) and s.new_collections == 0
    assert D.inbox_count(conn) == len(data.posts)


def test_windows_scripts_install_the_same_parts_and_keep_the_key_out_of_files():
    text = (REPO / "windows" / "install.ps1").read_text(encoding="utf-8")
    assert ".[ai,products,gdocs]" in text and "Python.Python.3.12" in text and "Gyan.FFmpeg" in text
    assert "-AsSecureString" in text and 'SetEnvironmentVariable("ANTHROPIC_API_KEY"' in text
    assert "Write-Host $key" not in text and "Out-File" not in text
    phone = (REPO / "windows" / "setup-phone.ps1").read_text(encoding="utf-8")
    assert "npx.cmd" in phone and "Do NOT press Publish" in phone


def test_guides_exist_and_link_each_other():
    for name in ("USER-GUIDE.md", "WINDOWS-SETUP.md", "MAC-SETUP.md"):
        assert (REPO / name).exists()
    guide = (REPO / "USER-GUIDE.md").read_text(encoding="utf-8")
    assert "WINDOWS-SETUP.md" in guide and "MAC-SETUP.md" in guide
