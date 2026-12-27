"""Tidy names: spot city, country and tag spellings that mean the same thing ("Milan", "Milano", "milan") and offer
to use one for all. Accepting rewrites the cards as one undoable change and remembers the choice (aliases), which
every later read uses. Saying "Not the same" is remembered too.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter

from . import db as D
from .cards import get_card, save_card

FIELDS = ("city", "country", "tags")
SAME_CITY_KM = 10


def fold(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold().strip()


def squash(s) -> str:
    return re.sub(r"[\W_]+", "", fold(s))


def close(a: str, b: str) -> bool:
    """One letter apart for short words, two for long ones, starting the same."""
    a, b = squash(a), squash(b)
    if a == b:
        return True
    if not a or not b or a[0] != b[0] or abs(len(a) - len(b)) > 2:
        return False
    n = min(len(a), len(b))
    limit = 0 if n < 5 else 1 if n < 8 else 2
    if limit == 0:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= limit


def _values(conn, field: str) -> Counter:
    alone = D.left_alone_posts(conn)
    c: Counter = Counter()
    for pid, raw, tags in conn.execute("SELECT post_id, fields, tags FROM cards "
                                       "WHERE post_id NOT IN (SELECT post_id FROM merges)"):
        if pid in alone:
            continue
        if field == "tags":
            for t in (tags or "").split(","):
                if t.strip():
                    c[t.strip()] += 1
        else:
            try:
                v = (json.loads(raw or "{}") or {}).get(field)
            except ValueError:
                v = None
            if isinstance(v, str) and v.strip():
                c[" ".join(v.split())] += 1
    return c


def find_groups(conn: sqlite3.Connection, field: str) -> list[list[tuple[str, int]]]:
    """Groups of spellings that look like one name, most used first."""
    counts = _values(conn, field)
    names = sorted(counts, key=lambda v: (-counts[v], v))
    parent = {v: v for v in names}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    buckets: dict[str, list[str]] = {}
    for v in names:
        buckets.setdefault(squash(v)[:2], []).append(v)
    for vs in buckets.values():
        for i, a in enumerate(vs):
            for b in vs[i + 1:]:
                if root(a) != root(b) and close(a, b):
                    parent[root(b)] = root(a)
    if field == "city":  # spellings in different languages that the map puts at the same place
        from . import about as AB
        where = {}
        for a in names[:400]:
            p = AB.city_coords(conn, a)
            if p:
                where[a] = p
        placed = list(where)
        for i, a in enumerate(placed):
            for b in placed[i + 1:]:
                if root(a) != root(b) and AB.km(where[a][0], where[a][1], where[b][0], where[b][1]) <= SAME_CITY_KM:
                    parent[root(b)] = root(a)
    groups: dict[str, list[str]] = {}
    for v in names:
        groups.setdefault(root(v), []).append(v)
    return [[(v, counts[v]) for v in g] for g in groups.values() if len(g) > 1]


def _key(variants) -> str:
    return json.dumps(sorted({fold(v) for v in variants}), ensure_ascii=False)


def refresh(conn: sqlite3.Connection) -> int:
    """Look for new groups; a group you answered before isn't asked again. Returns how many are open."""
    now = int(time.time())
    with conn:
        conn.execute("DELETE FROM name_merges WHERE status = 'open'")
        for field in FIELDS:
            for g in find_groups(conn, field):
                conn.execute("INSERT OR IGNORE INTO name_merges (field, variants, created_at) VALUES (?, ?, ?)",
                             (field, _key(v for v, _ in g), now))
    return len(suggestions(conn))


def suggestions(conn: sqlite3.Connection) -> list[dict]:
    """Open suggestions with today's counts: [{id, field, variants: [(value, n)], pick}]."""
    out = []
    current = {f: None for f in FIELDS}
    for r in conn.execute("SELECT * FROM name_merges WHERE status = 'open' ORDER BY id"):
        if current[r["field"]] is None:
            current[r["field"]] = {_key(v for v, _ in g): g for g in find_groups(conn, r["field"])}
        g = current[r["field"]].get(r["variants"])
        if g:
            out.append({"id": r["id"], "field": r["field"], "variants": g, "pick": g[0][0], "key": r["variants"],
                        "label": {"city": "City", "country": "Country", "tags": "Tag"}[r["field"]]})
    return out


