"""Places from the documents → settlements with coordinates (map in the family tree).

In the documents a place is written any which way: with a preposition and in a
grammatical case ("w Exampelowie", "въ Ексампелеві"), letter-spaced
("E X A M P E L O W"), in Latin or Cyrillic. We reduce it to the settlement
name by the word skeleton (search.skel: Cyrillic and Latin alike).

The toolkit ships no gazetteer: the list of places is the user's CSV at
``config.path("places")`` (default ``config/places.csv``, see
``config/places.example.csv``) with the columns::

    name,variants,lat,lon,admin

* ``name``     — the name shown in the tree;
* ``variants`` — spellings found in the documents, separated by ``|``. Each is
  compared by its skeleton, so diacritics and script do not matter, and its
  trailing vowels are dropped so inflected forms still match. A variant
  matches anywhere inside the value (the start of a word is often garbled by
  HTR); prefix it with ``^`` to require a match at the start. The name itself
  is always tried as well;
* ``lat``, ``lon`` — coordinates; when empty they are looked up once in
  OpenStreetMap (Nominatim) by "name, admin" and cached in place_geo (unless
  ``[places] geocode = false``);
* ``admin``    — region/district, used for geocoding and disambiguation.

Order matters: the first row that matches wins, so put a place whose
variants are contained in another place's variants after the longer one.
Lines starting with ``#`` are comments. Without the file nothing is matched.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import cfg, path
from .search import skel

NOMINATIM = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "metrikon-genealogy-toolkit/1.0"
# Prepositions in front of a place name (Polish, Ukrainian/Russian, German, Latin).
_PREP = re.compile(r"^(z|ze|w|we|в|въ|з|із|с|до|na|in|aus|zu|de|ex)\s+")
# Transliteration loses ł, ż etc., so fold them first.
_FOLD = str.maketrans("łżźśćńóąę", "lzzscnoae")


@dataclass(frozen=True)
class Place:
    name: str
    keys: tuple[str, ...]          # skeletons; "^" prefix = must match at the start
    lat: float | None
    lon: float | None
    admin: str

    @property
    def query(self) -> str:
        return f"{self.name}, {self.admin}" if self.admin else self.name


def _skeleton(value: str) -> str:
    s = value.strip().lower()
    if re.fullmatch(r"(\w\s+){2,}\w\.?", s):          # "E X A M P E L O W"
        s = s.replace(" ", "")
    s = _PREP.sub("", s)
    s = s.translate(_FOLD)
    return "".join(skel(w) for w in re.findall(r"\w+", s))


def _key(variant: str) -> str | None:
    anchored = variant.strip().startswith("^")
    k = _skeleton(variant.strip().lstrip("^"))
    k = re.sub(r"[aeiou]+$", "", k)                    # inflected endings differ
    if len(k) < 3:
        return None
    return "^" + k if anchored else k


def _float(v: str | None) -> float | None:
    try:
        return float(v) if v and v.strip() else None
    except ValueError:
        return None


def load(csv_path: Path) -> list[Place]:
    """Read a gazetteer CSV (see the module docstring)."""
    out = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        rows = csv.DictReader(line for line in f if line.strip() and not line.lstrip().startswith("#"))
        for r in rows:
            name = (r.get("name") or "").strip()
            if not name:
                continue
            variants = [v for v in (r.get("variants") or "").split("|") if v.strip()]
            keys = []
            for v in variants + [name]:
                k = _key(v)
                if k and k not in keys:
                    keys.append(k)
            out.append(Place(name, tuple(keys), _float(r.get("lat")), _float(r.get("lon")),
                             (r.get("admin") or "").strip()))
    return out


_cache: dict = {}


def gazetteer() -> list[Place]:
    """The user's gazetteer, re-read when the file changes; [] without a file."""
    p = path("places")
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return []
    if _cache.get("key") != (str(p), mtime):
        _cache.update(key=(str(p), mtime), places=load(p))
    return _cache["places"]


def canonical(value: str | None) -> str | None:
    """"w Exampelowie" → "Example Village"; unknown or illegible — None."""
    if not value:
        return None
    k = _skeleton(value)
    if not k:
        return None
    for place in gazetteer():
        for key in place.keys:
            if (k.startswith(key[1:]) if key.startswith("^") else key in k):
                return place.name
    return None


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS place_geo (name TEXT PRIMARY KEY, lat REAL, lon REAL,"
                 " osm TEXT, fetched_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")


def geocode(conn: sqlite3.Connection, progress=print) -> dict[str, tuple]:
    """Coordinates for every gazetteer place: from the CSV, else the place_geo
    cache, else Nominatim (one request per second, then cached)."""
    ensure(conn)
    cached = {n: (la, lo) for n, la, lo in conn.execute("SELECT name, lat, lon FROM place_geo")}
    online = bool(cfg("places", "geocode", True))
    out: dict[str, tuple] = {}
    for place in gazetteer():
        if place.lat is not None and place.lon is not None:
            out[place.name] = (place.lat, place.lon)
            continue
        if place.name in cached:
            if cached[place.name][0] is not None:
                out[place.name] = cached[place.name]
            continue
        if not online:
            continue
        url = NOMINATIM + "?format=json&limit=1&q=" + urllib.parse.quote(place.query)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.loads(r.read())
        except OSError as exc:
            progress(f"{place.name}: {exc}")
            continue
        la, lo = (float(d[0]["lat"]), float(d[0]["lon"])) if d else (None, None)
        conn.execute("INSERT OR REPLACE INTO place_geo (name, lat, lon, osm) VALUES (?,?,?,?)",
                     (place.name, la, lo, d[0].get("display_name") if d else None))
        conn.commit()
        if la is not None:
            out[place.name] = (la, lo)
        progress(f"{place.name}: {la}, {lo} — {d[0].get('display_name') if d else 'not found'}")
        time.sleep(1.1)
    return out
