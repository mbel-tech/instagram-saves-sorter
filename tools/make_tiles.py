"""One-off: make the phone widget's tile pictures (blurred, square) from free Unsplash photos.

The person picked these photos on 2026-12-20 (Unsplash License: free to use, no permission needed).
Run from the repo root with Pillow installed:  python tools/make_tiles.py
The PC app never runs this; the finished JPEGs are committed in sorter/dashboard/tiles/.
"""
import io
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageFilter

PHOTOS = {
    "media": "1626814026160-2237a95fc5a0",   # wall of VHS tapes
    "places": "1516483638261-f4dbaf036963",  # Manarola, Italy
    "food": "1761314025602-d9a27593476f",    # chopsticks lifting a sushi roll
}
OUT = Path(__file__).resolve().parent.parent / "sorter" / "dashboard" / "tiles"
SIZE, BLUR, QUALITY, MAX_BYTES = 600, 12, 70, 60 * 1024


def make(photo_id: str) -> bytes:
    url = f"https://images.unsplash.com/photo-{photo_id}?w=800&q=80"
    raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "tile-maker"}), timeout=30).read()
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    side = min(im.size)
    left, top = (im.width - side) // 2, (im.height - side) // 2
    im = im.crop((left, top, left + side, top + side)).resize((SIZE, SIZE), Image.LANCZOS)
    im = im.filter(ImageFilter.GaussianBlur(BLUR))
    q = QUALITY
    while True:
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q, optimize=True)
        if buf.tell() <= MAX_BYTES or q <= 30:
            return buf.getvalue()
        q -= 10


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for group, pid in PHOTOS.items():
        data = make(pid)
        (OUT / f"{group}.jpg").write_bytes(data)
        print(group, len(data), "bytes", file=sys.stderr)
