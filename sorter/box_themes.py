"""Boxes with a similar theme: two DIY boxes, a handful of AI boxes, "Woodworking" next to "DIY". Found from what
the library already knows, with no Claude call and nothing new to install:

- names: the two names share a meaning word ("DIY ideas" and "Fai da te", "AI tools" and "AI"), through the
  word list in names.py;
- tags: the posts in the two boxes carry the same tags (cosine of their tag counts, with tags that every box has,
  like "inspiration", counting less);
- a name in the other box's tags: "Woodworking" is a tag on many posts of the DIY box;
- shared posts: most posts of the smaller box are in the other one too.

Each suggestion is a group: the box to keep and the boxes that could join it. Nothing changes until you press a
button: Merge (the merge in box_merge.py, undoable), Move inside (the box becomes a sub-box) or Keep apart
(remembered, never offered again).

Never looked at: Leave alone and hidden boxes, boxes inside them, and posts that are in any of them (their tags are
not read). Boxes that are already offered as "the same box" by box_merge are left to that list.
"""
from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter, defaultdict

from . import box_merge as BM
from . import db as D
from . import names as N

# Words that say nothing about a theme: "AI tools" and "Garden tools" are not alike.
GENERIC = {N.name_key(w) for w in (
    "and e ed og of the a an di da del della dei degli per for til my mine mio miei mie i il la le lo gli "
    "stuff thing things stuff cosa roba other others altro altri altre misc varie vari new best top good nice "
    "idea ideas tip tips trick tricks inspo inspiration ispirazione list lists video videos reel reels post "
    "posts save saved saves tool tools tutorial tutorials guide how to love fav favourite favorite"
).split()}

TAG_SIMILAR = 0.4  # cosine of the two boxes' tag counts
MIN_TAGGED = 3  # a box needs this many tagged posts before its tags are compared
NAME_IN_TAGS = 0.3  # the other box's name is a tag on at least this share of a box's tagged posts
SHARED = 0.6  # share of the smaller box's posts that are in the other box too
MIN_SHARED = 3


def theme_words(name: str) -> set[str]:
    """Meaning words of a name: "DIY ideas and tutorials" and "Fai da te" both give {"craft"}."""
    words = re.sub(r"\bfai da te\b", "diy", N.name_key(name)).split()
    return {N.concept_key(w) for w in words if w not in GENERIC and len(w) > 1}


def _tag_key(tag: str) -> str:
    return N.concept_key(tag)


def _boxes(conn: sqlite3.Connection) -> tuple[list[dict], set[int]]:
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    boxes = [b for b in D.flat_boxes(conn) if b["id"] not in off]  # flat_boxes leaves hidden boxes out too
    for b in boxes:
        b["name"] = b["path"].split(" > ")[-1]
        b["parent_id"] = BM._parent(conn, b["id"])
    return boxes, off


