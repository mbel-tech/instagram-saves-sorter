"""A few taps from the phone: set a status, Keep or Let go, "this is wrong", It's right / Ignore on Needs a look,
the To sort deck's answers (file into a box, Ignore, Skip), and the scrapbook (sorter/scrapbook.py).

The phone sends each tap to a small Cloudflare function (the dashboard's _worker.js, behind the same Access lock),
which keeps it in a free key-value store (KV namespace "<project>-taps", bound to the Pages project as TAPS). The
tap itself is stored in the key's metadata, so one `wrangler kv key list` returns them all.

The PC collects them before each publish (and so after each weekly check), with the same wrangler sign-in it
already uses to publish: no extra key to keep. Every tap is untrusted: the post must exist, the value must be one
of the allowed ones, and when the card changed on the PC after the tap, the PC wins. Collected taps are deleted.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import db as D
from .cards import get_card, save_card
from .types import STATUSES

KINDS = ("status", "keep", "letgo", "wrong", "right", "ignore", "file", "sortignore", "sortskip",
         "scrap")
SORT_KINDS = ("file", "sortignore", "sortskip")  # the phone's To sort deck (sorter/publish/tosort_deck.py)
MAX_TAPS = 500
STATE = "taps_seen"


def namespace_title(project: str) -> str:
    return f"{project}-taps"


# --- talking to Cloudflare through wrangler -----------------------------------------------------------------------

def _wrangler(args: list[str], runner=subprocess.run, cwd: Path | None = None) -> str:
    npx = "npx.cmd" if sys.platform == "win32" else "npx"
    try:
        r = runner([npx, "--yes", "wrangler@4", *args], capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=300, cwd=str(cwd or tempfile.gettempdir()), stdin=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
    except FileNotFoundError as e:
        raise RuntimeError("Node.js is needed to collect phone taps.") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Collecting phone taps took too long.") from e
    if r.returncode != 0:
        tail = "\n".join(((r.stdout or "") + "\n" + (r.stderr or "")).strip().splitlines()[-6:])
        raise RuntimeError(f"wrangler failed: {tail}")
    return r.stdout or ""


def _json_in(out: str):
    """wrangler prints JSON, sometimes after a banner line."""
    m = re.search(r"[\[{].*[\]}]", out, re.S)
    return json.loads(m.group(0)) if m else None


def find_namespace(project: str, runner=subprocess.run) -> str | None:
    rows = _json_in(_wrangler(["kv", "namespace", "list"], runner)) or []
    title = namespace_title(project)
    return next((r.get("id") for r in rows if isinstance(r, dict) and r.get("title") == title), None)


def fetch(namespace_id: str, runner=subprocess.run) -> list[dict]:
    """[{"key": ..., "tap": {...}}] waiting in the store."""
    rows = _json_in(_wrangler(["kv", "key", "list", "--namespace-id", namespace_id, "--prefix", "tap:", "--remote"],
                              runner)) or []
    out = []
    for r in rows[:MAX_TAPS]:
        if isinstance(r, dict) and isinstance(r.get("metadata"), dict):
            out.append({"key": str(r.get("name") or ""), "tap": r["metadata"]})
        elif isinstance(r, dict) and r.get("name"):
            out.append({"key": str(r["name"]), "tap": {}})  # unreadable: cleared, never applied
    return out


def clear(namespace_id: str, keys: list[str], runner=subprocess.run) -> None:
    if not keys:
        return
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "done.json"
        p.write_text(json.dumps(keys), encoding="utf-8")
        _wrangler(["kv", "bulk", "delete", p.name, "--namespace-id", namespace_id, "--remote", "--force"], runner,
                  cwd=Path(d))


# --- applying -----------------------------------------------------------------------------------------------------

def _allowed_statuses(conn, pid: int) -> set[str]:
    out: set[str] = set()
    for b in D.boxes_for_post(conn, pid):
        out |= set(STATUSES.get(D.effective_type(conn, b["id"]), ()))
    return out


def _in_to_sort(conn, pid: int) -> bool:
    return conn.execute(
        """SELECT 1 FROM posts p WHERE p.id = ?
             AND NOT EXISTS (SELECT 1 FROM post_collections pc WHERE pc.post_id = p.id)
             AND p.id NOT IN (SELECT post_id FROM post_marks WHERE mark = 'let_go')""", (pid,)).fetchone() is not None


def _sort_tap(conn, pid: int, tap: dict, plan: dict | None) -> str:
    """A To sort deck answer. The post must still be in To sort and the box must be one the deck may offer.
    With a plan, the answer is only noted (the newest answer per post wins) and run_plan does them in batches."""
    if not _in_to_sort(conn, pid):
        return "no longer in To sort"
    kind = tap["k"]
    box = None
    if kind == "file":
        try:
            box = int(tap.get("v"))
        except (TypeError, ValueError):
            return "unreadable"
        if box in (D.left_alone_boxes(conn) | D.hidden_boxes(conn)):
            return "left alone"
        if D.get_collection(conn, box) is None:
            return "no such box"
    if plan is not None:
        plan[pid] = (kind, box)
        return "applied"
    run_plan(conn, {pid: (kind, box)})
    return "applied"


def run_plan(conn: sqlite3.Connection, plan: dict) -> None:
    """File, ignore and skip the deck's answers: one batch per box and one for the ignored, so Recent changes on
    the PC can undo them."""
    from . import bulk as BK
    from . import sorting as SR
    by_box: dict[int, list[int]] = {}
    ignored, skipped = [], []
    for pid, (kind, box) in plan.items():
        if kind == "file":
            by_box.setdefault(box, []).append(pid)
        elif kind == "sortignore":
            ignored.append(pid)
        else:
            skipped.append(pid)
    for box, ids in by_box.items():
        name = (D.get_collection(conn, box) or {"name": "?"})["name"]
        try:
            BK.file_posts(conn, ids, box, label=f'From the phone: filed {len(ids)} into "{name}"')
        except ValueError:
            continue  # the box became Leave alone or went away meanwhile
    if ignored:
        bid = SR.ignore_posts(conn, ignored)
        if bid:
            with conn:
                conn.execute("UPDATE batches SET label = ? WHERE id = ?",
                             (f"From the phone: ignored {len(ignored)}", bid))
    if skipped:
        SR.skip(conn, skipped)


def apply(conn: sqlite3.Connection, tap: dict, plan: dict | None = None, ours: set | None = None) -> str:
    """Apply one tap. Returns "applied" or the reason it was skipped. ours: the posts whose status an earlier tap of
    this collection set; that is not a change made on the PC, so it doesn't beat a later tap."""
    from . import checks as CK
    from . import rediscover as RD
    from . import scrapbook as SB
    kind = tap.get("k")
    try:
        pid = int(tap.get("p"))
        at = int(tap.get("t"))
    except (TypeError, ValueError):
        return "unreadable"
    if kind not in KINDS:
        return "unknown kind"
    if D.get_post(conn, pid) is None:
        return "no such post"
    if conn.execute("SELECT 1 FROM merges WHERE post_id = ?", (pid,)).fetchone():
        return "merged"
    if at > time.time() + 3600:
        return "from the future"
    boxes = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
    if boxes & (D.left_alone_boxes(conn) | D.hidden_boxes(conn)):
        return "left alone"  # never on the phone, so never touched from it
    if kind in SORT_KINDS:
        return _sort_tap(conn, pid, tap, plan)
    if kind == "scrap":
        return SB.apply_tap(conn, pid, str(tap.get("v") or ""), at)
    card = get_card(conn, pid)
    newer_on_pc = (card["updated_at"] or 0) > at and pid not in (ours or ())
    if kind == "status":
        value = str(tap.get("v") or "")
        if value not in _allowed_statuses(conn, pid):
            return "status not allowed"
        if newer_on_pc and card["sources"].get("status") == "you" and card["fields"].get("status"):
            return "changed on the PC since"
        save_card(conn, pid, fields={**card["fields"], "status": value}, sources={"status": "you"})
        SB.on_status(conn, pid, value, at)
        if ours is not None:
            ours.add(pid)
        return "applied"
    if kind in ("keep", "letgo"):
        mark = conn.execute("SELECT at FROM post_marks WHERE post_id = ?", (pid,)).fetchone()
        if mark and mark[0] > at:
            return "changed on the PC since"
        RD.mark(conn, pid, "kept" if kind == "keep" else "let_go")
        return "applied"
    if kind == "wrong":
        note = " ".join(str(tap.get("v") or "").split())[:200]
        CK.raise_phone_doubt(conn, pid, note)
        return "applied"
    # right / ignore on a doubt
    try:
        fid = int(tap.get("f"))
    except (TypeError, ValueError):
        return "unreadable"
    f = CK.get_flag(conn, fid)
    if f is None or f["post_id"] != pid:
        return "no such doubt"
    if f["status"] != "open":
        return "already answered"
    if (f["created_at"] or 0) > at:
        return "changed on the PC since"
    (CK.its_right if kind == "right" else CK.ignore)(conn, fid)
    return "applied"


