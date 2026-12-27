"""Write the dashboard snapshot as a static site folder (served locally and deployed to Cloudflare Pages)."""
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .. import db as D
from .. import scrapbook as SB
from .phone import phone_data, widget_choice
from .snapshot import build_snapshot, load_settings, widget_data
from .tosort_deck import deck as tosort_deck

HERE = Path(__file__).resolve().parent.parent
APP_DIR = HERE / "dashboard"
LEAFLET_DIR = HERE / "static" / "leaflet"
PHONE_DIR = APP_DIR / "phone"
TILES_DIR = APP_DIR / "tiles"
FONTS_DIR = APP_DIR / "fonts"  # the scrapbook's two typefaces, with their licences
MAX_FILES = 19_000  # Cloudflare Pages Free allows 20,000 files per deploy
HEADERS = "/*\n  X-Robots-Tag: noindex\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: no-referrer\n"


@dataclass
class SiteSummary:
    posts: int
    cards: int
    thumbs: int
    missing_thumbs: int
    files: int


def _today_oslo() -> str:
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Oslo")).date().isoformat()
    except Exception:  # Windows without the tzdata package: the PC's own date is close enough
        return datetime.now().date().isoformat()


def _retry(fn, tries: int = 5):
    """Windows refuses to rename a folder while any file in it is open (a preview tab, the virus scanner):
    wait a moment and try again."""
    for n in range(tries):
        try:
            return fn()
        except PermissionError:
            if n == tries - 1:
                raise
            time.sleep(0.3 * (n + 1))


def _swap(tmp: Path, out_dir: Path) -> None:
    """Put the new site in place of the old one. On failure the old site stays where it was."""
    old = out_dir.with_name(out_dir.name + ".old")
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
        if old.exists():  # a leftover we cannot delete: step around it
            old = out_dir.with_name(f"{out_dir.name}.old-{time.time_ns()}")
    try:
        if out_dir.exists():
            _retry(lambda: os.replace(out_dir, old))
        try:
            _retry(lambda: os.replace(tmp, out_dir))
        except OSError:
            if old.exists() and not out_dir.exists():
                os.replace(old, out_dir)  # put the old site back
            raise
    except OSError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f"The dashboard folder is in use ({e}). Close any window showing it, then try again.") from e
    shutil.rmtree(old, ignore_errors=True)


def _dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def phone_view_html() -> str:
    """The box view page as ONE file: Scriptable loads it with loadHTML, where the page cannot fetch site files
    (they sit behind Cloudflare Access), so its CSS, Leaflet and script are put inline."""
    parts = {"/*__LEAFLET_CSS__*/": LEAFLET_DIR / "leaflet.css", "/*__VIEW_CSS__*/": PHONE_DIR / "view.css",
             "/*__LEAFLET_JS__*/": LEAFLET_DIR / "leaflet.js", "/*__VIEW_JS__*/": PHONE_DIR / "view.js"}
    html = (PHONE_DIR / "view.html").read_text(encoding="utf-8")
    for mark, path in parts.items():
        text = path.read_text(encoding="utf-8").replace("</script", "<\\/script").replace("</style", "<\\/style")
        html = html.replace(mark, text, 1)
    return html


def _add_covers(conn, index: dict, pics_dir: Path) -> dict[str, Path]:
    """Mark the posts that have a fetched cover, poster, landmark photo or meal crop: "cv" is its file name in thumbs/.
    The name carries the picture's date, because the phone keeps thumbnails for good. Leave alone and hidden: skipped."""
    off = D.left_alone_boxes(conn) | D.hidden_boxes(conn)
    skip = {pid for pid, box in conn.execute("SELECT post_id, collection_id FROM post_collections") if box in off}
    out = {}
    for p in index["posts"]:
        src = pics_dir / f"{p['sc']}.webp"
        if p["id"] in skip or not src.is_file():
            continue
        p["cv"] = f"{p['sc']}-c{int(src.stat().st_mtime)}"
        out[p["cv"]] = src
    return out


