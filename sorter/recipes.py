"""Recipes as files: each post read as a recipe gets its own .md file in an export folder.

The folder is %LOCALAPPDATA%\\instagram-sorter\\recipes unless Settings names another one (any synced folder works).
A post counts as a recipe when it is in a box of type recipes, or when it was read as a recipe and is in no box of
another kind (a box with no type does not count against it).
A file is rewritten whenever its recipe is read, edited or moved, and removed when the post stops being a recipe.
Posts in a hidden or Leave alone box are never written out, even when they look like recipes.
The Google Doc "Recipes" (recipes_doc.py) is built from these files, so the folder is the one source for both.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import config
from . import db as D
from .cards import get_card

KIND = "recipes"
MARK = "<!-- sorter recipe {code} -->"  # first line of every file the sorter writes; nothing else is touched
_MARK_RE = re.compile(r"^<!-- sorter recipe ([A-Za-z0-9_-]{1,64}) -->$")
_DATA_RE = re.compile(r"^<!-- data (\{.*\}) -->$")
ESTIMATED = ("diet", "total_minutes", "servings")  # marked "(estimated)" when the AI inferred them
NOT_STATED = "not stated"


@dataclass
class Recipe:
    rid: str  # R-012: fixed per post, never reused
    code: str
    title: str
    summary: str = ""
    course: str = ""
    cuisine: str = ""
    diet: str = ""
    minutes: str = ""  # whole number as text, "" when unknown
    time_text: str = ""
    serves: str = ""
    main: str = ""
    status: str = ""
    ingredients: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    notes: str = ""
    source: str = ""  # the recipe's own page, when the post gives one
    post_url: str = ""
    author: str = ""
    estimated: list[str] = field(default_factory=list)  # which of ESTIMATED the AI inferred

    @property
    def partial(self) -> bool:
        return not self.ingredients or not self.steps

    def shown(self, key: str, value: str) -> str:
        if not value:
            return "?" if key == "total_minutes" else NOT_STATED
        return f"{value} (estimated)" if key in self.estimated else value

    def index_line(self) -> str:
        line = (f"{self.rid} | {self.title} | type: {self.course or '?'} | cuisine: {self.cuisine or '?'} | "
                f"diet: {self.diet or '?'} | min: {self.minutes or '?'} | main: {self.main or '?'} | "
                f"status: {self.status or '?'}")
        return line + (" | partial" if self.partial else "")

    def facts(self) -> list[str]:
        f = [f"Type: {self.course or NOT_STATED} | Cuisine: {self.cuisine or NOT_STATED} | "
             f"Diet: {self.shown('diet', self.diet)} | Status: {self.status or NOT_STATED}"
             + (" | Completeness: partial" if self.partial else "")]
        total = self.shown("total_minutes", self.minutes and f"{self.minutes} min" or "")
        if total == "?":
            total = self.time_text or NOT_STATED
        f.append(f"Total: {total} | Serves: {self.shown('servings', self.serves)}")
        return f

    def source_line(self) -> str:
        who = f"@{self.author}, {self.post_url}" if self.author else self.post_url
        return f"Source: {who} | Recipe page: {self.source or NOT_STATED}"

    def method_lines(self) -> list[str]:
        return self.steps or ["Steps not written out; watch the video (link below)."]

    def ingredient_lines(self) -> list[str]:
        return self.ingredients or ["Ingredients not written out; watch the video (link below)."]


def export_dir(data_dir: Path | None = None) -> Path:
    from . import settings as ST
    data_dir = Path(data_dir or config.data_dir())
    chosen = str(ST.load(data_dir).get("recipes_dir") or "").strip()
    return Path(chosen).expanduser() if chosen else data_dir / "recipes"


def _one_line(s, limit: int = 300) -> str:
    """Stranger-written text, flattened: one line, no Markdown that could start a heading or a comment."""
    s = " ".join(str(s or "").split())[:limit]
    s = s.replace("<!--", "< !--").replace("-->", "-- >")
    return s.lstrip("#>").strip()


_URL = re.compile(r"https?://\S+|www\.\S+", re.I)


def _body(s, limit: int = 300) -> str:
    """Recipe body text: one line, and no links (only the Source line carries links)."""
    return _one_line(_URL.sub("", str(s or "")), limit)


def _lines(s, limit: int = 60) -> list[str]:
    out = []
    for line in str(s or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = re.sub(r"^\s*(?:[-*•·]|\d{1,2}[.)])\s+", "", line)
        line = _body(line)
        if line:
            out.append(line)
    return out[:limit]


def _slug(title: str) -> str:
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s[:60].strip("-") or "recipe"


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS recipe_ids (shortcode TEXT PRIMARY KEY, n INTEGER NOT NULL UNIQUE)")


def recipe_id(conn: sqlite3.Connection, code: str) -> str:
    """R-001, R-002, ...: given once per post and never reused, so links and chats stay right."""
    ensure_table(conn)
    row = conn.execute("SELECT n FROM recipe_ids WHERE shortcode = ?", (code,)).fetchone()
    if row is None:
        with conn:
            n = conn.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM recipe_ids").fetchone()[0]
            conn.execute("INSERT INTO recipe_ids (shortcode, n) VALUES (?, ?)", (code, n))
    else:
        n = row[0]
    return f"R-{n:03d}"


def private_posts(conn: sqlite3.Connection) -> set[int]:
    """Posts in any hidden or Leave alone box: never written out."""
    shut = D.hidden_boxes(conn) | D.left_alone_boxes(conn)
    if not shut:
        return set()
    return {pid for pid, cid in conn.execute("SELECT post_id, collection_id FROM post_collections") if cid in shut}


def _maybe(conn: sqlite3.Connection, pid: int) -> bool:
    """Cheap first look: in a recipes box, or read as a recipe and in no box of another kind.

    "Another kind" means a box whose type (its own, or from a box above it) is set and is not recipes. A box with no
    type, like an Instagram collection "Recipes and cooking", does not stop a recipe from counting: before
    2026-12-21 it did, so recipes filed or merged into such a box vanished from the files and the Doc."""
    types = {D.effective_type(conn, b["id"]) for b in D.boxes_for_post(conn, pid)}
    if KIND in types:
        return True
    if types - {"none"}:
        return False  # filed as a place, a shop, ...: you decided it is not a recipe
    a = conn.execute("SELECT suggested_type FROM analysis WHERE post_id = ? AND status = 'done'", (pid,)).fetchone()
    return bool(a and a[0] == KIND)


def is_recipe(conn: sqlite3.Connection, pid: int, private: set[int] | None = None) -> bool:
    if not _maybe(conn, pid):
        return False
    if private is not None:
        if pid in private:
            return False
    else:
        shut = D.hidden_boxes(conn) | D.left_alone_boxes(conn)
        if any(b["id"] in shut for b in D.boxes_for_post(conn, pid)):
            return False
    if conn.execute("SELECT 1 FROM merges WHERE post_id = ?", (pid,)).fetchone():
        return False  # a duplicate: its original carries the recipe
    return True


def _minutes(v) -> str:
    m = re.search(r"\d+", str(v or ""))
    return str(int(m.group())) if m and 0 < int(m.group()) < 10000 else ""


def recipe_for(conn: sqlite3.Connection, pid: int) -> Recipe | None:
    post = D.get_post(conn, pid)
    if post is None:
        return None
    card = get_card(conn, pid)
    f, src = card["fields"], card["sources"]
    title = _body(f.get("title") or card["summary"][:80] or f"Recipe from @{post['author']}", 120)
    notes = "\n".join(l for l in card["notes"].splitlines() if not l.startswith("From the comments"))
    minutes = _minutes(f.get("total_minutes"))
    return Recipe(
        rid=recipe_id(conn, post["shortcode"]), code=post["shortcode"], title=title,
        summary=_body(card["summary"], 400), course=_body(f.get("course"), 40).lower(),
        cuisine=_body(f.get("cuisine"), 60), diet=_body(f.get("diet"), 120).lower(), minutes=minutes,
        time_text=_body(f.get("time_needed"), 60), serves=_body(f.get("servings"), 40),
        main=_body(f.get("main_ingredients"), 160).lower(), status=_body(f.get("status"), 30),
        ingredients=_lines(f.get("ingredients")), steps=_lines(f.get("steps")), notes=" ".join(_lines(notes, 20)),
        source=_one_line(f.get("link"), 300), post_url=f"https://www.instagram.com/p/{post['shortcode']}/",
        author=_one_line(post["author"], 60),
        estimated=[k for k in ESTIMATED if f.get(k) and src.get(k) in ("ai", "comments", "lookup")])


def to_markdown(r: Recipe) -> str:
    data = json.dumps(asdict(r), ensure_ascii=True)
    out = [MARK.format(code=r.code), f"<!-- data {data} -->", f"# {r.rid} · {r.title}", ""]
    out += [f"{x}  " for x in r.facts()]
    if r.summary:
        out += ["", r.summary]
    out += ["", "## Ingredients", ""] + [f"- {x}" for x in r.ingredient_lines()]
    out += ["", "## Method", ""] + [f"{i}. {x}" for i, x in enumerate(r.method_lines(), 1)]
    if r.notes:
        out += ["", "## Notes", "", r.notes]
    out += ["", r.source_line()]
    return "\n".join(out) + "\n"


def from_markdown(text: str) -> Recipe | None:
    """Read back a file this module wrote (for the Google Doc). Files without the sorter's mark are ignored."""
    lines = text.replace("\r\n", "\n").split("\n")
    if len(lines) < 2 or not _MARK_RE.match(lines[0].strip()):
        return None
    m = _DATA_RE.match(lines[1].strip())
    if not m:
        return None
    try:
        raw = json.loads(m.group(1))
        names = {f.name for f in fields(Recipe)}
        return Recipe(**{k: v for k, v in raw.items() if k in names})
    except (ValueError, TypeError):
        return None


