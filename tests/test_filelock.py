"""The reader lock: a lock left by a stopped program is taken over at once (2026-12-21: Stop-Process left one)."""
import os
import subprocess
import sys

from sorter.filelock import pid_alive, take_lock


def test_lock_of_a_stopped_program_is_taken_over_at_once(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    lock = tmp_path / "reader.lock"
    lock.write_text(str(p.pid), encoding="utf-8")
    assert not pid_alive(p.pid)
    assert take_lock(lock, 20 * 60) == lock and lock.read_text() == str(os.getpid())


def test_lock_of_a_running_program_is_respected(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        lock = tmp_path / "reader.lock"
        lock.write_text(str(p.pid), encoding="utf-8")
        assert pid_alive(p.pid)
        assert take_lock(lock, 20 * 60) is None and lock.read_text() == str(p.pid)
    finally:
        p.kill()
        p.wait()


def test_own_and_unreadable_locks_are_not_broken_early(tmp_path):
    lock = tmp_path / "reader.lock"
    lock.write_text(str(os.getpid()), encoding="utf-8")
    assert take_lock(lock, 20 * 60) is None  # this program already holds it
    lock.write_text("", encoding="utf-8")
    assert take_lock(lock, 20 * 60) is None  # no number: wait for the 20 minutes as before
