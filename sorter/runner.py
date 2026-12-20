"""Read every saved post in the background, slowly, one at a time, and pick up again after a restart.

The wish to keep going is kept in understand.json next to the library: it is set when a run starts and
cleared when the queue runs out, when you press Stop, or when something needs fixing first (Claude sign-in,
Instagram login). If the PC is switched off mid-run, the next start of the sorter carries on.
"""
import json
import os
import sqlite3
import threading
from pathlib import Path

from . import config
from . import db as D
from . import pipeline as PL
from .filelock import take_lock, touch

READER_LOCK_STALE_S = 20 * 60  # refreshed with every post; breaks are 5 minutes

PAUSE_EVERY = 50  # posts between longer breaks
PAUSE_MINUTES = 5


class Runner:
    def __init__(self, db_path: Path, stages: "PL.Stages", busy: threading.Lock, *, understand=None,
                 on_done=None, tagger=None, place_checker=None):
        self._tagger = tagger  # tags.tag_untagged unless a test passes its own
        self._place_checker = place_checker  # placecheck.check_post unless a test passes its own
        self.on_done = on_done  # called when every post is read; returns a line for the home page
        self.db_path = Path(db_path)
        self.state_path = self.db_path.parent / "understand.json"
        self.stages = stages
        self.busy = busy  # shared with the "Understand this post" button: one post at a time
        self._understand = understand
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._st = {"running": False, "done": 0, "failed": 0, "current": "", "message": ""}

    # -- state kept on disk ------------------------------------------------------------------------------
    def _wanted(self) -> bool:
        try:
            return bool(json.loads(self.state_path.read_text(encoding="utf-8")).get("wanted"))
        except (OSError, ValueError, AttributeError):
            return False

    def _set_wanted(self, on: bool) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"wanted": on}), encoding="utf-8")
        os.replace(tmp, self.state_path)

    # -- control -----------------------------------------------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            return dict(self._st)

    def start(self, retry_failed: bool = False) -> bool:
        """Start reading all unread posts (and posts that failed before, if retry_failed).
        False if a run is already going."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._set_wanted(True)
            self._stop.clear()
            self._keep_wanted = False
            self._retry_failed = retry_failed
            self._st = {"running": True, "done": 0, "failed": 0, "current": "", "message": "Starting ..."}
            self._thread = threading.Thread(target=self._run, name="understand-all", daemon=True)
            self._thread.start()
            return True

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    def resume_if_wanted(self) -> bool:
        return self.start() if self._wanted() else False

    def stop(self, keep_wanted: bool = False) -> None:
        """Stop after the post being read. keep_wanted (the Update button): carry on after the restart."""
        self._stop.set()
        self._keep_wanted = keep_wanted
        if not keep_wanted:
            self._set_wanted(False)  # closing the app now must not resume on the next start
        with self._lock:
            if self._st["running"]:
                self._st["message"] = "Stopping after this post ..."

    # -- the run -----------------------------------------------------------------------------------------
    def _update(self, **kw) -> None:
        with self._lock:
            self._st.update(kw)

    def _one(self, conn, pid, stages):
        understand = self._understand or PL.understand_post
        with self.busy:
            try:
                return understand(conn, pid, stages)
            except sqlite3.OperationalError as e:  # the library was busy for 30 s: skip this post, keep going
                return {"ok": False, "error": f"The library was busy ({e}). Open the post to try again."}

    def _run(self) -> None:
        conn = None
        held = take_lock(self.db_path.parent / "reader.lock", READER_LOCK_STALE_S)
        if held is None:  # the open sorter and the weekly check must never both read posts
            self._finish("Another window of the sorter is already reading posts.")
            return
        self._held = held
        try:
            conn = D.connect(self.db_path)
            tried: set[int] = set()
            pause_every = int(os.environ.get("SORTER_BREAK_EVERY", PAUSE_EVERY))
            pause_s = float(os.environ.get("SORTER_BREAK_MINUTES", PAUSE_MINUTES)) * 60
            PL.forget_claude_failures(conn)
            if os.environ.get("SORTER_CAPTION_FIRST", "1") != "0":
                if not self._caption_pass(conn):
                    return
            while True:
                before = len(tried)

                def after(c, pid, out):
                    with self._lock:
                        self._st["done" if out["ok"] else "failed"] += 1
                        if not out["ok"]:
                            self._st["last_error"] = out["error"]
                    if out["ok"] and os.environ.get("SORTER_CHECK_PLACES", "1") != "0":
                        try:  # a place's address is checked as soon as it is read; never fails the post
                            from . import placecheck as PC
                            if self._place_checker:
                                self._place_checker(c, pid)
                            else:  # free OpenStreetMap step only; web look-ups wait for the end of the run
                                PC.check_post(c, pid, allow_web=False)
                        except Exception:  # noqa: BLE001 - checked again at the end of the run
                            pass
                    return out

                def counted(c, pid, stages):
                    return after(c, pid, self._one(c, pid, stages))

                # The real reader overlaps the local work and Claude with the wait before the next download
                # (SORTER_PIPELINE=0 turns that off). A test's own understand runs one post at a time.
                piped = (self._understand is None and PL.understand_post is PL._REAL_UNDERSTAND
                         and os.environ.get("SORTER_PIPELINE", "1") != "0")
                s = PL.run_batch(conn, self.stages, limit=None, understand=counted, log=lambda m: None,
                                 pipelined=piped, on_result=(lambda pid, out: after(conn, pid, out)) if piped else None,
                                 retry_failed=self._retry_failed,
                                 should_stop=self._stop.is_set, exclude=tried, pause_every=pause_every,
                                 pause_s=pause_s, wait=self._stop.wait,
                                 on_post=lambda pid, code: (touch(held), self._daily_backup(),
                                                           self._update(current=code, message=f"Reading {code}")),
                                 on_rest=lambda s_: self._update(
                                     current="", message=f"Resting {max(1, round(s_ / 60))} min: enough Instagram "
                                                         "requests for this hour. It carries on by itself."))
                if s["stopped"] == "stopped" or self._stop.is_set():
                    self._finish("Stopped. Press Understand all to carry on.")
                    return
                if s["stopped"] == "reorder":
                    continue
                if s["stopped"] == "fatal":
                    last = s["errors"][-1].split(": ", 1)[-1]
                    self._finish("Paused: " + last + ("" if last.endswith("Understand all.")
                                                      else " Fix this, then press Understand all."))
                    return
                if s["stopped"] == "repeated":
                    self._finish("Paused: three posts in a row failed, the last with: "
                                 + s["errors"][-1].split(": ", 1)[-1] + " Fix this, then press Understand all.")
                    return
                if s["stopped"] == "fetch":
                    D.set_state(conn, "instagram_problem", "Three downloads in a row failed.")
                    self._finish(f"Paused: three downloads in a row failed. Log in to Instagram in {config.browser_label()} again, "
                                 "then press Understand all.")
                    return
                if len(tried) == before:  # nothing new turned up (posts imported meanwhile are picked up)
                    st = self.status()
                    extra = f" {st['failed']} could not be read; press Retry failed to try them again." \
                        if st["failed"] else ""
                    after = ""
                    if os.environ.get("SORTER_CHECK_PLACES", "1") != "0":
                        self._update(message="All posts are read. Checking place addresses ...")
                        try:
                            from . import placecheck as PC
                            pc = PC.check_unchecked(conn, should_stop=self._stop.is_set,
                                                    on_post=lambda pid: touch(self._held))
                            if pc["checked"]:
                                extra += f" Checked {pc['checked']} place addresses."
                            if pc["error"]:
                                extra += f" Address checks stopped: {pc['error']}"
                        except Exception as e:  # address checks are a bonus; the run itself succeeded
                            extra += f" Address checks stopped: {e}"
                        try:
                            from . import about as AB
                            self._update(message="All posts are read. Finding cities and event venues on the map ...")
                            lk = AB.look_up_all(conn, should_stop=self._stop.is_set,
                                                on_post=lambda pid: touch(self._held))
                            if lk["pinned"]:
                                extra += f" Put {lk['pinned']} event venues on the map."
                        except Exception as e:  # noqa: BLE001 - a bonus, like the address checks
                            extra += f" Map look-ups stopped: {e}"
                        try:
                            from . import catalogue as CT
                            from . import tidy as TD
                            self._update(message="All posts are read. Looking films and books up in free catalogues ...")
                            ct = CT.look_up_all(conn, should_stop=self._stop.is_set,
                                                on_post=lambda pid: touch(self._held))
                            if ct["filled"]:
                                extra += f" Looked up {ct['filled']} films and books."
                            TD.refresh(conn)
                        except Exception as e:  # noqa: BLE001 - a bonus too
                            extra += f" Catalogue look-ups stopped: {e}"
                        try:
                            from . import pictures as PX
                            from . import config as CFG
                            self._update(message="All posts are read. Finding covers, posters and landmark photos ...")
                            px = PX.fetch_all(conn, data_dir=CFG.data_dir(), should_stop=self._stop.is_set,
                                              on_post=lambda pid: touch(self._held))
                            if px["saved"]:
                                extra += f" Found {px['saved']} covers, posters and landmark photos."
                            if px.get("error"):
                                extra += f" Picture look-ups stopped: {px['error']}"
                        except Exception as e:  # noqa: BLE001 - a bonus too
                            extra += f" Picture look-ups stopped: {e}"
                        if self._stop.is_set():
                            self._finish("Stopped. Press Understand all to carry on.")
                            return
                    if os.environ.get("SORTER_AUTO_TAG", "1") != "0":
                        self._update(message="All posts are read. Adding tags to posts that have none ...")
                        try:
                            from . import tags as TG
                            t = (self._tagger or TG.tag_untagged)(conn, should_stop=self._stop.is_set,
                                                                  on_post=lambda pid: touch(self._held))
                            if t["tagged"]:
                                extra += f" Tagged {t['tagged']} more."
                            if t.get("error"):
                                extra += f" Tagging stopped: {t['error']}"
                        except Exception as e:  # tags are a bonus; the run itself succeeded
                            extra += f" Tagging stopped: {e}"
                        if self._stop.is_set():
                            self._finish("Stopped. Press Understand all to carry on.")
                            return
                    if self.on_done:
                        self._update(message="All posts are read. Publishing to your phone ...")
                        try:
                            after = " " + (self.on_done() or "")
                        except Exception as e:  # publishing is a bonus; the run itself succeeded
                            after = f" Publishing to your phone failed: {e}"
                    self._finish("All posts are read." + extra + after.rstrip())
                    return
        except Exception as e:  # never die silently: show it on the home page
            from .log import LOG
            LOG.exception("reader stopped")
            self._finish(f"Stopped by an error: {e}")
        finally:
            held.unlink(missing_ok=True)
            if conn is not None:
                conn.close()

    def _caption_pass(self, conn) -> bool:
        """First, file what the export's captions already say (Claude only, no Instagram). False if the run ended."""
        from .log import LOG
        total = len(PL.caption_queue(conn))
        if not total:
            return True
        self._update(message=f"Reading captions first: 0 of {total} ...")

        def progress(pid, out):
            touch(self._held)
            with self._lock:
                self._st["captions"] = dict(out, total=total)
                self._st["message"] = (f"Reading captions first: {out['read'] + out['failed']} of {total}, "
                                       f"{out['settled']} filed from the caption alone ...")

        workers = int(os.environ.get("SORTER_CAPTION_WORKERS", "8"))
        r = PL.caption_pass(conn, self.stages, workers=workers, should_stop=self._stop.is_set, on_post=progress)
        LOG.info("caption pass: %s", r)
        with self._lock:
            self._st["done"] += r["settled"]
        if r["stopped"] == "stopped" or self._stop.is_set():
            self._finish("Stopped. Press Understand all to carry on.")
            return False
        if r["stopped"] == "fatal":
            self._finish("Paused: " + r["error"] + ("" if r["error"].endswith("Understand all.")
                                                     else " Fix this, then press Understand all."))
            return False
        return True

    def _daily_backup(self) -> None:
        from .backup import backup_if_due
        backup_if_due(self.db_path, "daily")

    def _finish(self, message: str) -> None:
        from .log import LOG
        LOG.info("reader: %s", message)
        held, self._held = getattr(self, "_held", None), None
        if held is not None:  # let go of the reader lock before the next run can start
            held.unlink(missing_ok=True)
        try:
            if not getattr(self, "_keep_wanted", False):
                self._set_wanted(False)
        finally:
            self._update(running=False, current="", message=message)
