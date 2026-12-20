"""Captions read several at a time (waiting out Claude's rate limit), and the next download overlapping
the local work and Claude of the post before, with Instagram still one request at a time."""
import threading
import time

import pytest

from sorter import db as D, extract as X, fetch as F, pipeline as P
from sorter.export_parser import ExportData, SavedPost
from sorter.extract import Extraction
from sorter.fetch import Fetched
from sorter.importer import import_export

PLACE = Extraction(suggested_type="places", summary="A café.", tags="cafe", fields={"name": "Kaffebar"})


def lib(tmp_path, n=3, caption=""):
    conn = D.connect(tmp_path / "lib.db")
    import_export(conn, ExportData([SavedPost(f"AAA{i:03d}", "u", "a", 100 - i, caption=caption)
                                    for i in range(n)], []))
    return conn


def stages(tmp_path, log, extract=None):
    active = {"ig": 0, "max_ig": 0}

    def fetch(code, url, dest, **kw):
        active["ig"] += 1
        active["max_ig"] = max(active["max_ig"], active["ig"])
        log.append(("fetch start", code, time.monotonic()))
        time.sleep(0.05)
        dest.mkdir(parents=True, exist_ok=True)
        active["ig"] -= 1
        log.append(("fetch end", code, time.monotonic()))
        return Fetched(caption="Kaffebar, Oslo")

    def slow_extract(req):
        log.append(("claude start", None, time.monotonic()))
        time.sleep(0.2)
        log.append(("claude end", None, time.monotonic()))
        return PLACE

    st = P.Stages(fetch=fetch, transcribe=lambda v: "", keyframes=lambda v: [], ocr=lambda ims: "",
                  extract=extract or slow_extract, fetch_comments=lambda c: [],
                  media_dir=tmp_path / "m", thumbs_dir=tmp_path / "t")
    return st, active


def test_next_download_overlaps_claude_but_instagram_stays_one_at_a_time(tmp_path):
    conn = lib(tmp_path)
    log = []
    st, active = stages(tmp_path, log)
    done = []
    s = P.run_batch(conn, st, limit=None, log=lambda m: None, pipelined=True,
                    on_result=lambda pid, out: done.append(out["ok"]))
    assert s["done"] == 3 and done == [True, True, True]
    assert active["max_ig"] == 1
    starts = [t for k, c, t in log if k == "fetch start"]
    claude_ends = [t for k, c, t in log if k == "claude end"]
    assert starts[1] < claude_ends[0]  # post 2 was downloading while Claude read post 1
    assert P.unread_count(conn) == 0


def test_pipelined_and_plain_give_the_same_cards(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    ca, cb = lib(a), lib(b)
    P.run_batch(ca, stages(a, [])[0], limit=None, log=lambda m: None, pipelined=True)
    P.run_batch(cb, stages(b, [])[0], limit=None, log=lambda m: None)
    q = "SELECT p.shortcode, a.status, a.suggested_type FROM posts p JOIN analysis a ON a.post_id = p.id ORDER BY 1"
    assert [tuple(r) for r in ca.execute(q)] == [tuple(r) for r in cb.execute(q)]


def test_claude_stopping_the_run_leaves_the_next_download_unread(tmp_path):
    conn = lib(tmp_path)

    def down(req):
        time.sleep(0.1)
        raise X.ClaudeUnavailable(X.SPEND_LIMIT)
    st, _ = stages(tmp_path, [], extract=down)
    tried = set()
    s = P.run_batch(conn, st, limit=None, log=lambda m: None, pipelined=True, exclude=tried)
    assert s["stopped"] == "fatal"
    assert P.failed_count(conn) == 0 and P.unread_count(conn) == 3  # nothing counted against the posts
    assert len(tried) == 1  # the post downloaded meanwhile is left for the next run
    assert not any((tmp_path / "m").glob("*/*"))  # and its download is cleaned up


def test_caption_pass_waits_out_claudes_rate_limit(tmp_path):
    conn = lib(tmp_path, n=4, caption="Kaffebar, Oslo")
    calls, sleeps = [], []
    lock = threading.Lock()

    def flaky(req):
        with lock:
            calls.append(1)
            first = len(calls) <= 2
        if first:
            raise X.RateLimited("busy", retry_after=3)
        return PLACE
    st, _ = stages(tmp_path, [], extract=flaky)
    r = P.caption_pass(conn, st, workers=8, sleep=sleeps.append)
    assert r["settled"] == 4 and r["failed"] == 0 and not r["stopped"]
    assert len(sleeps) == 2 and all(s in (3, 6) for s in sleeps)


def test_rate_limit_error_becomes_rate_limited_with_retry_after():
    class Resp:
        headers = {"retry-after": "7"}

    class RateLimitError(Exception):
        response = Resp()
        status_code = 429

    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                raise RateLimitError("429 too many")
    with pytest.raises(X.RateLimited) as e:
        X.call({"model": "m"}, Client())
    assert e.value.retry_after == 7.0 and isinstance(e.value, X.ClaudeUnavailable)


def test_extract_retrying_gives_up_after_its_tries():
    sleeps = []

    def always(req):
        raise X.RateLimited("busy", retry_after=2)
    with pytest.raises(X.RateLimited):
        X.extract_retrying(always, {}, tries=3, sleep=sleeps.append)
    assert sleeps == [2, 4]


def test_instagram_requests_never_overlap(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "wait_turn", lambda: None)
    monkeypatch.setattr(F.BUDGET, "add", lambda n=1: None)
    active = {"now": 0, "max": 0}

    class Client:
        def json(self, path, params=None, list_key="items"):
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            time.sleep(0.05)
            active["now"] -= 1
            return {"comments": []}
    ts = [threading.Thread(target=F.fetch_comments, args=("AAA000",), kwargs={"client": Client()}) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert active["max"] == 1
