"""One-off: make the phone tile pictures (square, sharp, dark fade at the bottom) from free Unsplash photos.

The person picked these photos on 2026-12-21 and 2026-12-25, one card per box (Unsplash License: free to use, no permission
needed). The fade is baked in so white text stays readable in the widget and on the dashboard's Home.
Run from the repo root with Pillow installed:  python tools/make_tiles.py
The PC app never runs this; the finished JPEGs are committed in sorter/dashboard/tiles/.
"""
import io
import sys
import urllib.request
from pathlib import Path

from PIL import Image

PHOTOS = {
    "media": "1784149703731-98f174de6b53",      # bookshelf with a film clapperboard
    "places": "1478436127897-769e1b3f0f36",     # red torii gate path, Kyoto
    "food": "1638866281450-3933540af86a",       # bowl of ramen
    "workouts": "1544367567-0f2fcb009e0b",      # yoga silhouette at sunset
    "shopping": "1567401893414-76b7b1e5a7a5",   # wall of clothes
    "tattoo": "1596167282926-fee2fc025cbb",     # colour rose tattoo
    "furniture": "1640938776314-4d303f8a1380",  # wooden chair on a yellow wall
    # Dashboard Home only (the widget keeps one Media photo for the four boxes below):
    "videogames": "1786919095165-ccae4671c820",  # row of arcade machines
    "books": "1550399105-c4db5fb85c18",         # piles of old books
    "films": "1485846234645-a62644f84728",      # film clapperboard
    "podcasts": "1776690329305-fb4141bd528a",   # microphone on blue
    "ai": "1527430253228-e93688616381",         # blue tin robot
    "repos": "1515879218367-8466d910aaa4",      # colourful code on a screen
    "study": "1568667256549-094345857637",        # curved library wall
    "art": "1571033690858-b336bfa1dd0f",        # white statue on red
    "diy": "1550376026-7375b92bb318",           # shelves of coloured wool
}
OUT = Path(__file__).resolve().parent.parent / "sorter" / "dashboard" / "tiles"
SIZE, QUALITY, MAX_BYTES = 600, 78, 60 * 1024
FADE_FROM, FADE_ALPHA = 0.45, 0.62  # the fade starts 45% down and ends at 62% black


def fade(im: Image.Image) -> Image.Image:
    mask = Image.new("L", (1, SIZE))
    start = int(SIZE * FADE_FROM)
    for y in range(SIZE):
        t = max(0.0, (y - start) / (SIZE - start))
        mask.putpixel((0, y), int(255 * FADE_ALPHA * t ** 1.3))
    return Image.composite(Image.new("RGB", im.size, (0, 0, 0)), im, mask.resize(im.size))


def make(photo_id: str) -> bytes:
    url = f"https://images.unsplash.com/photo-{photo_id}?w=900&q=85"
    raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "tile-maker"}), timeout=30).read()
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    side = min(im.size)
    left, top = (im.width - side) // 2, (im.height - side) // 2
    im = fade(im.crop((left, top, left + side, top + side)).resize((SIZE, SIZE), Image.LANCZOS))
    q = QUALITY
    while True:
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        if buf.tell() <= MAX_BYTES or q <= 40:
            return buf.getvalue()
        q -= 6


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    wanted = sys.argv[1:] or list(PHOTOS)  # name some to make only those
    for group in wanted:
        pid = PHOTOS[group]
        data = make(pid)
        (OUT / f"{group}.jpg").write_bytes(data)
        print(group, len(data), "bytes", file=sys.stderr)