def _ours(folder: Path) -> dict[str, list[Path]]:
    """The sorter's own files in the folder, by post shortcode (found by the mark on their first line)."""
    found: dict[str, list[Path]] = {}
    if not folder.is_dir():
        return found
    for p in folder.glob("*.md"):
        try:
            with p.open(encoding="utf-8") as fh:
                m = _MARK_RE.match(fh.readline().strip())
        except (OSError, UnicodeDecodeError):
            continue
        if m:
            found.setdefault(m.group(1), []).append(p)
    return found


def _write(folder: Path, r: Recipe, existing: list[Path]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_slug(r.title)}-{r.code}.md"
    text = to_markdown(r)
    for old in existing:
        if old != target:
            old.unlink(missing_ok=True)  # the title changed: one file per recipe
    if not (target.exists() and target.read_text(encoding="utf-8") == text):
        tmp = target.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    return target


def _files_for(folder: Path, code: str) -> list[Path]:
    out = []
    for p in folder.glob(f"*-{code}.md") if folder.is_dir() else []:
        try:
            with p.open(encoding="utf-8") as fh:
                m = _MARK_RE.match(fh.readline().strip())
        except (OSError, UnicodeDecodeError):
            continue
        if m and m.group(1) == code:
            out.append(p)
    return out


def refresh(conn: sqlite3.Connection, pid: int, data_dir: Path | None = None) -> Path | None:
    """Write (or remove) this post's recipe file. Returns the file when there is one."""
    post = D.get_post(conn, pid)
    if post is None:
        return None
    folder = export_dir(data_dir)
    existing = _files_for(folder, post["shortcode"])
    if not existing and not _maybe(conn, pid):
        return None  # the usual case, kept cheap: most saves are not recipes
    if not is_recipe(conn, pid):
        for p in existing:
            p.unlink(missing_ok=True)
        if existing:
            _changed()
        return None
    before = existing[0].read_text(encoding="utf-8") if len(existing) == 1 else None
    path = _write(folder, recipe_for(conn, pid), existing)
    if existing != [path] or before != path.read_text(encoding="utf-8"):
        _changed()
    return path


