"""Find coordinates for a place with OpenStreetMap's free Nominatim service (one request at a time)."""
import json
import threading
import time
import urllib.parse
import urllib.request

_URL = "https://nominatim.openstreetmap.org/search"
_lock = threading.Lock()
_last = 0.0


def _fetch(q: str, **extra) -> list[dict]:
    global _last
    with _lock:  # Nominatim's usage policy: at most one request per second
        wait = 1.0 - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(
            _URL + "?" + urllib.parse.urlencode({"q": q, "format": "json", "limit": 1, **extra}),
            headers={"User-Agent": "personal-saved-posts-sorter/0.2"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            _last = time.monotonic()


def geocode(fields: dict) -> tuple[str, str] | None:
    parts = [fields.get(k, "") for k in ("name", "address", "city", "country")]
    q = ", ".join(p.strip() for p in parts if p and p.strip())
    if not q:
        return None
    hits = _fetch(q)
    if not hits and fields.get("name"):
        q2 = ", ".join(p.strip() for p in parts[1:] if p and p.strip())
        hits = _fetch(q2) if q2 else []
    return (str(hits[0]["lat"]), str(hits[0]["lon"])) if hits else None


def search(q: str) -> dict | None:
    """The best OpenStreetMap match for q, with its address parts and name, or None."""
    hits = _fetch(q, addressdetails=1, namedetails=1, extratags=1)
    return hits[0] if hits else None