def _members(conn: sqlite3.Connection, ids: set[int], off: set[int]) -> dict[int, set[int]]:
    """Posts of each box, leaving out any post that is also in a Leave alone or hidden box, and merged posts."""
    touching_off = {r[0] for r in conn.execute("SELECT post_id, collection_id FROM post_collections")
                    if r[1] in off}
    merged = {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    out: dict[int, set[int]] = defaultdict(set)
    for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections"):
        if cid in ids and pid not in touching_off and pid not in merged:
            out[cid].add(pid)
    return out


def _tags(conn: sqlite3.Connection, posts: set[int]) -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for pid, tags in conn.execute("SELECT post_id, tags FROM cards WHERE tags != ''"):
        if pid in posts:
            keys = {_tag_key(t) for t in tags.split(",") if t.strip()}
            keys.discard("")
            if keys:
                out[pid] = keys
    return out


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def _is_inside(by_id: dict[int, dict], inner: int, outer: int) -> bool:
    seen, cur = set(), by_id.get(inner, {}).get("parent_id")
    while cur and cur not in seen:
        if cur == outer:
            return True
        seen.add(cur)
        cur = by_id.get(cur, {}).get("parent_id")
    return False


def _shown(word: str, *names: str) -> str:
    """The word as one of the names writes it ("DIY", not the word-list key "craft")."""
    for name in names:
        for w in re.findall(r"[\w']+", name):
            if N.concept_key(w) == word:
                return w
    return word


def pairs(conn: sqlite3.Connection) -> dict[tuple[int, int], list[str]]:
    """{(a, b): reasons} for every pair of boxes that look alike in theme (a < b)."""
    BM.ensure_table(conn)
    boxes, off = _boxes(conn)
    by_id = {b["id"]: b for b in boxes}
    members = _members(conn, set(by_id), off)
    tags_of = _tags(conn, set().union(*members.values()) if members else set())
    not_same = {(r[0], r[1]) for r in conn.execute("SELECT a, b FROM box_not_same")}
    same = {BM._pair(p["keep"]["id"], p["goes"]["id"]) for p in BM.find(conn)}

    # Tag profiles: how many of a box's tagged posts carry each tag, weighted down for tags most boxes have.
    counts: dict[int, Counter] = {}
    tagged: dict[int, int] = {}
    for cid, posts in members.items():
        c: Counter = Counter()
        n = 0
        for pid in posts:
            if pid in tags_of:
                n += 1
                c.update(tags_of[pid])
        if n:
            counts[cid], tagged[cid] = c, n
    spread = Counter(t for c in counts.values() for t in c)
    nboxes = max(len(counts), 1)
    profile = {cid: {t: v * math.log(1 + nboxes / spread[t]) for t, v in c.items()} for cid, c in counts.items()}

    out: dict[tuple[int, int], list[str]] = {}
    ids = sorted(by_id)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            x, y = by_id[a], by_id[b]
            p = (a, b)
            if p in not_same or p in same:
                continue
            if _is_inside(by_id, a, b) or _is_inside(by_id, b, a):
                continue  # a box and a box inside it: already together
            if x["parent_id"] and y["parent_id"] and x["parent_id"] != y["parent_id"]:
                continue  # "Milan > Restaurants" and "Rome > Restaurants" belong where they are
            if x["type"] not in ("none", y["type"]) and y["type"] != "none":
                continue  # a places box and a shopping box never become one
            reasons = []
            shared_words = theme_words(x["name"]) & theme_words(y["name"])
            if shared_words:
                w = sorted(shared_words)[0]
                reasons.append(f'both names say "{_shown(w, x["name"], y["name"])}"')
            for box, other in ((x, y), (y, x)):
                n = tagged.get(box["id"], 0)
                if n >= MIN_TAGGED and not shared_words:
                    hit = [w for w in theme_words(other["name"]) if counts[box["id"]][w] / n >= NAME_IN_TAGS]
                    if hit:
                        share = counts[box["id"]][hit[0]] / n
                        reasons.append(f'{round(share * 100)}% of the posts in {box["path"]} are tagged '
                                       f'"{_shown(hit[0], other["name"])}"')
            if tagged.get(a, 0) >= MIN_TAGGED and tagged.get(b, 0) >= MIN_TAGGED:
                sim = _cosine(profile[a], profile[b])
                if sim >= TAG_SIMILAR:
                    top = [t for t, _ in (counts[a] & counts[b]).most_common(3)]
                    reasons.append("their posts have the same tags (" + ", ".join(top) + ")")
            ma, mb = members.get(a, set()), members.get(b, set())
            both = len(ma & mb)
            small = min(len(ma), len(mb))
            if both >= MIN_SHARED and small and both / small >= SHARED:
                reasons.append(f"{both} of the {small} posts in the smaller box are in both")
            if reasons:
                out[p] = reasons
    return out


def _keeper_score(b: dict, degree: int):
    """The box to keep: the most connected, then a top box, then the plainer name ("AI" over "AI tools"), then
    the bigger one, then one from Instagram."""
    return (degree, b["parent_id"] is None, -len(theme_words(b["name"])), b["count"], b["source"] == "instagram",
            -b["id"])


def find(conn: sqlite3.Connection) -> list[dict]:
    """[{"keep": box, "join": [{"box": box, "why": [...], "merge": bool, "move": bool, "swap": bool}]}].
    Each box shows up in one group at most."""
    found = pairs(conn)
    if not found:
        return []
    boxes, _ = _boxes(conn)
    by_id = {b["id"]: b for b in boxes}
    near: dict[int, dict[int, list[str]]] = defaultdict(dict)
    for (a, b), why in found.items():
        near[a][b] = why
        near[b][a] = why
    used: set[int] = set()
    groups = []
    while True:
        free = [c for c in near if c not in used and any(o not in used for o in near[c])]
        if not free:
            break
        keep_id = max(free, key=lambda c: _keeper_score(by_id[c], sum(o not in used for o in near[c])))
        keep = by_id[keep_id]
        join = []
        for o, why in sorted(near[keep_id].items(), key=lambda kv: by_id[kv[0]]["path"].casefold()):
            if o in used:
                continue
            box = by_id[o]
            join.append({"box": box, "why": why,
                         "merge": BM._can_go(conn, box) and not BM.why_not(conn, keep_id, o),
                         "swap": not BM._can_go(conn, box) and BM._can_go(conn, keep),
                         "move": box["parent_id"] != keep_id and not _is_inside(by_id, keep_id, o)})
            used.add(o)
        used.add(keep_id)
        groups.append({"keep": keep, "join": join})
    return sorted(groups, key=lambda g: g["keep"]["path"].casefold())


def move_inside(conn: sqlite3.Connection, box_id: int, into_id: int) -> None:
    """Make box_id a sub-box of into_id. Refused for Leave alone and hidden boxes, on either side."""
    if box_id == into_id:
        raise ValueError("Pick two different boxes.")
    if D.get_collection(conn, box_id) is None or D.get_collection(conn, into_id) is None:
        raise ValueError("That box doesn't exist any more.")
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    if box_id in off or into_id in off:
        raise ValueError("Leave alone and hidden boxes are never moved by a suggestion.")
    try:
        D.move_box(conn, box_id, into_id)
    except sqlite3.IntegrityError as e:
        raise ValueError("There is already a box with that name inside it. Merge them instead.") from e
