"""Parse Instagram's "Download your information" JSON export (saved posts and collections).

Pure functions: no database, no network.
"""
from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

_SHORTCODE_RE = re.compile(r"instagram\.com/(?:[A-Za-z0-9._]+/)?(?:p|reel|reels|tv)/(?!audio/)([A-Za-z0-9_-]+)")
MAX_ENTRY_BYTES = 200 * 1024 * 1024
_POSTS_FILE_RE = re.compile(r"^saved_posts(_\d+)?\.json$")
_COLLECTIONS_FILE_RE = re.compile(r"^saved_collections(_\d+)?\.json$")


@dataclass(frozen=True)
class SavedPost:
    shortcode: str
    url: str
    author: str
    saved_at: int
    # What the 2026 export also says about the post, so Claude can often file it without asking Instagram.
    caption: str = field(default="", compare=False)
    hashtags: str = field(default="", compare=False)
    partners: str = field(default="", compare=False)
    kind: str = field(default="", compare=False)  # "reel" or "p" from the post's link; "" when not known


@dataclass(frozen=True)
class CollectionEntry:
    name: str
    created_at: int | None
    posts: list[SavedPost] = field(default_factory=list, hash=False, compare=True)


@dataclass
class ExportData:
    posts: list[SavedPost]
    collections: list[CollectionEntry]
    skipped: int = 0


def shortcode_from_url(url: str) -> str | None:
    m = _SHORTCODE_RE.search(url or "")
    return m.group(1) if m else None


def canonical_url(shortcode: str) -> str:
    return f"https://www.instagram.com/p/{shortcode}/"


def fix_text(s: str) -> str:
    """Repair Instagram's mojibake (UTF-8 bytes written as \\u00xx escapes)."""
    if not s:
        return s
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _entries(row: dict) -> list[dict]:
    smd = row.get("string_map_data") or {}
    out = [e for e in smd.values() if isinstance(e, dict)]
    out += [e for e in (row.get("label_values") or []) if isinstance(e, dict)]
    return out


def _ts(v) -> int | None:
    try:
        t = int(v)
    except (TypeError, ValueError):
        return None
    return t // 1000 if t > 100_000_000_000 else t


def _row_fields(row: dict) -> tuple[str | None, str, int | None]:
    """Return (url, name_value, timestamp) from either known row shape.

    The url is the first href or value that contains a post shortcode; the name is the
    first value that is not a link.
    """
    url, value, ts = None, "", None
    for entry in _entries(row):
        for cand in (entry.get("href"), entry.get("value")):
            if url is None and isinstance(cand, str) and shortcode_from_url(cand):
                url = cand
        v = entry.get("value")
        if not value and isinstance(v, str) and v and not v.startswith("http"):
            value = v
        if ts is None and entry.get("timestamp"):
            ts = _ts(entry["timestamp"])
    if ts is None and row.get("timestamp"):
        ts = _ts(row["timestamp"])
    return url, value, ts


def _post_from_row(row: dict, author_fallback: str = "") -> SavedPost | None:
    url, value, ts = _row_fields(row)
    code = shortcode_from_url(url or "")
    if not code:
        return None
    author = fix_text(row.get("title") or value or author_fallback)
    return SavedPost(code, canonical_url(code), author, ts or 0)


_PROFILE_RE = re.compile(r"instagram\.com/([A-Za-z0-9._]+)/?(?:\?.*)?$")
_OWNER_TITLES = {"owner", "titolare", "propietario", "propriétaire", "inhaber", "eigenaar", "eier", "ägare"}


def _nested(entry: dict) -> list[list[dict]]:
    """The items of a nested "dict" entry, each as its own list of label/value entries."""
    out = []
    for item in entry.get("dict") or []:
        if isinstance(item, dict) and isinstance(item.get("dict"), list):
            out.append([e for e in item["dict"] if isinstance(e, dict)])
    return out


def _username(item: list[dict]) -> str:
    """An owner item is (profile URL, display name, username): the last plain value wins.

    The profile URL is only a fallback, because it is sometimes a redirect link.
    """
    vals = [e["value"] for e in item if isinstance(e.get("value"), str) and e["value"].strip()
            and not e["value"].startswith("http")]
    if vals:
        return vals[-1].strip()
    for e in item:
        m = _PROFILE_RE.search(str(e.get("href") or e.get("value") or ""))
        if m and not shortcode_from_url(str(e.get("value") or "")):
            return m.group(1)
    return ""