def write_site(conn, data_dir: Path, out_dir: Path, *, now: int | None = None) -> SiteSummary:
    """Build into a fresh <out_dir>.tmp, then swap it in, so nothing stale survives a re-publish."""
    data_dir, out_dir = Path(data_dir), Path(out_dir)
    now = int(time.time()) if now is None else now
    settings = load_settings(data_dir)
    snap = build_snapshot(conn, hidden_boxes=settings["hidden_boxes"], now=now)
    thumbs_src = data_dir / "thumbs"
    present = [sc for sc in snap.thumbs if (thumbs_src / f"{sc}.webp").is_file()]
    covers = _add_covers(conn, snap.index, data_dir / "pics")
    app_files = [p for p in APP_DIR.iterdir() if p.is_file()]
    leaflet_files = [p for p in LEAFLET_DIR.rglob("*") if p.is_file()]
    phone_index, phone_groups = phone_data(conn, snap, thumbs_src, widget_choice(settings.get("phone_widget")))
    tosort = tosort_deck(conn, snap, thumbs_src)
    phone_index["tosort"] = {"count": len(tosort["posts"]), "left": tosort["left"]}
    # Every stock photo goes up (none has a save in it): the widget shows a few, the dashboard's Home the rest.
    tiles = sorted(p.stem for p in TILES_DIR.glob("*.jpg"))
    fonts = [p for p in FONTS_DIR.iterdir() if p.is_file()]
    big_src = data_dir / "big"
    book = SB.phone_data(conn, snap, big_src)
    big = [snap.cards[s["p"]]["sc"] for s in book["scraps"] if "big" in s]  # one sharp photo per scrap
    total = len(app_files) + len(leaflet_files) + len(fonts) + len(big) + 1 + 3 + len(snap.cards) + len(present) \
        + len(covers) \
        + 3 + len(phone_groups) + len(tiles)
    if total > MAX_FILES:
        raise ValueError(f"The dashboard would have {total:,} files; Cloudflare Pages Free allows 20,000. "
                         "Hide some boxes from the phone, or ask for thumbnails to move to R2.")

    tmp = out_dir.with_name(out_dir.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "data" / "cards").mkdir(parents=True)
    (tmp / "thumbs").mkdir()
    for p in app_files:
        if p.name == "sw.js":
            (tmp / p.name).write_text(p.read_text(encoding="utf-8").replace("__VERSION__", str(now)), encoding="utf-8")
        else:
            shutil.copy2(p, tmp / p.name)
    for p in leaflet_files:
        dest = tmp / "leaflet" / p.relative_to(LEAFLET_DIR)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    (tmp / "_headers").write_text(HEADERS, encoding="utf-8")
    _dump(tmp / "data" / "index.json", snap.index)
    project = str(settings.get("cloudflare_project") or "")
    _dump(tmp / "data" / "widget.json",
          widget_data(snap, _today_oslo(), f"https://{project}.pages.dev" if project else ""))
    for pid, card in snap.cards.items():
        _dump(tmp / "data" / "cards" / f"{pid}.json", card)
    for sc in present:
        shutil.copy2(thumbs_src / f"{sc}.webp", tmp / "thumbs" / f"{sc}.webp")
    for name, src in covers.items():
        shutil.copy2(src, tmp / "thumbs" / f"{name}.webp")
    _dump(tmp / "data" / "scrapbook.json", book)
    (tmp / "big").mkdir()
    for sc in big:
        shutil.copy2(big_src / f"{sc}.webp", tmp / "big" / f"{sc}.webp")
    (tmp / "fonts").mkdir()
    for p in fonts:
        shutil.copy2(p, tmp / "fonts" / p.name)
    (tmp / "data" / "phone").mkdir()
    _dump(tmp / "data" / "phone" / "index.json", phone_index)
    for g, data in phone_groups.items():
        _dump(tmp / "data" / "phone" / f"{g}.json", data)
    _dump(tmp / "data" / "phone" / "tosort.json", tosort)
    (tmp / "phone").mkdir()
    (tmp / "phone" / "view.html").write_text(phone_view_html(), encoding="utf-8")
    if tiles:
        (tmp / "tiles").mkdir()
        for g in tiles:
            shutil.copy2(TILES_DIR / f"{g}.jpg", tmp / "tiles" / f"{g}.jpg")

    _swap(tmp, out_dir)
    files = sum(1 for p in out_dir.rglob("*") if p.is_file())
    return SiteSummary(posts=len(snap.index["posts"]), cards=len(snap.cards), thumbs=len(present),
                       missing_thumbs=len(snap.thumbs) - len(present), files=files)
