"""A KML file of a box's places (names, notes, pins) for Google My Maps, or to send to a friend."""
from __future__ import annotations

import math
from xml.sax.saxutils import escape


def _num(v):
    try:
        f = float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def placemark(name: str, lat, lon, description: str = "") -> str | None:
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None or abs(la) > 90 or abs(lo) > 180:
        return None
    return (f"<Placemark><name>{escape(name or 'Place')}</name>"
            f"<description>{escape(description)}</description>"
            f"<Point><coordinates>{lo:.6f},{la:.6f},0</coordinates></Point></Placemark>")


def document(title: str, marks: list[str]) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(title)}</name>" + "".join(marks) + "</Document></kml>\n")


def describe(fields: dict, notes: str, url: str) -> str:
    lines = [", ".join(x for x in (fields.get("address"), fields.get("city"), fields.get("country")) if x)]
    for k, label in (("category", "Kind"), ("status", "Status"), ("opening_hours", "Hours"), ("website", "Website")):
        if fields.get(k):
            lines.append(f"{label}: {fields[k]}")
    if notes:
        lines.append(notes)
    if url:
        lines.append(f"Saved from {url}")
    return "\n".join(x for x in lines if x)
