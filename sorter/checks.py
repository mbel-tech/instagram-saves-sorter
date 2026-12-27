"""Needs a look: every automatic doubt about a post, kept in one table with one-tap answers.

Each check looks only at what is already stored (no network). It runs after each read, after you change a card
or a post's boxes, and once over everything when this version is first started. A doubt is a row in `flags`,
unique per (post, check, field):

- open        shown on the Needs a look page
- resolved    you answered ("It's right", Fix, Move), or the doubt went away by itself
- ignored     you said Ignore

A closed flag stays closed unless the value it was raised about changes (value_seen). Posts that are merged into
another, or that sit in a box marked Leave alone, never get flags.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

from . import db as D
from .cards import get_card, save_card
from .extract import PRIMARY
from .types import TYPES

KINDS = {
    "address_differs": "Address differs from the map",
    "address_not_found": "Address not found",
    "may_be_closed": "May be closed for good",
    "vote_unsure": "Comments disagree on the name",
    "wrong_box": "Maybe in the wrong box",
    "no_name": "Nothing to call it",
    "wrong_city": "Pin in another city",
    "no_city": "A place with no city",
    "date_early": "Date may be a year off",
    "no_pin": "Event venue not on the map",
    "pick_match": "Which one is it?",
    "phone_wrong": "You said it's wrong (from the phone)",
    "several_things": "Several things in one post",
}
# Raised by look-ups, not by compute(): sync_flags leaves them alone.
RAISED = {"pick_match", "phone_wrong"}
COMPUTED = tuple(k for k in KINDS if k not in RAISED)
# Shown on the PC only, never sent to the phone dashboard.
PC_ONLY = {"several_things"}
EARLY_DAYS = 180
COLLAPSE_OVER = 200


def _skip(conn: sqlite3.Connection, pid: int, alone: set[int] | None = None) -> bool:
    if conn.execute("SELECT 1 FROM merges WHERE post_id = ?", (pid,)).fetchone():
        return True
    alone = D.left_alone_boxes(conn) if alone is None else alone
    mine = {r[0] for r in conn.execute("SELECT collection_id FROM post_collections WHERE post_id = ?", (pid,))}
    return bool(mine & alone)


def _typed_boxes(conn, pid) -> list[tuple[dict, str]]:
    out = []
    for b in D.boxes_for_post(conn, pid):
        t = D.effective_type(conn, b["id"])
        if t != "none":
            out.append((b, t))
    return out


def _move_target(conn, analysis, stype: str, inside: set[int], alone: set[int]) -> dict | None:
    boxes = [b for b in D.flat_boxes(conn) if b["id"] not in inside and b["id"] not in alone]
    named = [b for b in boxes if analysis["suggested_box"] and b["path"] == analysis["suggested_box"]
             and D.effective_type(conn, b["id"]) == stype]
    typed = [b for b in boxes if D.effective_type(conn, b["id"]) == stype]
    pick = (named or typed or [None])[0]
    return {"id": pick["id"], "path": pick["path"]} if pick else None


def compute(conn: sqlite3.Connection, pid: int, alone: set[int] | None = None) -> dict:
    """{(check, field): (message, detail, value_seen)} for one post, as things stand now."""
    alone = D.left_alone_boxes(conn) if alone is None else alone
    if _skip(conn, pid, alone):
        return {}
    a = conn.execute("SELECT * FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
    if a is None:
        return {}
    found = {}
    card = get_card(conn, pid)
    stype = a["suggested_type"] if a["suggested_type"] in TYPES else "none"
    typed = _typed_boxes(conn, pid)

    # Comments disagree on the name.
    try:
        vote = json.loads(a["comment_vote"]) if a["comment_vote"] else None
    except ValueError:
        vote = None
    if vote and vote.get("unsure") and vote.get("answers"):
        field = PRIMARY.get(stype, "name")
        answers = [[str(x[0]), int(x[1])] for x in vote["answers"][:4]]
        said = ", ".join(f'"{n}" ({c})' for n, c in answers)
        found[("vote_unsure", field)] = (f"The author doesn't say, and the comments disagree: {said}.",
                                         {"answers": [n for n, _ in answers], "field": field},
                                         json.dumps(answers, ensure_ascii=False))

    # Maybe in the wrong box: in typed boxes, but read as something none of them is for.
    if typed and stype != "none" and stype not in {t for _, t in typed}:
        inside = {b["id"] for b, _ in typed}
        target = _move_target(conn, a, stype, inside, alone)
        here = ", ".join(f'"{b["name"]}"' for b, _ in typed)
        label = TYPES[stype].label
        found[("wrong_box", "")] = (f"In {here} but reads like {label}.",
                                    {"type": stype, "target": target, "from": sorted(inside)},
                                    f"{stype}|{sorted(inside)}")

    # The address check (OpenStreetMap, then the web).
    from . import placecheck as PC
    pc = PC.current_check(conn, pid)
    if pc and pc["status"] == "differs":
        found[("address_differs", "address")] = (
            f"Found at another address: {pc['found_address']}." if pc["found_address"] else
            "Found, but at another address.",
            {"found": pc["found_address"] or "", "url": pc["url"] or "", "source": pc["source"] or "",
             "field": "address"}, pc["query"])
    elif pc and pc["status"] == "not_found":
        found[("address_not_found", "address")] = ("Not found on OpenStreetMap or the web.",
                                                   {"field": "address", "note": pc["note"] or ""}, pc["query"])
    elif pc and pc["status"] == "closed":
        found[("may_be_closed", "")] = ("This place may be closed for good." + (f" {pc['note']}" if pc["note"] else ""),
                                        {"url": pc["url"] or "", "source": pc["source"] or ""}, pc["query"])

    _place_checks(conn, pid, a, card, stype, typed, found)
    _event_checks(conn, pid, found)

    # Several things in one post: each one goes into its own box (sorter/split.py).
    from . import split as SP
    several = False
    if SP.waiting(conn, pid) and not SP.is_off(conn, pid):
        steps = SP.plan(conn, pid)
        several = True
        you = SP.asked(conn, pid)
        # A gift guide already in its Shopping box has its products as entries: nothing more to split.
        only_products = steps and all(s["kind"] == "shopping" for s in steps) and PR_has(conn, pid) and \
            all(s["box"] and s["box"]["id"] in {b["id"] for b, _ in typed} for s in steps)
        if you or not only_products:
            names = ", ".join(f'"{s["name"]}"' for s in steps)
            msg = (f"Mentions {len(steps)} things: {names}." if len(steps) > 1 else
                   f"You said this post mentions several things. Found so far: {names or 'none'}. "
                   "Add the missing ones below.")
            found[("several_things", "")] = (
                msg, {"n": len(steps), "plan": steps, "you": you},
                "|".join(f'{s["kind"]}:{s["name"]}' for s in steps) + ("|you" if you else ""))

    # Nothing to call it: in a typed box that matches what it was read as, but the main field is empty.
    # A shopping post listing its products (a gift guide, a carousel) names them there instead.
    from . import products as PR
    for b, t in typed:
        if t != stype:
            continue
        if t in PR.PRODUCT_TYPES and PR.has_named(conn, pid):
            break
        if several:  # names its things in the list instead
            break
        field = PRIMARY.get(t)
        if field and not str(card["fields"].get(field) or "").strip() and ("vote_unsure", field) not in found:
            flabel = next((f.label for f in TYPES[t].fields if f.key == field), field)
            found[("no_name", field)] = (f"{TYPES[t].label}, but its {flabel.lower()} is empty.",
                                         {"field": field, "label": flabel}, "")
            break
    return found


def PR_has(conn, pid: int) -> bool:
    from . import products as PR
    return PR.has_named(conn, pid)


def _is_place(stype: str, typed) -> bool:
    return stype == "places" or any(t == "places" for _, t in typed)


def _place_checks(conn, pid, a, card, stype, typed, found) -> None:
    """Pin in another city than the card or the box says; a place with a name but no city, or the reverse."""
    from . import about as AB
    if not _is_place(stype, typed):
        return
    f = card["fields"]
    name, city = str(f.get("name") or "").strip(), str(f.get("city") or "").strip()
    country = str(f.get("country") or "").strip()
    abouts = AB.abouts_for_post(conn, pid)
    in_place_box = any(t == "places" for _, t in typed)  # posts still in To sort aren't nagged about basics
    if in_place_box and name and not city:
        suggest = next((x["about"]["city"] for x in abouts if x["about"].get("city")), "")
        found[("no_city", "city")] = ("A place with a name but no city.",
                                      {"field": "city", "label": "City", "suggest": suggest}, name)
    lat, lon = AB.num(f.get("lat")), AB.num(f.get("lon"))
    if lat is None or lon is None:
        return
    known = AB.city_coords(conn, city, country) if city else None
    where = country or (known[2] if known else "")
    if not where:
        pc = conn.execute("SELECT found_address FROM place_checks WHERE post_id = ?", (pid,)).fetchone() \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'place_checks'").fetchone() else None
        where = (pc[0] or "").rsplit(",", 1)[-1].strip() if pc and pc[0] else ""
    msgs = []
    if known:
        d = AB.km(lat, lon, known[0], known[1])
        if d > AB.NEAR_KM:
            msgs.append(f"The pin is {d:.0f} km from {city}, the city on the card.")
    wrong_boxes = []
    if abouts:
        verdicts = [(x, AB.fits(x["about"], lat, lon, where)) for x in abouts]
        if not any(v is True for _, v in verdicts) and any(v is False for _, v in verdicts):
            wrong_boxes = [x for x, v in verdicts if v is False]
            names = ", ".join(f'"{x["box"]["name"]}" ({AB.label(x["about"])})' for x in wrong_boxes)
            msgs.append(f"It's in {names}, but the pin is somewhere else.")
    if not msgs:
        return
    mine = {b["id"] for b in D.boxes_for_post(conn, pid)}
    target = AB.box_about_here(conn, lat, lon, where, skip=mine)
    found[("wrong_city", "city")] = (" ".join(msgs), {
        "field": "city", "label": "City", "target": target,
        "from": sorted({x["box"]["id"] for x in wrong_boxes})},
        f"{lat:.4f},{lon:.4f}|{AB.norm(city)}|{sorted(mine)}")


def _event_checks(conn, pid, found) -> None:
    """A date more than 180 days before the post was saved (probably next year's), and venues the map can't find."""
    from datetime import date, datetime, timezone
    from . import about as AB
    saved = conn.execute("SELECT saved_at FROM posts WHERE id = ?", (pid,)).fetchone()[0] or 0
    ts = saved // 1000 if saved > 100_000_000_000 else saved
    saved_day = datetime.fromtimestamp(ts, tz=timezone.utc).date() if ts else None
    for ev in conn.execute("SELECT * FROM events WHERE post_id = ? ORDER BY start_date, id", (pid,)).fetchall():
        try:
            start = date.fromisoformat(str(ev["start_date"])[:10])
        except ValueError:
            continue
        if saved_day and (saved_day - start).days > EARLY_DAYS:
            nxt = _next_year(start)
            what = ev["title"] or ev["place"] or "The event"
            found[("date_early", f"event:{ev['start_date']}")] = (
                f"{what} is dated {start.isoformat()}, more than {EARLY_DAYS} days before you saved the post "
                f"on {saved_day.isoformat()}. It was probably meant for {nxt.year}.",
                {"start": ev["start_date"], "next": nxt.isoformat(), "year": nxt.year}, ev["start_date"])
        if ev["kind"] in ("guest_spot", "market") and ev["lat"] is None and ev["place"]:
            q = _venue_query(ev)
            if AB.place_lookup_failed(conn, q):
                found[("no_pin", f"event:{ev['start_date']}")] = (
                    f"Couldn't find {ev['place']} on the map, so it's not on the phone map.", {"query": q}, q)


def _next_year(d):
    try:
        return d.replace(year=d.year + 1)
    except ValueError:  # 29 February
        return d.replace(year=d.year + 1, day=28)


def _venue_query(ev) -> str:
    return ", ".join(str(ev[k]).strip() for k in ("place", "city", "country") if str(ev[k] or "").strip())


def raise_choice(conn: sqlite3.Connection, pid: int, kind: str, options: list[dict], query: str) -> None:
    """A look-up found several plausible matches: ask which one (up to three)."""
    opts = [{k: str(o.get(k) or "") for k in ("ref", "title", "year", "kind", "creator", "writer")} for o in options[:3]]
    what = "film or series" if kind == "films_tv" else "book"
    shown = "; ".join(" ".join(x for x in (o["title"], f"({o['year']})" if o["year"] else "",
                                         o["creator"] or o["writer"]) if x) for o in opts)
    sync_flags(conn, pid, {("pick_match", "title"): (f"More than one {what} has this title: {shown}.",
                                                     {"kind": kind, "options": opts, "field": "title",
                                                      "label": "Title"}, query)}, checks=("pick_match",))


def raise_phone_doubt(conn: sqlite3.Connection, pid: int, note: str = "") -> None:
    """You tapped "This is wrong" on the phone: it waits here for a closer look on the PC."""
    msg = "You tapped \"This is wrong\" on your phone." + (f" Your note: {note}" if note else "")
    sync_flags(conn, pid, {("phone_wrong", ""): (msg, {"note": note}, str(int(time.time())))}, checks=("phone_wrong",))


def pick_match(conn: sqlite3.Connection, flag_id: int, index: int) -> None:
    from . import catalogue as CT
    f = get_flag(conn, flag_id)
    if f is None or f["check"] != "pick_match":
        raise ValueError("No such doubt.")
    opts = f["detail"].get("options") or []
    if not 0 <= index < len(opts):
        raise ValueError("Pick one of the matches.")
    CT.fill(conn, f["post_id"], opts[index], f["detail"].get("kind") or "films_tv")
    _close(conn, flag_id, "resolved")


def split(conn: sqlite3.Connection, flag_id: int, pins: dict | None = None, chosen: dict | None = None) -> dict:
    """Split the post: each thing it mentions goes into its own box (one change, undoable). chosen: {idx: box id}
    you picked in the panel."""
    from . import split as SP
    f = get_flag(conn, flag_id)
    if f is None or f["check"] != "several_things":
        raise ValueError("No such doubt.")
    res = SP.apply(conn, f["post_id"], pins, chosen)
    _close(conn, flag_id, "resolved")
    run_checks(conn, f["post_id"])
    return res


def mark_closed(conn: sqlite3.Connection, flag_id: int) -> None:
    """You agree the place has closed: its status becomes "closed" (yours) and the doubt closes."""
    f = get_flag(conn, flag_id)
    if f is None or f["check"] != "may_be_closed":
        raise ValueError("No such doubt.")
    card = get_card(conn, f["post_id"])
    save_card(conn, f["post_id"], fields={**card["fields"], "status": "closed"}, sources={"status": "you"})
    _close(conn, flag_id, "resolved")


def next_year(conn: sqlite3.Connection, flag_id: int) -> None:
    """Move the event's dates one year on."""
    from datetime import date
    f = get_flag(conn, flag_id)
    if f is None or f["check"] != "date_early":
        raise ValueError("No such doubt.")
    start = f["detail"].get("start")
    rows = conn.execute("SELECT id, start_date, end_date FROM events WHERE post_id = ? AND start_date = ?",
                        (f["post_id"], start)).fetchall()
    if not rows:
        raise ValueError("That date has already changed.")
    with conn:
        for r in rows:
            new_start = _next_year(date.fromisoformat(r["start_date"][:10])).isoformat()
            new_end = r["end_date"]
            try:
                new_end = _next_year(date.fromisoformat(str(r["end_date"])[:10])).isoformat() if r["end_date"] else r["end_date"]
            except ValueError:
                pass
            conn.execute("UPDATE events SET start_date = ?, end_date = ? WHERE id = ?", (new_start, new_end, r["id"]))
    _close(conn, flag_id, "resolved")


def sync_flags(conn: sqlite3.Connection, pid: int, found: dict, now: int | None = None,
               checks: tuple[str, ...] = COMPUTED) -> None:
    """Write what compute() found. Open flags that no longer apply close by themselves."""
    now = int(now if now is not None else time.time())
    marks = ",".join("?" * len(checks))
    existing = {(r["check"], r["field"]): dict(r) for r in conn.execute(
        f'SELECT * FROM flags WHERE post_id = ? AND "check" IN ({marks})', (pid, *checks))}
    with conn:
        for key, (message, detail, seen) in found.items():
            old = existing.get(key)
            d = json.dumps(detail, ensure_ascii=False)
            if old is None:
                conn.execute('INSERT INTO flags (post_id, "check", field, message, detail, value_seen, created_at) '
                             "VALUES (?, ?, ?, ?, ?, ?, ?)", (pid, key[0], key[1], message, d, seen, now))
            elif old["status"] == "open":
                conn.execute("UPDATE flags SET message = ?, detail = ?, value_seen = ? WHERE id = ?",
                             (message, d, seen, old["id"]))
            elif old["value_seen"] != seen:  # closed, but what it was about has changed: ask again
                conn.execute("UPDATE flags SET status = 'open', message = ?, detail = ?, value_seen = ?, "
                             "created_at = ?, closed_at = NULL WHERE id = ?", (message, d, seen, now, old["id"]))
        for key, old in existing.items():
            if key not in found and old["status"] == "open":
                conn.execute("UPDATE flags SET status = 'resolved', closed_at = ? WHERE id = ?", (now, old["id"]))


def run_checks(conn: sqlite3.Connection, pid: int) -> None:
    sync_flags(conn, pid, compute(conn, pid))


def catch_up(conn: sqlite3.Connection, lock=None) -> dict:
    """Check every read post once. Returns {check: open count}."""
    import contextlib
    lock = lock or contextlib.nullcontext()
    with lock:
        ids = [r[0] for r in conn.execute("SELECT post_id FROM analysis WHERE status = 'done'")]
        alone = D.left_alone_boxes(conn)
    for i in range(0, len(ids), 200):  # short turns, so the pages stay quick meanwhile
        with lock:
            for pid in ids[i:i + 200]:
                sync_flags(conn, pid, compute(conn, pid, alone))
    with lock:
        return open_counts(conn)


def open_counts(conn: sqlite3.Connection) -> dict:
    return {r[0]: r[1] for r in conn.execute('SELECT "check", COUNT(*) FROM flags WHERE status = \'open\' '
                                             "AND post_id NOT IN (SELECT post_id FROM merges) GROUP BY \"check\"")}


def open_total(conn: sqlite3.Connection) -> int:
    return sum(open_counts(conn).values())


def groups(conn: sqlite3.Connection) -> list[dict]:
    """Open flags grouped by kind, biggest kind first."""
    rows = conn.execute("""SELECT f.*, p.shortcode, p.author, p.url, COALESCE(c.summary, '') AS summary
                           FROM flags f JOIN posts p ON p.id = f.post_id LEFT JOIN cards c ON c.post_id = f.post_id
                           WHERE f.status = 'open' AND f.post_id NOT IN (SELECT post_id FROM merges)
                           ORDER BY f.created_at DESC, f.id DESC""").fetchall()
    by: dict[str, list] = {}
    for r in rows:
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"] or "{}")
        except ValueError:
            d["detail"] = {}
        d["sig"] = signature(d)
        by.setdefault(d["check"], []).append(d)
    out = [{"check": k, "title": KINDS.get(k, k), "flags": v, "collapsed": len(v) > COLLAPSE_OVER}
           for k, v in by.items()]
    return sorted(out, key=lambda g: -len(g["flags"]))


def for_post(conn: sqlite3.Connection, pid: int) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM flags WHERE post_id = ? AND status = 'open' ORDER BY id", (pid,)):
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"] or "{}")
        except ValueError:
            d["detail"] = {}
        d["title"] = KINDS.get(d["check"], d["check"])
        out.append(d)
    return out


# -- your answers ------------------------------------------------------------------------------------------
def get_flag(conn: sqlite3.Connection, flag_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM flags WHERE id = ?", (flag_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    try:
        d["detail"] = json.loads(d["detail"] or "{}")
    except ValueError:
        d["detail"] = {}
    return d


def _close(conn, flag_id: int, status: str) -> None:
    with conn:
        conn.execute("UPDATE flags SET status = ?, closed_at = ? WHERE id = ?", (status, int(time.time()), flag_id))


def signature(flag: dict) -> str:
    """What the doubt said when it was shown. An answer that waited in the queue is used only if this is the same."""
    said = json.dumps([flag["message"], flag["detail"], flag["value_seen"]], sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(said.encode()).hexdigest()[:12]


def check_still_asked(conn: sqlite3.Connection, flag_id: int, sig: str) -> dict:
    """The doubt a queued answer is for, or ValueError when it is settled, has changed, or is off limits by now."""
    f = get_flag(conn, flag_id)
    if f is None or f["status"] != "open":
        raise ValueError("That doubt was already settled.")
    if _skip(conn, f["post_id"]):
        raise ValueError("That post is merged, or in a Leave alone or hidden box now.")
    if signature(f) != sig:
        raise ValueError("That doubt has changed since you answered it. Look at it again.")
    return f


def apply_queued(conn: sqlite3.Connection, item: dict) -> str:
    """One answer queued on Needs a look. Returns what it did."""
    if item["do"] == "flags_ignore":  # "Ignore all of these": only the doubts that were on the page
        n = 0
        alone = D.left_alone_boxes(conn)
        for flag_id in dict.fromkeys(int(x) for x in item["flag_ids"]):
            f = get_flag(conn, flag_id)
            if f and f["status"] == "open" and not _skip(conn, f["post_id"], alone):
                _close(conn, flag_id, "ignored")
                n += 1
        if not n:
            raise ValueError("Those doubts were already settled.")
        return f"Ignored {n} {'doubt' if n == 1 else 'doubts'}"
    flag_id, answer = int(item["flag_id"]), item["answer"]
    f = check_still_asked(conn, flag_id, str(item["sig"]))
    who = conn.execute("SELECT author FROM posts WHERE id = ?", (f["post_id"],)).fetchone()[0] or "a post"
    if answer == "right":
        its_right(conn, flag_id)
        return f"Kept {who} as it is"
    if answer == "ignore":
        ignore(conn, flag_id)
        return f"Ignored a doubt about {who}"
    if answer == "fix":
        fix(conn, flag_id, str(item["value"]))
        return f"Fixed {f['field']} of {who}"
    if answer == "move":
        move(conn, flag_id, int(item["target_id"]))
        return f"Moved {who} to {D.get_collection(conn, int(item['target_id']))['name']}"
    if answer == "pick":
        pick_match(conn, flag_id, int(item["target_id"]))
        return f"Matched {who}"
    if answer == "closed":
        mark_closed(conn, flag_id)
        return f"Marked {who} closed"
    if answer == "next_year":
        next_year(conn, flag_id)
        return f"Moved the date of {who} one year on"
    raise ValueError("Unknown answer.")


def its_right(conn: sqlite3.Connection, flag_id: int) -> None:
    """The card is right as it is: the field becomes yours, and the flag closes."""
    f = get_flag(conn, flag_id)
    if f is None:
        raise ValueError("No such doubt.")
    if f["field"]:
        card = get_card(conn, f["post_id"])
        if card["fields"].get(f["field"]):
            save_card(conn, f["post_id"], sources={f["field"]: "you"})
    _close(conn, flag_id, "resolved")


def ignore(conn: sqlite3.Connection, flag_id: int) -> None:
    if get_flag(conn, flag_id) is None:
        raise ValueError("No such doubt.")
    _close(conn, flag_id, "ignored")


def ignore_all(conn: sqlite3.Connection, check: str) -> int:
    with conn:
        cur = conn.execute("UPDATE flags SET status = 'ignored', closed_at = ? WHERE status = 'open' AND \"check\" = ?",
                           (int(time.time()), check))
    return cur.rowcount


def fix(conn: sqlite3.Connection, flag_id: int, value: str) -> None:
    """Set the flag's field to what you typed (or picked): it becomes yours."""
    f = get_flag(conn, flag_id)
    if f is None or not f["field"]:
        raise ValueError("This doubt has no field to fix.")
    value = (value or "").strip()
    if not value:
        raise ValueError("Type a value first.")
    card = get_card(conn, f["post_id"])
    fields = dict(card["fields"])
    fields[f["field"]] = value
    save_card(conn, f["post_id"], fields=fields, sources={f["field"]: "you"})
    _close(conn, flag_id, "resolved")
    run_checks(conn, f["post_id"])


def move(conn: sqlite3.Connection, flag_id: int, target_id: int) -> None:
    """Put the post into the box it fits and take it out of the boxes it was wrongly in."""
    f = get_flag(conn, flag_id)
    if f is None:
        raise ValueError("No such doubt.")
    if D.get_collection(conn, target_id) is None:
        raise ValueError("That box doesn't exist any more.")
    if target_id in D.left_alone_boxes(conn):
        raise ValueError("That box is marked Leave alone.")
    D.add_to_box(conn, f["post_id"], target_id)
    if f["check"] == "wrong_city":  # the box's city goes on the card too, as yours
        from . import about as AB
        ab = next((AB.get_about(conn, a["id"]) for a in reversed(D.ancestors(conn, target_id))
                   if AB.get_about(conn, a["id"])), {})
        card = get_card(conn, f["post_id"])
        if ab.get("city") and AB.norm(card["fields"].get("city")) != AB.norm(ab["city"]):
            fields = {**card["fields"], "city": ab["city"]}
            if ab.get("country"):
                fields["country"] = ab["country"]
            save_card(conn, f["post_id"], fields=fields, sources={"city": "you", "country": "you"})
    for cid in f["detail"].get("from") or []:
        if cid != target_id:
            take_out(conn, f["post_id"], cid)
    _close(conn, flag_id, "resolved")
    run_checks(conn, f["post_id"])


def take_out(conn: sqlite3.Connection, pid: int, cid: int) -> None:
    """Out of one of your boxes: removed. Out of an Instagram collection: hidden in the sorter (Instagram itself is
    never touched), so the next import or weekly check doesn't put it back."""
    D.remove_from_box(conn, pid, cid)


def hidden_from(conn: sqlite3.Connection, pid: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT c.id, c.name FROM hidden_memberships h JOIN collections c ON c.id = h.collection_id
           WHERE h.post_id = ? ORDER BY c.name""", (pid,))]


def unhide(conn: sqlite3.Connection, pid: int, cid: int) -> None:
    with conn:
        if conn.execute("DELETE FROM hidden_memberships WHERE post_id = ? AND collection_id = ?", (pid, cid)).rowcount:
            conn.execute("INSERT OR IGNORE INTO post_collections (post_id, collection_id, added_at, how) "
                         "VALUES (?, ?, strftime('%s','now'), 'instagram')", (pid, cid))
    run_checks(conn, pid)


PLACE_FIELDS = ("name", "address", "city", "country")


def after_place_check(conn: sqlite3.Connection, pid: int, status: str) -> None:
    """A confirmed place: its filled name, address, city and country become confirmed (never over yours)."""
    if status == "confirmed":
        card = get_card(conn, pid)
        mark = {k: "confirmed" for k in PLACE_FIELDS
                if str(card["fields"].get(k) or "").strip() and card["sources"].get(k) != "you"}
        if mark:
            save_card(conn, pid, sources=mark)
    run_checks(conn, pid)