def accept(conn: sqlite3.Connection, merge_id: int, canonical: str) -> int | None:
    """Use `canonical` for every spelling in the group: one undoable change. Returns the batch id."""
    from . import bulk as BK
    r = conn.execute("SELECT * FROM name_merges WHERE id = ?", (merge_id,)).fetchone()
    if r is None:
        raise ValueError("No such suggestion.")
    field = r["field"]
    group = {_key(v for v, _ in g): g for g in find_groups(conn, field)}.get(r["variants"])
    if not group:
        raise ValueError("Those spellings have changed since; look again.")
    variants = [v for v, _ in group]
    if canonical not in variants:
        raise ValueError("Pick one of the spellings.")
    wrong = {v for v in variants if v != canonical}
    steps = []
    for pid, raw, tags in conn.execute("SELECT post_id, fields, tags FROM cards").fetchall():
        card = get_card(conn, pid)
        if field == "tags":
            have = [t.strip() for t in (tags or "").split(",") if t.strip()]
            if not any(t in wrong for t in have):
                continue
            new, seen = [], set()
            for t in have:
                t = canonical if t in wrong else t
                if t.casefold() not in seen:
                    seen.add(t.casefold())
                    new.append(t)
            save_card(conn, pid, tags=", ".join(new))
            steps.append({"op": "tags", "post": pid, "before": card["tags"]})
        else:
            v = card["fields"].get(field)
            if isinstance(v, str) and " ".join(v.split()) in wrong:
                save_card(conn, pid, fields={**card["fields"], field: canonical},
                          sources={field: card["sources"].get(field) or "you"})
                steps.append({"op": "field", "post": pid, "field": field, "before": v,
                              "source": card["sources"].get(field) or "you"})
    with conn:
        for v in wrong:
            conn.execute("INSERT OR REPLACE INTO aliases (field, variant, canonical) VALUES (?, ?, ?)",
                         (field, fold(v), canonical))
        conn.execute("UPDATE name_merges SET status = 'accepted' WHERE id = ?", (merge_id,))
    steps += [{"op": "alias", "field": field, "variant": fold(v)} for v in wrong]
    return BK.new_batch(conn, "tidy", f'Used "{canonical}" for {", ".join(sorted(wrong))}', steps)


def decline(conn: sqlite3.Connection, merge_id: int) -> None:
    with conn:
        conn.execute("UPDATE name_merges SET status = 'declined' WHERE id = ?", (merge_id,))


def apply_queued(conn: sqlite3.Connection, item: dict) -> str:
    """One answer about spellings queued on Needs a look. The group is found by its spellings, not its id: looking
    for spellings again gives the groups new ids."""
    r = conn.execute("SELECT id FROM name_merges WHERE field = ? AND variants = ? AND status = 'open'",
                     (item["field"], item["key"])).fetchone()
    if r is None:
        raise ValueError("Those spellings were already settled, or have changed since.")
    if item["do"] == "name_decline":
        decline(conn, r[0])
        return "Kept different spellings apart"
    accept(conn, r[0], str(item["value"]))
    return f'Used "{item["value"]}" for all'


def apply_aliases(conn: sqlite3.Connection, fields: dict, tags: str) -> tuple[dict, str]:
    """A fresh read's city, country and tags, with the spellings you chose before."""
    rows = conn.execute("SELECT field, variant, canonical FROM aliases").fetchall()
    if not rows:
        return fields, tags
    al = {(r[0], r[1]): r[2] for r in rows}
    out = dict(fields)
    for f in ("city", "country"):
        v = out.get(f)
        if isinstance(v, str) and (f, fold(" ".join(v.split()))) in al:
            out[f] = al[(f, fold(" ".join(v.split())))]
    new, seen = [], set()
    for t in (tags or "").split(","):
        t = t.strip()
        if not t:
            continue
        t = al.get(("tags", fold(t)), t)
        if t.casefold() not in seen:
            seen.add(t.casefold())
            new.append(t)
    return out, ", ".join(new)
