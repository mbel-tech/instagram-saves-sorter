"""Look-alikes and picture words, from CLIP picture fingerprints made on this PC (free, no torch).

Optional: needs the "vision" extra (`py -m pip install -e ".[vision]"`, which brings fastembed and numpy). Without
it, nothing here runs and the rest of the sorter works the same. The models (about 350 MB) download once, the
first time they're needed.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

IMAGE_MODEL = "Qdrant/clip-ViT-B-32-vision"
TEXT_MODEL = "Qdrant/clip-ViT-B-32-text"
MIN_LOOKALIKE = 0.80
MIN_WORD = 0.22
BAD = IMAGE_MODEL + ":unreadable"
_models: dict = {}


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS word_vectors (
        id INTEGER PRIMARY KEY CHECK (id = 1), key TEXT NOT NULL, words TEXT NOT NULL, dim INTEGER NOT NULL,
        mat BLOB NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS vectors (
        post_id INTEGER PRIMARY KEY REFERENCES posts(id) ON DELETE CASCADE,
        dim INTEGER NOT NULL, vec BLOB NOT NULL, model TEXT NOT NULL, updated_at INTEGER NOT NULL)""")


def image_model():
    if "image" not in _models:
        from fastembed import ImageEmbedding
        _models["image"] = ImageEmbedding(IMAGE_MODEL)
    return _models["image"]


def text_model():
    if "text" not in _models:
        from fastembed import TextEmbedding
        _models["text"] = TextEmbedding(TEXT_MODEL)
    return _models["text"]


def load_words() -> list[str]:
    p = Path(__file__).with_name("vision_words.txt")
    seen, out = set(), []
    for line in p.read_text(encoding="utf-8").splitlines():
        w = line.split("#", 1)[0].strip()
        if w and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def _unit(v):
    import numpy as np
    v = np.asarray(v, dtype=np.float32).ravel()
    n = float(np.linalg.norm(v))
    return v / n if n else v


def embed_thumbs(conn: sqlite3.Connection, data_dir: Path, *, model=None, lock=None) -> int:
    """Fingerprint every thumbnail that has none yet. Returns how many were made."""
    import contextlib
    lock = lock or contextlib.nullcontext()
    thumbs = Path(data_dir) / "thumbs"
    with lock:
        ensure_table(conn)
        rows = conn.execute("SELECT p.id, p.shortcode FROM posts p LEFT JOIN vectors v ON v.post_id = p.id "
                            "WHERE v.post_id IS NULL OR v.model NOT IN (?, ?)", (IMAGE_MODEL, BAD)).fetchall()
    todo = [(pid, thumbs / f"{sc}.webp") for pid, sc in rows if (thumbs / f"{sc}.webp").is_file()]
    if not todo:
        return 0
    model = model or image_model()
    made = 0
    for start in range(0, len(todo), 32):
        chunk = todo[start:start + 32]
        try:
            got = list(zip(chunk, model.embed([p for _, p in chunk])))
        except Exception:  # one unreadable picture spoils the batch: do these one at a time
            got = []
            for item in chunk:
                try:
                    got.append((item, next(iter(model.embed([item[1]])))))
                except Exception:
                    got.append((item, None))  # remembered as unreadable, not retried every publish
        with lock:
            with conn:
                for (pid, _), v in got:
                    if v is None:
                        conn.execute("INSERT OR REPLACE INTO vectors (post_id, dim, vec, model, updated_at) "
                                     "VALUES (?, 0, x'', ?, ?)", (pid, BAD, int(time.time())))
                        continue
                    u = _unit(v)
                    conn.execute("INSERT OR REPLACE INTO vectors (post_id, dim, vec, model, updated_at) "
                                 "VALUES (?, ?, ?, ?, ?)", (pid, len(u), u.tobytes(), IMAGE_MODEL, int(time.time())))
                    made += 1
    return made


def _matrix(conn, post_ids):
    import numpy as np
    ensure_table(conn)
    ids, rows = [], []
    for pid, dim, blob in conn.execute("SELECT post_id, dim, vec FROM vectors WHERE model = ? ORDER BY post_id",
                                       (IMAGE_MODEL,)):
        if pid in post_ids:
            v = np.frombuffer(blob, dtype=np.float32)
            if len(v) == dim and (not rows or dim == len(rows[0])):
                ids.append(pid)
                rows.append(v)
    return ids, (np.vstack(rows) if rows else np.zeros((0, 0), dtype=np.float32))