def _owner(entries: list[dict]) -> str:
    """The post's author from the 2026 layout, whatever language the labels are in.

    Prefers a nested entry titled "Owner" (or its translation), else the first nested entry
    whose item links to a profile (the owner comes before brand partners).
    """
    groups = [e for e in entries if isinstance(e.get("dict"), list)]
    named = [g for g in groups if str(g.get("title", "")).strip().lower() in _OWNER_TITLES]
    for g in named + groups:
        for item in _nested(g):
            if any(_PROFILE_RE.search(str(e.get("value") or "")) for e in item) or g in named:
                name = _username(item)
                if name:
                    return name
    return ""


_CAPTION_LABELS = {"caption", "didascalia", "légende", "leyenda", "pie de foto", "bildunterschrift",
                   "beschriftung", "bijschrift", "bildetekst", "bildtekst", "bildtext", "legenda", "kuvateksti"}
_HASHTAG_TITLES = {"hashtag", "hashtags"}
_PARTNER_TITLES = {"brand partner", "brand partners", "partner del brand", "markenpartner", "partenaire de marque",
                   "socio de marca"}
_KIND_RE = re.compile(r"instagram\.com/(?:[A-Za-z0-9._]+/)?(p|reel|reels|tv)/")


def _kind(url: str) -> str:
    m = _KIND_RE.search(url or "")
    return "" if not m else ("p" if m.group(1) == "p" else "reel")


def _names(group: dict) -> list[str]:
    out = []
    for item in _nested(group):
        n = _username(item)
        if n and n not in out:
            out.append(n)
    return out


def _post_from_entries(entries: list[dict], ts: int | None) -> SavedPost | None:
    code, link = None, ""
    for e in entries:
        for cand in (e.get("href"), e.get("value")):
            if code is None and isinstance(cand, str):
                code = shortcode_from_url(cand)
                link = cand if code else ""
    if not code:
        return None
    caps = []
    for e in entries:
        v = e.get("value")
        if str(e.get("label", "")).strip().lower() in _CAPTION_LABELS and isinstance(v, str) and v.strip() \
                and fix_text(v).strip() not in caps:
            caps.append(fix_text(v).strip())
    title = lambda g: str(g.get("title", "")).strip().lower()
    tags = [n for g in entries if isinstance(g.get("dict"), list) and title(g) in _HASHTAG_TITLES for n in _names(g)]
    partners = [n for g in entries if isinstance(g.get("dict"), list) and title(g) in _PARTNER_TITLES
                for n in _names(g)]
    return SavedPost(code, canonical_url(code), fix_text(_owner(entries)), ts or 0,
                     caption="\n\n".join(caps), hashtags=", ".join(fix_text(t) for t in tags),
                     partners=", ".join(fix_text(p) for p in partners), kind=_kind(link))


def _list_post(row) -> SavedPost | None:
    if not isinstance(row, dict) or not isinstance(row.get("label_values"), list):
        return None
    entries = [e for e in row["label_values"] if isinstance(e, dict)]
    return _post_from_entries(entries, _ts(row.get("timestamp")))


def _list_collection(row) -> tuple[CollectionEntry | None, int]:
    if not isinstance(row, dict) or not isinstance(row.get("label_values"), list):
        return None, 1
    entries = [e for e in row["label_values"] if isinstance(e, dict)]
    name = next((e["value"] for e in entries if isinstance(e.get("value"), str) and e["value"]
                 and not e["value"].startswith("http")), "")
    if not name:
        return None, 1
    col = CollectionEntry(fix_text(name), _ts(row.get("timestamp")), [])
    skipped = 0
    for g in entries:
        if not isinstance(g.get("dict"), list):
            continue
        for item in _nested(g):
            p = _post_from_entries(item, None)
            if p is not None:
                col.posts.append(p)
            else:
                skipped += 1
    return col, skipped


def _parse_posts(data) -> tuple[list[SavedPost], int]:
    if isinstance(data, list):
        posts = [p for p in (_list_post(r) for r in data) if p is not None]
        return posts, len(data) - len(posts)
    rows = data.get("saved_saved_media") or []
    posts = [p for p in (_post_from_row(r) for r in rows if isinstance(r, dict)) if p is not None]
    return posts, len(rows) - len(posts)


def parse_saved_posts(data) -> list[SavedPost]:
    return _parse_posts(data)[0]


