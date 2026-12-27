"""European cities and countries, by the names posts use for them (English, Italian, local).

find_place(text) gives the first one a text names: {"city": "Barcelona", "country": "Spain"}, or
{"city": "", "country": "Spain"} when only the country is named, or None.
"""
from __future__ import annotations

import re

from .about import norm as _norm

_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae", "ß": "ss", "ł": "l", "Ł": "L", "đ": "d"})


def norm(s) -> str:
    """about.norm, plus the letters it can't take apart (København, Gdańsk with ł, Straße)."""
    return _norm(str(s or "").translate(_LETTERS))

# city: (country, other names). Names are matched without accents and ignoring case.
CITIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "Barcelona": ("Spain", ("barcellona", "barna", "bcn")), "Madrid": ("Spain", ()), "Valencia": ("Spain", ()),
    "Seville": ("Spain", ("sevilla", "siviglia")), "Malaga": ("Spain", ()), "Bilbao": ("Spain", ()),
    "Granada": ("Spain", ()), "Palma": ("Spain", ("palma de mallorca",)), "San Sebastian": ("Spain", ("donostia",)),
    "Milan": ("Italy", ("milano",)), "Rome": ("Italy", ("roma",)), "Turin": ("Italy", ("torino",)),
    "Florence": ("Italy", ("firenze",)), "Venice": ("Italy", ("venezia",)), "Naples": ("Italy", ("napoli",)),
    "Bologna": ("Italy", ()), "Genoa": ("Italy", ("genova",)), "Trieste": ("Italy", ("triest",)),
    "Verona": ("Italy", ()), "Palermo": ("Italy", ()), "Bergamo": ("Italy", ()), "Brescia": ("Italy", ()),
    "Parma": ("Italy", ()), "Padua": ("Italy", ("padova",)), "Lecce": ("Italy", ()), "Bari": ("Italy", ()),
    "Como": ("Italy", ()), "Alba": ("Italy", ()), "Cuneo": ("Italy", ()), "Udine": ("Italy", ()),
    "Paris": ("France", ("parigi",)), "Lyon": ("France", ("lione",)), "Marseille": ("France", ("marsiglia",)),
    "Nice": ("France", ("nizza",)), "Bordeaux": ("France", ()),
    "London": ("United Kingdom", ("londra",)), "Edinburgh": ("United Kingdom", ("edimburgo",)),
    "Manchester": ("United Kingdom", ()), "Bristol": ("United Kingdom", ()), "Glasgow": ("United Kingdom", ()),
    "Dublin": ("Ireland", ("dublino",)),
    "Berlin": ("Germany", ("berlino",)), "Munich": ("Germany", ("munchen", "monaco di baviera")),
    "Hamburg": ("Germany", ("amburgo",)), "Cologne": ("Germany", ("koln", "colonia")),
    "Frankfurt": ("Germany", ("francoforte",)), "Leipzig": ("Germany", ("lipsia",)),
    "Amsterdam": ("Netherlands", ()), "Rotterdam": ("Netherlands", ()), "Utrecht": ("Netherlands", ()),
    "The Hague": ("Netherlands", ("den haag", "l aia")),
    "Brussels": ("Belgium", ("bruxelles", "brussel")), "Antwerp": ("Belgium", ("antwerpen", "anversa")),
    "Ghent": ("Belgium", ("gent", "gand")),
    "Copenhagen": ("Denmark", ("copenaghen", "kobenhavn", "kbh")), "Aarhus": ("Denmark", ()),
    "Oslo": ("Norway", ()), "Bergen": ("Norway", ()), "Trondheim": ("Norway", ()), "Stavanger": ("Norway", ()),
    "Stockholm": ("Sweden", ("stoccolma",)), "Gothenburg": ("Sweden", ("goteborg",)), "Malmo": ("Sweden", ()),
    "Helsinki": ("Finland", ()), "Reykjavik": ("Iceland", ()),
    "Lisbon": ("Portugal", ("lisboa", "lisbona")), "Porto": ("Portugal", ("oporto",)),
    "Vienna": ("Austria", ("wien",)), "Salzburg": ("Austria", ("salisburgo",)),
    "Zurich": ("Switzerland", ("zurigo",)), "Geneva": ("Switzerland", ("geneve", "ginevra")),
    "Basel": ("Switzerland", ("basilea",)), "Lugano": ("Switzerland", ()),
    "Prague": ("Czechia", ("praha", "praga")), "Budapest": ("Hungary", ()),
    "Warsaw": ("Poland", ("warszawa", "varsavia")), "Krakow": ("Poland", ("cracovia",)),
    "Gdansk": ("Poland", ("danzica",)), "Athens": ("Greece", ("athina", "atene")),
    "Ljubljana": ("Slovenia", ("lubiana",)), "Zagreb": ("Croatia", ("zagabria",)), "Split": ("Croatia", ()),
    "Tallinn": ("Estonia", ()), "Riga": ("Latvia", ()), "Vilnius": ("Lithuania", ()),
}

