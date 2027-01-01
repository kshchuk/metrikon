"""The land file: what people know about the plots, in one TOML file.

``metrikon land draft`` proposes plots from the facts of the archive, a person
corrects them and keeps them in ``[paths] land`` (default
``config/land.toml``). That file is the human layer: no command ever rewrites
it, and everything else (map page, tables, places for Gramps) is rebuilt from
it. Coordinates are always ``[lat, lon]``, the order map sites show them in.

::

    title = "Land of the Nowak family"

    [[maps]]                      # an old map sheet laid over the modern map
    id = "survey1880"
    title = "Survey map 1:25 000"
    file = "maps/sheet.jpg"       # relative to this file
    points = [[120, 95, 49.5, 39.0], ...]   # pixel x, y -> lat, lon; 4 corners or more
    meridian = "ferro"            # what the longitudes on the sheet count from

    [[areas]]                     # a field or hamlet whose name the papers give
    id = "hillside"
    name = "Hillside"
    at = [49.45, 21.35]
    radius = 600                  # metres

    [[plots]]
    id = "p101"
    title = "The inherited meadow"
    parcels = ["101/1", "102"]
    area = "hillside"
    certainty = "field"           # exact | likely | field | unknown

    [[plots.steps]]               # what happened to it, one entry per document
    date = "1904-12-13"           # see land/dates.py
    kind = "sale"
    from = ["Jan Nowak"]
    to = ["Piotr Kowal"]
    documents = ["contracts/1904"]
    checked = true                # a person compared it with the scan

``certainty`` is the honest part. Most old contracts name a field and the
neighbours, never a point, and a marker on a map looks like knowledge. So a
plot is drawn as a point or an outline only when ``certainty`` is "exact" or
"likely"; with "field" the map shows the name of the field, with "unknown" it
shows nothing.
"""
from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from pathlib import Path

from .dates import HistoricDate

CERTAINTY = ("exact", "likely", "field", "unknown")
KINDS = ("sale", "gift", "inheritance", "dowry", "exchange", "lease", "division", "register",
         "court", "mortgage", "building", "demolition", "other")
MERIDIANS = {                      # degrees east of Greenwich
    "greenwich": 0.0,
    # Ferro as Austrian and German map sheets use it: 20° west of Paris, rounded.
    "ferro": -(17 + 40 / 60),
    "paris": 2 + 20 / 60 + 14.025 / 3600,
    "warsaw": 21 + 1 / 60 + 50.1 / 3600,          # Warsaw observatory
    "pulkovo": 30 + 19 / 60 + 38.55 / 3600,
}


class LandError(ValueError):
    """The land file cannot be used; the message says where and why."""


@dataclass
class Step:
    date: str = ""                                  # EDTF, see dates.py; "" = unknown
    kind: str = "other"                             # one of KINDS
    giver: list[str] = field(default_factory=list)  # `from` in the file
    receiver: list[str] = field(default_factory=list)   # `to` in the file
    what: str = ""                                  # "one third of the meadow"
    size: str = ""                                  # as the document writes it
    price: str = ""
    neighbours: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)  # document ids of the archive
    lines: list[str] = field(default_factory=list)      # line ids the facts came from
    checked: bool = False                           # compared with the scan by a person
    check: list[str] = field(default_factory=list)  # what is still doubtful (from the draft)
    note: str = ""


@dataclass
class Plot:
    id: str
    title: str = ""
    parcels: list[str] = field(default_factory=list)
    register: list[str] = field(default_factory=list)   # folio numbers of the land register
    community: str = ""                             # cadastral commune
    area: str = ""                                  # id of an Area
    size: str = ""
    certainty: str = "unknown"                      # one of CERTAINTY
    at: tuple[float, float] | None = None           # lat, lon
    radius: float | None = None                     # metres around `at` for "likely"
    outline: list[tuple[float, float]] = field(default_factory=list)   # lat, lon
    where: str = ""                                 # how the place is known, in words
    note: str = ""
    people: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)