def neighbours(conn, post_ids: set[int], k: int = 8, min_score: float = MIN_LOOKALIKE) -> dict[int, list[int]]:
    """For each post, up to k others among post_ids (published only) that look alike, most alike first."""
    import numpy as np
    ids, m = _matrix(conn, post_ids)
    out: dict[int, list[int]] = {}
    if len(ids) < 2:
        return out
    sims = m @ m.T
    np.fill_diagonal(sims, -1)
    for i, pid in enumerate(ids):
        order = np.argsort(-sims[i], kind="stable")[:k]
        near = [ids[j] for j in order if sims[i, j] >= min_score]
        if near:
            out[pid] = near
    return out


def _words_key(words: list[str]) -> str:
    import hashlib
    return hashlib.sha256((TEXT_MODEL + "\n" + "\n".join(words)).encode("utf-8")).hexdigest()


def cache_word_vectors(conn, words: list[str], *, model=None, lock=None) -> bool:
    """Embed the word list once (outside the library lock) and keep it; again only when the list changes."""
    import contextlib
    import json
    import numpy as np
    lock = lock or contextlib.nullcontext()
    key = _words_key(words)
    with lock:
        ensure_table(conn)
        row = conn.execute("SELECT key FROM word_vectors WHERE id = 1").fetchone()
    if row and row[0] == key:
        return False
    model = model or text_model()
    w = np.vstack([_unit(v) for v in model.embed([f"a photo of {x}" for x in words])]).astype(np.float32)
    with lock:
        with conn:
            conn.execute("INSERT OR REPLACE INTO word_vectors (id, key, words, dim, mat) VALUES (1, ?, ?, ?, ?)",
                         (key, json.dumps(words), w.shape[1], w.tobytes()))
    return True


def picture_words(conn, post_ids, words: list[str] | None = None, top: int = 3, min_score: float = MIN_WORD, *,
                  model=None) -> dict[int, list[str]]:
    """Up to `top` words that describe each picture. With `model`, embeds `words` now (tests); otherwise uses
    the cached word vectors (cache_word_vectors), and never loads a model."""
    import json
    import numpy as np
    ids, m = _matrix(conn, set(post_ids))
    if not ids:
        return {}
    if model is not None:
        w = np.vstack([_unit(v) for v in model.embed([f"a photo of {x}" for x in words])])
    else:
        row = conn.execute("SELECT words, dim, mat FROM word_vectors WHERE id = 1").fetchone()
        if not row:
            return {}
        words = json.loads(row[0])
        w = np.frombuffer(row[2], dtype=np.float32).reshape(len(words), row[1])
    if not words or w.shape[1] != m.shape[1]:
        return {}
    sims = m @ w.T
    out = {}
    for i, pid in enumerate(ids):
        order = np.argsort(-sims[i], kind="stable")[:top]
        got = [words[j] for j in order if sims[i, j] >= min_score]
        if got:
            out[pid] = got
    return out


def search_picture(conn, image, *, model=None, k: int = 24, exclude: set[int] | None = None,
                   lock=None) -> list[tuple[int, float]]:
    """The k saves that look most like `image` (a path or PIL image), with scores. Merged posts are left out.
    The picture is embedded outside `lock`; only the library reads hold it."""
    import contextlib
    import numpy as np
    lock = lock or contextlib.nullcontext()
    model = model or image_model()
    q = _unit(next(iter(model.embed([image]))))
    with lock:
        ensure_table(conn)
        merged = {r[0] for r in conn.execute("SELECT post_id FROM merges")} \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='merges'").fetchone() else set()
        allowed = {r[0] for r in conn.execute("SELECT id FROM posts")} - merged - (exclude or set())
        ids, m = _matrix(conn, allowed)
    if not ids or m.shape[1] != len(q):
        return []
    sims = m @ q
    order = np.argsort(-sims, kind="stable")[:k]
    return [(ids[j], float(sims[j])) for j in order]


def refresh(conn, data_dir: Path, *, lock=None) -> str:
    """Fingerprint new thumbnails before a publish, if the vision extra is installed. Never raises."""
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return ""
    try:
        n = embed_thumbs(conn, data_dir, lock=lock)
        cache_word_vectors(conn, load_words(), lock=lock)
        return f"{n} new picture fingerprints." if n else ""
    except Exception as e:  # a bonus: the dashboard is published anyway
        return f"Look-alikes skipped this time ({e})."