def _parse_collections(data) -> tuple[list[CollectionEntry], int]:
    if isinstance(data, list):
        cols, skipped = [], 0
        for r in data:
            c, n = _list_collection(r)
            skipped += n
            if c is not None:
                cols.append(c)
        return cols, skipped
    rows = data.get("saved_saved_collections") or []
    out: list[CollectionEntry] = []
    current: CollectionEntry | None = None
    skipped = 0
    for row in rows:
        if not isinstance(row, dict):
            skipped += 1
            continue
        url, value, ts = _row_fields(row)
        code = shortcode_from_url(url or "")
        if not code:
            # A row with a name but no post link starts a collection. Instagram titles it
            # "Collection" in English; other languages may use another word.
            if value or row.get("title") == "Collection":
                current = CollectionEntry(fix_text(value), ts, [])
                out.append(current)
            else:
                skipped += 1
            continue
        if current is None:
            skipped += 1
            continue
        current.posts.append(SavedPost(code, canonical_url(code), fix_text(value), ts or 0))
    return out, skipped


def parse_collections(data) -> list[CollectionEntry]:
    return _parse_collections(data)[0]


def _dedupe(posts: list[SavedPost]) -> list[SavedPost]:
    best: dict[str, SavedPost] = {}
    for p in posts:
        old = best.get(p.shortcode)
        if old is None:
            best[p.shortcode] = p
            continue
        keep = p if (p.saved_at and (not old.saved_at or p.saved_at < old.saved_at)) else old
        other = old if keep is p else p
        best[p.shortcode] = SavedPost(keep.shortcode, keep.url, keep.author, keep.saved_at,
                                      caption=keep.caption or other.caption, hashtags=keep.hashtags or other.hashtags,
                                      partners=keep.partners or other.partners, kind=keep.kind or other.kind)
    return list(best.values())


def _merge_collections(cols: list[CollectionEntry]) -> list[CollectionEntry]:
    merged: dict[str, CollectionEntry] = {}
    for c in cols:
        if c.name in merged:
            merged[c.name].posts.extend(c.posts)
        else:
            merged[c.name] = CollectionEntry(c.name, c.created_at, list(c.posts))
    return list(merged.values())


def read_export(path: Path) -> ExportData:
    """Read an export .zip or unzipped folder and return its saved posts and collections."""
    path = Path(path)
    blobs: list[tuple[str, bytes]] = []
    if path.is_dir():
        for f in sorted(path.rglob("*.json")):
            if _POSTS_FILE_RE.match(f.name) or _COLLECTIONS_FILE_RE.match(f.name):
                if f.stat().st_size > MAX_ENTRY_BYTES:
                    raise ValueError(f"{f.name} is too large to be a saved-posts file.")
                blobs.append((f.name, f.read_bytes()))
    else:
        try:
            with zipfile.ZipFile(path) as z:
                for info in sorted(z.infolist(), key=lambda i: i.filename):
                    name = info.filename.rsplit("/", 1)[-1]
                    if _POSTS_FILE_RE.match(name) or _COLLECTIONS_FILE_RE.match(name):
                        if info.file_size > MAX_ENTRY_BYTES:
                            raise ValueError(f"{name} is too large to be a saved-posts file.")
                        blobs.append((name, z.read(info)))
        except zipfile.BadZipFile as e:
            raise ValueError("This is not a zip file. Upload the zip Instagram emailed you, "
                             "in JSON format, or a folder containing saved_posts.json.") from e

    posts: list[SavedPost] = []
    cols: list[CollectionEntry] = []
    skipped = 0
    found = False
    for name, raw in blobs:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"{name} is not valid JSON. Request the export in JSON format.") from e
        if not (isinstance(data, dict) or (isinstance(data, list)
                                            and all(isinstance(r, dict) for r in data))):
            raise ValueError(f"{name} does not look like an Instagram saved-items file.")
        found = True
        if _POSTS_FILE_RE.match(name):
            p, n = _parse_posts(data)
            posts.extend(p)
        else:
            c, n = _parse_collections(data)
            cols.extend(c)
        skipped += n
    if not found:
        raise ValueError("No saved_posts.json or saved_collections.json found. Request the export "
                         "in JSON format (not HTML) and include saved items. If Instagram split "
                         "your export into several zips, try the other parts.")
    return ExportData(_dedupe(posts), _merge_collections(cols), skipped)
