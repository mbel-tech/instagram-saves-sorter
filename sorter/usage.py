"""Claude credits used: tokens per day, recorded from every Claude reply.

Recording is switched on by the program that runs (the web app, `understand`, `tag`, `sync`) with enable(db_path);
until then nothing is written, so tests and one-off scripts never touch a real library.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import date, datetime
from pathlib import Path

_db: Path | None = None
_lock = threading.Lock()


def enable(db_path: Path | None) -> None:
    global _db
    _db = Path(db_path) if db_path else None


def _n(usage, name: str) -> int:
    v = getattr(usage, name, None)
    if v is None and isinstance(usage, dict):
        v = usage.get(name)
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def searches_of(usage) -> int:
    stu = getattr(usage, "server_tool_use", None)
    if stu is None and isinstance(usage, dict):
        stu = usage.get("server_tool_use")
    return _n(stu, "web_search_requests") if stu is not None else 0


def record(model: str, usage, *, day: str | None = None, db_path: Path | None = None) -> None:
    """Add one reply's usage. Never raises: counting credits must not fail a post."""
    path = db_path or _db
    if path is None or usage is None:
        return
    inp = _n(usage, "input_tokens") + _n(usage, "cache_creation_input_tokens") + _n(usage, "cache_read_input_tokens")
    out = _n(usage, "output_tokens")
    day = day or date.today().isoformat()
    try:
        with _lock:
            conn = sqlite3.connect(path, timeout=30)
            try:
                with conn:
                    conn.execute(
                        """INSERT INTO claude_usage (day, model, input_tokens, output_tokens, searches, requests)
                           VALUES (?, ?, ?, ?, ?, 1)
                           ON CONFLICT(day, model) DO UPDATE SET input_tokens = input_tokens + excluded.input_tokens,
                             output_tokens = output_tokens + excluded.output_tokens,
                             searches = searches + excluded.searches, requests = requests + 1""",
                        (day, model or "", inp, out, searches_of(usage)))
            finally:
                conn.close()
    except sqlite3.Error:
        pass


def month_total(conn: sqlite3.Connection, prices: dict, today: date | None = None) -> dict:
    month = (today or date.today()).strftime("%Y-%m")
    row = conn.execute("SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
                       "COALESCE(SUM(searches),0), COALESCE(SUM(requests),0) FROM claude_usage WHERE day LIKE ?",
                       (month + "-%",)).fetchone()
    inp, out, searches, requests = row
    cost = inp / 1e6 * prices["price_input"] + out / 1e6 * prices["price_output"] + searches * prices["price_search"]
    return {"month": datetime.strptime(month, "%Y-%m").strftime("%B %Y"), "input_tokens": inp,
            "output_tokens": out, "searches": searches, "requests": requests, "cost": cost}