# Countries the posts name. Kept separate from about.COUNTRY_NAMES, which also lists non-European ones.
COUNTRIES: dict[str, tuple[str, ...]] = {
    "Italy": ("italia",), "Spain": ("espana", "spagna", "catalonia", "catalunya", "cataluna"),
    "France": ("francia",), "United Kingdom": ("uk", "england", "scotland", "wales", "inghilterra", "scozia"),
    "Ireland": ("irlanda",), "Germany": ("deutschland", "germania"), "Netherlands": ("holland", "nederland", "olanda"),
    "Belgium": ("belgio", "belgique", "belgie"), "Denmark": ("danmark", "danimarca"), "Norway": ("norge", "norvegia"),
    "Sweden": ("sverige", "svezia"), "Finland": ("suomi", "finlandia"), "Iceland": ("islanda",),
    "Portugal": ("portogallo",), "Austria": ("osterreich",), "Switzerland": ("schweiz", "suisse", "svizzera"),
    "Czechia": ("czech republic", "repubblica ceca"), "Hungary": ("ungheria",), "Poland": ("polska", "polonia"),
    "Greece": ("grecia",), "Slovenia": (), "Croatia": ("croazia", "hrvatska"), "Estonia": (), "Latvia": ("lettonia",),
    "Lithuania": ("lituania",),
}


def _names() -> list[tuple[str, str, str]]:
    out = []
    for city, (country, other) in CITIES.items():
        for n in (city, *other):
            out.append((norm(n), city, country))
    for country, other in COUNTRIES.items():
        for n in (country, *other):
            out.append((norm(n), "", country))
    return sorted(out, key=lambda t: -len(t[0]))  # "palma de mallorca" before "palma"


_NAMES = _names()
_RE = re.compile(r"\b(?:" + "|".join(re.escape(n) for n, _, _ in _NAMES) + r")\b")
_BY = {n: (city, country) for n, city, country in reversed(_NAMES)}
# Short names that are also everyday words: they count only written with a capital letter in the post.
_CAPITAL_ONLY = {"nice", "split", "alba", "como", "palma", "uk", "bcn", "kbh", "barna", "porto", "bari", "parma"}


def find_place(text: str) -> dict | None:
    """The European city (or else country) a text names first; a city wins over a country."""
    raw = str(text or "")
    if not raw.strip():
        return None
    found_country = None
    for m in _RE.finditer(norm(raw)):
        n = m.group(0)
        if n in _CAPITAL_ONLY and not re.search(r"\b(?:" + re.escape(n.capitalize()) + "|" + re.escape(n.upper())
                                                + r")\b", raw):
            continue
        city, country = _BY[n]
        if city:
            return {"city": city, "country": country}
        found_country = found_country or {"city": "", "country": country}
    return found_country


def names_of(city: str) -> list[str]:
    """Every name of a city, without accents ("Vienna", "wien")."""
    if city not in CITIES:
        return []
    return [norm(n) for n in (city, *CITIES[city][1])]