def refresh_quietly(conn: sqlite3.Connection, pid: int) -> None:
    """For hooks: a recipe file must never stop a card from being saved or a post from being filed."""
    try:
        refresh(conn, pid)
    except Exception as e:  # noqa: BLE001
        from .log import LOG
        LOG.warning("recipe file for post %s not written: %s", pid, e)


def refresh_all(conn: sqlite3.Connection, data_dir: Path | None = None) -> dict:
    """Bring the whole folder in line: every recipe written, files of posts that are no longer recipes removed."""
    folder = export_dir(data_dir)
    private = private_posts(conn)
    have = _ours(folder)
    kept, removed = set(), 0
    boxes = [r[0] for r in conn.execute("SELECT id FROM collections") if D.effective_type(conn, r[0]) == KIND]
    marks = ",".join("?" * len(boxes)) or "NULL"
    rows = conn.execute(
        f"""SELECT id, shortcode FROM posts WHERE id IN (
              SELECT post_id FROM post_collections WHERE collection_id IN ({marks})
              UNION SELECT post_id FROM analysis WHERE status = 'done' AND suggested_type = ?)""",
        (*boxes, KIND)).fetchall()
    for pid, code in rows:
        if is_recipe(conn, pid, private):
            _write(folder, recipe_for(conn, pid), have.get(code, []))
            kept.add(code)
    for code, paths in have.items():
        if code not in kept:
            for p in paths:
                p.unlink(missing_ok=True)
                removed += 1
    _changed()
    return {"written": len(kept), "removed": removed, "folder": str(folder)}


def read_folder(data_dir: Path | None = None) -> list[Recipe]:
    """Every recipe file the sorter wrote, sorted by title."""
    out = []
    for paths in _ours(export_dir(data_dir)).values():
        try:
            r = from_markdown(paths[0].read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if r:
            out.append(r)
    return sorted(out, key=lambda r: r.rid)  # recipes in ID order; the index sorts itself by type


# Something changed: the Google Doc (when set up) is updated a little later, once for many changes.
_listeners: list = []


def on_change(fn) -> None:
    _listeners.append(fn)


def _changed() -> None:
    for fn in list(_listeners):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass


def status(data_dir: Path | None = None) -> dict:
    folder = export_dir(data_dir)
    return {"folder": str(folder), "count": sum(1 for _ in _ours(folder))}


__all__ = ["Recipe", "export_dir", "refresh", "refresh_quietly", "refresh_all", "read_folder", "to_markdown",
           "from_markdown", "is_recipe", "status", "on_change"]
