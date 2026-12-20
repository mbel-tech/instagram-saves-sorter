"""Your own recipes, written by hand: one .md file each in the repo's my_recipes folder.

They go into the Recipes Google Doc next to the recipes read from saved posts, with IDs M-001, M-002, ...
The sorter only reads these files. It never writes, moves or deletes them, so they survive every Doc update.

File format (plain text, any line can be left out):

    # M-001 · Lentil soup
    Type: main | Cuisine: Italian | Diet: not stated | Status: to cook
    Total: 40 min | Serves: 4
    Main: red lentils, carrot, onion
    One-line description.

    ## Ingredients
    - red lentils, amount not given

    ## Method
    1. First step.

    ## Notes
    Free text.

    Source: Home
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import recipes as RC

FOLDER = Path(__file__).resolve().parent.parent / "my_recipes"
PREFIX = "M"
_HEAD = re.compile(r"^#\s+(?:(M-\d{3,})\s*·\s*)?(.+)$")
_FACT = re.compile(r"^(type|cuisine|diet|status|total|serves|main)\s*:\s*(.*)$", re.I)
_ITEM = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+(.*)$")
_FIELD = {"type": "course", "cuisine": "cuisine", "diet": "diet", "status": "status", "serves": "serves",
          "main": "main"}


@dataclass
class MyRecipe(RC.Recipe):
    """A hand-written recipe: same fields as a post's recipe, but its source is a person, not a post."""

    def source_line(self) -> str:
        return f"Source: {self.author or RC.NOT_STATED} (your own recipe) | Recipe page: {self.source or RC.NOT_STATED}"

    def method_lines(self) -> list[str]:
        return self.steps or ["Steps not written down."]

    def ingredient_lines(self) -> list[str]:
        return self.ingredients or ["Ingredients not written down."]


def _value(v: str) -> str:
    v = v.strip()
    return "" if v.casefold() in ("", "?", RC.NOT_STATED) else v


def parse(text: str, fallback_rid: str, code: str) -> MyRecipe | None:
    """One file's recipe, or None when it has no '# Title' line."""
    r: MyRecipe | None = None
    section, notes, summary = "", [], []
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if r is None:
            m = _HEAD.match(line)
            if m:
                r = MyRecipe(rid=m.group(1) or fallback_rid, code=code, title=RC._one_line(m.group(2)))
            continue
        if line.startswith("## "):
            section = line[3:].strip().casefold()
            continue
        if not line:
            continue
        if line.lower().startswith("source:"):
            r.author = RC._one_line(line.split(":", 1)[1])
            continue
        if section in ("ingredients", "method"):
            m = _ITEM.match(raw)
            item = RC._body(m.group(1) if m else line)
            if item:
                (r.ingredients if section == "ingredients" else r.steps).append(item)
            continue
        if section == "notes":
            notes.append(line)
            continue
        facts = [p.strip() for p in line.split("|")]
        matched = [(_FACT.match(p), p) for p in facts]
        if all(m for m, _ in matched):
            for m, _ in matched:
                key, val = m.group(1).lower(), _value(m.group(2))
                if key == "total":
                    mm = re.fullmatch(r"(\d{1,4})\s*min", val)
                    r.minutes, r.time_text = (mm.group(1), "") if mm else ("", val)
                else:
                    setattr(r, _FIELD[key], RC._one_line(val))
            continue
        summary.append(line)
    if r is None:
        return None
    r.summary = RC._body(" ".join(summary))
    r.notes = RC._body(" ".join(notes), 1000)
    return r


def read_all(folder: Path | None = None) -> list[MyRecipe]:
    """Every hand-written recipe in the folder, sorted by ID. A missing folder means none."""
    folder = Path(folder or FOLDER)
    if not folder.is_dir():
        return []
    out, used = [], set()
    for n, p in enumerate(sorted(folder.glob("*.md")), 1):
        if p.name.casefold() == "readme.md":
            continue
        try:
            r = parse(p.read_text(encoding="utf-8"), f"{PREFIX}-{n:03d}", f"my-{p.stem}")
        except (OSError, UnicodeDecodeError):
            continue
        if r and r.rid not in used:
            used.add(r.rid)
            out.append(r)
    return sorted(out, key=lambda r: r.rid)


__all__ = ["MyRecipe", "FOLDER", "parse", "read_all"]
