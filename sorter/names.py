"""One name per thing: before a new box or tag is made, look for one that already has the same name, give or
take case, accents, spaces or a plural ("workout" = "Workouts", "Restaurant" = "Altri posti > Restaurants").

Leave alone and hidden boxes are never matched: nothing is filed into them by a match.
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import defaultdict
from typing import Callable


def name_key(name: str) -> str:
    """Names that differ only by case, accents or a plural end up together."""
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    s = re.sub(r"[^\w]+", " ", s).strip()
    words = [re.sub(r"(ies)$", "y", w) if len(w) > 4 else w for w in s.split()]
    words = [re.sub(r"(?<=(s|x|z|h))es$|s$", "", w) if len(w) > 3 and not w.endswith("ss") else w for w in words]
    return " ".join(words)


# Words that mean the same box, in English, Italian and Norwegian. Each line: the word every other one becomes.
# Keep it to box-sized words: a wrong pair here offers the wrong box (it never files by itself).
_WORDS = {
    "restaurant": "ristorante ristoranti restauranter restaurante trattoria trattorie osteria osterie",
    "cafe": "caffe caffetteria kafe kafeer kaffebar coffee",
    "bar": "pub",
    "workout": "allenamento allenamenti esercizio esercizi exercise palestra gym fitness trening treningsokt "
               "treningsøkt",
    "recipe": "ricetta ricette oppskrift oppskrifter cooking cucina",
    "food": "cibo mat",
    "dessert": "dolce dolci",
    "book": "libro libri bok bøker boker lettura letture reading",
    "film": "movie movy cinema",
    "series": "serie serietv",
    "place": "posto luogo luoghi sted steder",
    "travel": "viaggio viaggi reise reiser",
    "shop": "negozio negozi butikk butikker store",
    "shopping": "acquisti",
    "furniture": "mobili arredamento arredo møbler mobler",
    "interior": "interni interiør interior",
    "tattoo": "tatuaggio tatuaggi tatovering tatoveringer",
    "craft": "lavoretti fai_da_te diy",
    "tutorial": "tutorial guida guide",
    "palette": "palett colore colori farge farger colour color",
    "resource": "risorsa risorse ressurs ressurser",
    "architecture": "architettura arkitektur",
    "art": "arte kunst",
    "fashion": "moda abbigliamento vestiti klær klaer outfit",
    "home": "casa hjem",
    "garden": "giardino hage",
    "plant": "pianta piante plante planter",
    "music": "musica musikk",
    "beauty": "bellezza skjønnhet makeup trucco",
    "hair": "capelli hår",
    "nail": "unghie negler",
}
_SYN = {name_key(v): name_key(k) for k, vs in _WORDS.items() for v in vs.replace("_", " ").split()}
_SYN.update({name_key(k): name_key(k) for k in _WORDS})


def concept_key(name: str) -> str:
    """name_key with each word swapped for its word-list meaning: "Ristoranti" and "Restaurants" agree."""
    return " ".join(_SYN.get(w, w) for w in name_key(name).split())


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS box_aliases (key TEXT PRIMARY KEY, box_id INTEGER NOT NULL, "
                 "at INTEGER NOT NULL DEFAULT 0)")


def remember(conn: sqlite3.Connection, name: str, box_id: int) -> None:
    """You said this name means that box ("Same as box"): every later proposal with the name goes there."""
    from . import db as D
    k = concept_key(name)
    if not k:
        raise ValueError("That name is empty.")
    if D.get_collection(conn, box_id) is None:
        raise ValueError("That box doesn't exist any more.")
    if box_id in D.left_alone_boxes(conn) or box_id in D.hidden_boxes(conn):
        raise ValueError("That box is marked Leave alone or Hide, so nothing is matched to it.")
    ensure_table(conn)
    with conn:
        conn.execute("INSERT OR REPLACE INTO box_aliases (key, box_id, at) VALUES (?, ?, strftime('%s','now'))",
                     (k, box_id))


def matcher(conn: sqlite3.Connection) -> Callable[[str], dict | None]:
    """A finder for "the box this name means", in this order: a name you matched with "Same as box"; the box
    whose whole path has the same key; the only box whose own name has it; the same two again through the word
    list. None when nothing (or more than one box) fits. Built once for many names."""
    from . import db as D
    alone = D.left_alone_boxes(conn)
    boxes = [b for b in D.flat_boxes(conn) if b["id"] not in alone]  # flat_boxes leaves hidden boxes out
    by_id = {b["id"]: b for b in boxes}
    ensure_table(conn)
    aliases = {k: by_id[i] for k, i in conn.execute("SELECT key, box_id FROM box_aliases") if i in by_id}
    tables = []
    for keyf in (name_key, concept_key):
        by_path = {keyf(b["path"]): b for b in boxes}
        by_name: dict[str, list[dict]] = defaultdict(list)
        for b in boxes:
            by_name[keyf(b["path"].split(" > ")[-1])].append(b)
        tables.append((keyf, by_path, by_name))

    def find(name: str) -> dict | None:
        if not name_key(name):
            return None
        if concept_key(name) in aliases:
            return aliases[concept_key(name)]
        for keyf, by_path, by_name in tables:
            k = keyf(name)
            if k in by_path:
                return by_path[k]
            hits = by_name.get(k, [])
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                return None  # two boxes fit: don't guess
        return None

    return find


def same_box(conn: sqlite3.Connection, name: str) -> dict | None:
    return matcher(conn)(name)


def sibling_with_same_name(conn: sqlite3.Connection, name: str, parent_id: int | None) -> str | None:
    """The name of a box next to where a new one would go that has the same key, if any (names only)."""
    k = name_key(name)
    rows = conn.execute("SELECT name FROM collections WHERE COALESCE(parent_id, 0) = ?", (parent_id or 0,))
    return next((r[0] for r in rows if name_key(r[0]) == k), None)


def known_spelling(tags: str, known: list[str]) -> str:
    """Claude's tags, each written the way the person's tags already spell it when one has the same key."""
    keys, meant = {}, {}
    for t in known:
        keys.setdefault(name_key(t), t)
        meant.setdefault(concept_key(t), t)
    out = []
    for t in (tags or "").split(","):
        t = t.strip()
        if t:
            out.append(keys.get(name_key(t)) or meant.get(concept_key(t), t))
    return ", ".join(out)
