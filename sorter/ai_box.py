"""The AI box: one big box for every post about AI, except AI art.

"AI video tools" and "Claude plugins, connectors and tips" sit inside it (box_setup.json moves them once),
so the AI box page shows them too.

backfill() files posts that were already read, and file_one() files a post just after it is read. Both use
only what the app already saved (Claude's summary and tags, the card's fields, on-screen text, transcript
and the caption kept from the read), so they make no Claude call and no Instagram request:
- a post already in AI or one of its sub-boxes stays where it is;
- a post you took out of AI is never put back;
- posts in any Leave alone or hidden box are never looked at, even when they are in other boxes too;
- AI art (AI-made pictures, AI artists, Midjourney and the like) and posts in an "Art inspiration" box stay out;
- a post stays in the boxes it is already in; AI is added next to them (a repo of an AI tool is in Repos and AI).
Each post it files goes into the day's "Auto-filed" batch, so "Undo all from the last run" takes it back.
"""
import json
import re
import sqlite3

from . import db as D

BOX_NAME = "AI"
ART_BOXES = ("art inspiration",)  # boxes whose posts never go into AI (names match ignoring case)

# Safe in any text, also Italian or Norwegian captions: names and phrases that only mean AI.
_STRONG = [
    r"artificial intelligence", r"intelligenza artificiale", r"kunstig intelligens",
    r"chat\s?gpt", r"open\s?ai", r"anthropic", r"claude (?:ai|code|cowork|desktop|opus|sonnet|haiku|fable)",
    r"claude\.ai", r"llms?", r"large language models?", r"gpt-?[3-9](?:\.\d)?o?", r"notebook\s?lm",
    r"google gemini", r"gemini (?:ai|pro|flash|advanced)", r"mistral ai", r"deepseek", r"copilot",
    r"hugging\s?face", r"machine learning", r"deep learning", r"neural networks?", r"prompt engineering",
    r"chatbots?", r"ai[- ](?:agents?|tools?|apps?|assistants?|models?|video|videos|automation|workflows?|news|"
    r"powered|coding|chatbots?|prompts?)",
]
STRONG = re.compile(r"\b(?:" + "|".join(_STRONG) + r")\b", re.IGNORECASE)
# "AI" on its own: only in Claude's own English summary and tags, where "ai" is never Italian for "to the".
AI_WORD = re.compile(r"\bAI\b")
AI_TAG = re.compile(r"\bai\b|\bartificial intelligence\b", re.IGNORECASE)
# AI art: the person keeps it with their art, not in the AI box.
ART = re.compile(r"\b(?:ai[- ]?(?:art|artist|artists|artwork|artworks|illustrations?|paintings?|portraits?)|"
                 r"ai[- ]generated (?:art|artwork|images?|pictures?|illustrations?|portraits?)|generative art|"
                 r"midjourney|stable diffusion|dall[- ·]?e|leonardo\.ai|niji ?journey)\b", re.IGNORECASE)


def _texts(conn: sqlite3.Connection, pid: int) -> tuple[list[str], list[str]]:
    """(Claude's own words: summary, tags, fields), (strangers' words: caption, transcript, screen text)."""
    own, other = [], []
    row = conn.execute("SELECT summary, tags, fields, transcript, screen_text FROM cards WHERE post_id = ?",
                       (pid,)).fetchone()
    if row:
        try:
            fields = json.loads(row["fields"] or "{}")
        except ValueError:
            fields = {}
        own += [row["summary"] or "", row["tags"] or ""] + [str(v) for v in fields.values()]
        other += [row["transcript"] or "", row["screen_text"] or ""]
    try:
        raw = conn.execute("SELECT caption FROM post_raw WHERE post_id = ?", (pid,)).fetchone()
    except sqlite3.OperationalError:  # no post has been read with a caption yet
        raw = None
    if raw:
        other.append(raw[0] or "")
    return own, other


def is_ai_art(conn: sqlite3.Connection, pid: int) -> bool:
    own, other = _texts(conn, pid)
    return any(ART.search(t) for t in own + other)


def is_ai_post(conn: sqlite3.Connection, pid: int) -> bool:
    """True when what the app saved says the post is about AI, and it is not AI art."""
    own, other = _texts(conn, pid)
    texts = own + other
    if any(ART.search(t) for t in texts):
        return False
    tags = own[1].split(",") if len(own) > 1 else []
    if any(AI_TAG.search(t) for t in tags):
        return True
    if own and AI_WORD.search(own[0]):  # the summary
        return True
    if any(AI_WORD.search(t) for t in own[2:]):  # card fields Claude filled
        return True
    a = conn.execute("SELECT suggested_box FROM analysis WHERE post_id = ?", (pid,)).fetchone()
    if a and a[0] and (a[0] == BOX_NAME or a[0].startswith(BOX_NAME + " > ")):
        return True  # Claude itself named the AI box or one of its sub-boxes
    return any(STRONG.search(t) for t in texts)


def ai_box(conn: sqlite3.Connection) -> int | None:
    """The top box called AI, if it exists and is not left alone or hidden."""
    row = conn.execute("SELECT id FROM collections WHERE parent_id IS NULL AND name = ? COLLATE NOCASE "
                       "ORDER BY id LIMIT 1", (BOX_NAME,)).fetchone()
    if row is None or row[0] in D.left_alone_boxes(conn):  # hidden boxes are left alone too
        return None
    return row[0]


def _skip_sets(conn: sqlite3.Connection, box: int) -> tuple[set, set]:
    """(posts never looked at: in a Leave alone, hidden or art box), (posts already in AI or its sub-boxes)."""
    alone_boxes = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    art = [r[0] for r in conn.execute("SELECT id, name FROM collections") if r[1].strip().casefold() in ART_BOXES]
    for a in art:
        alone_boxes |= set(D.descendant_ids(conn, a))
    pcs = conn.execute("SELECT post_id, collection_id FROM post_collections").fetchall()
    skip = {r[0] for r in pcs if r[1] in alone_boxes}
    tree = set(D.descendant_ids(conn, box))
    inside = {r[0] for r in pcs if r[1] in tree}
    return skip, inside


def _file(conn: sqlite3.Connection, pid: int, box: int) -> bool:
    from .bulk import record_auto, was_taken_out
    if was_taken_out(conn, pid, box) or not is_ai_post(conn, pid):
        return False
    if D.add_to_box(conn, pid, box, how="auto"):
        record_auto(conn, pid, box)
        return True
    return False


def file_one(conn: sqlite3.Connection, pid: int) -> bool:
    """Just read: put the post in AI too when it is about AI. Returns True when it was added."""
    box = ai_box(conn)
    if box is None:
        return False
    skip, inside = _skip_sets(conn, box)
    if pid in skip or pid in inside:
        return False
    return _file(conn, pid, box)


def backfill(conn: sqlite3.Connection) -> int:
    """File every already-read AI post into AI. Returns how many posts it added."""
    box = ai_box(conn)
    if box is None:
        return 0
    skip, inside = _skip_sets(conn, box)
    merged = {r[0] for r in conn.execute("SELECT post_id FROM merges")}
    n = 0
    for (pid,) in conn.execute("SELECT post_id FROM analysis WHERE status = 'done' ORDER BY post_id").fetchall():
        if pid in skip or pid in inside or pid in merged:
            continue
        if _file(conn, pid, box):
            n += 1
    return n