@dataclass
class Area:
    id: str
    name: str
    at: tuple[float, float]
    radius: float | None = None
    community: str = ""
    note: str = ""


@dataclass
class MapSheet:
    id: str
    title: str
    file: Path                                      # absolute
    points: list[tuple[float, float, float, float]]     # x, y, lat, lon (degrees on `meridian`)
    meridian: float = 0.0                           # degrees east of Greenwich
    shift: tuple[float, float] = (0.0, 0.0)         # metres east, north, after georeferencing
    bounds: tuple[float, float, float, float] | None = None     # south, west, north, east
    resolution: float | None = None                 # metres per pixel of the result
    year: str = ""
    source: str = ""                                # who made and who published the map
    note: str = ""


@dataclass
class Land:
    title: str = ""
    about: str = ""
    maps: list[MapSheet] = field(default_factory=list)
    areas: list[Area] = field(default_factory=list)
    plots: list[Plot] = field(default_factory=list)

    def area(self, area_id: str) -> Area | None:
        return next((a for a in self.areas if a.id == area_id), None)

    def documents(self) -> set[str]:
        """Archive documents some step already refers to."""
        return {d for p in self.plots for s in p.steps for d in s.documents}


class LandFile:
    """The land file on disk: the only place that knows its keys and its mistakes."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> Land:
        """Read the file. LandError says what is wrong and where."""
        try:
            raw = tomllib.loads(self.path.read_text(encoding="utf-8-sig"))    # Notepad adds a BOM
        except FileNotFoundError:
            raise LandError(f"no land file {self.path}; start with `metrikon land draft`") from None
        except UnicodeDecodeError:
            raise LandError(f"{self.path}: save the file as UTF-8") from None
        except tomllib.TOMLDecodeError as exc:
            raise LandError(f"{self.path}: {exc}") from None
        return self._land(raw)

    def _land(self, raw: dict) -> Land:
        _known(raw, {"title", "about", "maps", "areas", "plots"}, str(self.path))
        return Land(title=str(raw.get("title", "")), about=str(raw.get("about", "")),
                    maps=self._all(raw, "maps", self._map),
                    areas=self._all(raw, "areas", self._area),
                    plots=self._all(raw, "plots", self._plot))

    @staticmethod
    def _all(raw: dict, key: str, read: Callable) -> list:
        """Every entry of a table, each with its own valid id."""
        out: dict[str, object] = {}
        for i, d in enumerate(_tables(raw, key, "land file"), 1):
            ident = str(d.get("id", ""))
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", ident):
                raise LandError(f"{key} no. {i}: id {ident!r} must be lower-case letters,"
                                " digits, - or _")
            if ident in out:
                raise LandError(f"{key}: {ident} is there twice")
            out[ident] = read(d, f"{key} {ident}")
        return list(out.values())

    @staticmethod
    def _area(d: dict, where: str) -> Area:
        return _make(Area, {"name": d["id"], **d, "at": _pair(d.get("at"), where)}, where)

    @staticmethod
    def _plot(d: dict, where: str) -> Plot:
        return _make(Plot, {
            "title": d["id"], **d,
            "parcels": _list(d.get("parcels")), "register": _list(d.get("register")),
            "people": _names(d.get("people")),
            "at": _pair(d["at"], where) if d.get("at") is not None else None,
            "outline": [_pair(p, where) for p in d.get("outline") or []],
            "steps": sorted((_step(s, f"{where}, step {i}")
                             for i, s in enumerate(_tables(d, "steps", where), 1)), key=_when),
        }, where)

    def _map(self, d: dict, where: str) -> MapSheet:
        if not d.get("file"):
            raise LandError(f"{where}: no file")
        points = [_numbers(p, 4, f"{where}, points [x, y, lat, lon]") for p in d.get("points") or []]
        if len(points) < 4:
            raise LandError(f"{where}: needs at least 4 points [x, y, lat, lon]")
        bounds = d.get("bounds")
        return _make(MapSheet, {
            "title": d["id"], **d, "file": (self.path.parent / str(d["file"])).resolve(), "points": points,
            "meridian": _meridian(d.get("meridian", "greenwich"), where),
            "shift": _numbers(d.get("shift", (0, 0)), 2, f"{where}, shift"),
            "bounds": _numbers(bounds, 4, f"{where}, bounds") if bounds is not None else None,
            "year": str(d.get("year") or ""),
        }, where)


# ------------------------------------------------------------ values of the file

def _make(kind: type, d: dict, where: str):
    """A data class from a table. A misspelled key would be lost silently, so it is an error."""
    _known(d, set(kind.__dataclass_fields__), where)
    return kind(**{f.name: _typed(f.type, d[f.name], f"{where}, {f.name}")
                   for f in fields(kind) if f.name in d})


def _typed(kind: str, v, where: str):
    """``price = 200`` is natural to type; ``checked = "no"`` would count as checked."""
    if kind == "str" and isinstance(v, (int, float)):
        return str(v)
    wanted, name = {"str": (str, "text in quotes"), "bool": (bool, "true or false"),
                    "float | None": ((int, float), "a number")}.get(kind, (object, ""))
    if not isinstance(v, wanted):
        raise LandError(f"{where}: expected {name}, got {v!r}")
    return v


def _tables(d: dict, key: str, where: str) -> list[dict]:
    """``[[plots]]``; with single brackets TOML makes one table instead of a list."""
    v = d.get(key) or []
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise LandError(f"{where}: start every entry of {key} with double brackets, [[...{key}]]")
    return v


def _known(d: dict, allowed: set[str], where: str) -> None:
    extra = sorted(set(d) - allowed)
    if extra:
        raise LandError(f"{where}: unknown key {', '.join(extra)};"
                        f" known: {', '.join(sorted(allowed))}")


def _step(d: dict, where: str) -> Step:
    _known(d, set(Step.__dataclass_fields__) - {"giver", "receiver"} | {"from", "to"}, where)
    rest = {k: v for k, v in d.items() if k not in ("from", "to")}
    return _make(Step, {
        **rest, "giver": _names(d.get("from")), "receiver": _names(d.get("to")),
        "neighbours": _names(d.get("neighbours")), "check": _names(d.get("check")),
        "documents": _list(d.get("documents")), "lines": _list(d.get("lines")),
        "date": str(d.get("date") or ""),       # an unquoted TOML date works too
    }, where)


def _when(step: Step) -> tuple:
    """Undated steps go last; a wrong date is reported by `metrikon land check`, not here."""
    try:
        return HistoricDate.parse(step.date).sort_key
    except ValueError:
        return (9999, 0, 0, 0)


def _list(v) -> list[str]:
    """A list, or one string with commas: both are natural to type."""
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    return _names(v)


def _names(v) -> list[str]:
    """Names are never split at commas ("Nowak, Jan")."""
    return [str(x) for x in (v if isinstance(v, list) else [v] if v else [])]


def _numbers(v, n: int, where: str) -> tuple[float, ...]:
    try:
        out = tuple(float(x) for x in v)
    except (TypeError, ValueError):
        out = ()
    if len(out) != n:
        raise LandError(f"{where}: expected {n} numbers, got {v!r}")
    return out


def _pair(v, where: str) -> tuple[float, float]:
    lat, lon = _numbers(v, 2, f"{where}, [lat, lon]")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise LandError(f"{where}: {v!r} is not [lat, lon]")
    return lat, lon


def _meridian(v, where: str) -> float:
    if not isinstance(v, str):
        return float(v)
    if v.lower() not in MERIDIANS:
        raise LandError(f"{where}: meridian {v!r}; known: {', '.join(MERIDIANS)},"
                        " or degrees east of Greenwich")
    return MERIDIANS[v.lower()]