def collect(conn: sqlite3.Connection, project: str, *, lock=None, runner=subprocess.run) -> dict:
    """Fetch, apply and clear the phone's taps. Never raises: problems come back as {"error": ...}."""
    import contextlib
    from . import scrapbook as SB
    lock = lock or contextlib.nullcontext()
    out = {"applied": 0, "skipped": 0, "error": ""}
    if not project:
        return out
    try:
        ns = find_namespace(project, runner)
        if not ns:
            return out  # taps not set up: nothing to collect
        waiting = fetch(ns, runner)
    except Exception as e:  # noqa: BLE001 - offline or wrangler signed out: the next publish tries again
        out["error"] = str(e)
        return out
    newest, scraps = 0, 0
    plan: dict = {}
    ours: set[int] = set()
    with lock:
        for w in sorted(waiting, key=lambda w: int(w["tap"].get("t") or 0) if str(w["tap"].get("t") or "").isdigit() else 0):
            try:
                res = apply(conn, w["tap"], plan, ours)
            except Exception as e:  # noqa: BLE001 - one bad tap never stops the others
                res = f"failed: {e}"
            if res == "applied":
                out["applied"] += 1
                scraps += w["tap"].get("k") == "scrap" or str(w["tap"].get("v")) in SB.DONE
            else:
                out["skipped"] += 1
            try:
                newest = max(newest, int(w["tap"].get("t") or 0))
            except (TypeError, ValueError):
                pass
        try:
            run_plan(conn, plan)
        except Exception as e:  # noqa: BLE001 - the other taps are in; the deck shows these posts again
            out["error"] = f"To sort answers: {e}"
        if scraps:  # a reason to publish by itself (auto_publish.py)
            D.set_state(conn, SB.WAITING, str(scraps))
        if newest:
            old = D.get_state(conn, STATE)
            prev = int(old["value"]) if old and str(old["value"]).isdigit() else 0
            D.set_state(conn, STATE, str(max(prev, newest)))
    try:
        clear(ns, [w["key"] for w in waiting if w["key"]], runner)
    except Exception as e:  # noqa: BLE001 - applied twice next time is harmless (same values)
        out["error"] = str(e)
    return out


def seen(conn: sqlite3.Connection) -> int:
    """The newest tap the PC has taken in (the phone stops showing older ones as waiting)."""
    st = D.get_state(conn, STATE)
    return int(st["value"]) if st and str(st["value"]).isdigit() else 0
