"""The land page for the family, and the same data as a table and as GeoJSON.

``index.html`` is opened from disk by people who are not technical, so it is
one file with everything inside: the stories, the map library (Leaflet, see
``vendor/``) and the styles. Only the pictures of the old maps lie next to it.

The page must never make a guess look like knowledge. What may be drawn for a
plot is decided once, in ``Drawing.of``; the page and the GeoJSON get no other
coordinates of a plot.

Names and notes come from files and are not trusted: the data goes into the
page as JSON without a single ``<``, and the page turns it into text nodes,
never into markup.
"""
from __future__ import annotations

import csv
import html
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from .dates import HistoricDate
from .drawing import Drawing
from .export import Exporter, WarpedMap
from .model import Area, Land, LandError, Plot, Step
from .units import UnitSystem, format_area

_HERE = Path(__file__).resolve().parent


# ------------------------------------------------------------ small helpers

def _date(text: str, labels: Mapping) -> str:
    try:
        return HistoricDate.parse(text).human(labels)
    except ValueError:                  # `metrikon land check` reports it; show what was typed
        return text


def _year(text: str) -> int | None:
    try:
        return HistoricDate.parse(text).sort_key[0]
    except ValueError:
        return None


def _number(text: str, labels: Mapping) -> str:
    return text.replace(".", labels["decimal"])


# ------------------------------------------------------------ the page

@dataclass(frozen=True)
class TileLayer:
    """A background map from the internet."""
    title: str
    url: str
    attribution: str                    # HTML: Leaflet shows it as it is
    max_zoom: int

    @staticmethod
    def topographic(title: str) -> TileLayer:
        # The standard OpenStreetMap tiles are not offered: their server wants to know the site
        # that asks, and a page opened from disk has none. It gets "access blocked" pictures.
        return TileLayer(
            title, "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
            '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>, SRTM,'
            ' © <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)', 17)

    @staticmethod
    def from_config(d: Mapping) -> TileLayer:
        if not d.get("title") or not d.get("url"):
            raise LandError(f"[land] tiles: each map needs a title and a url, got {dict(d)!r}")
        # Map providers offer a snippet of HTML to copy; only its words are kept.
        words = html.unescape(re.sub(r"<[^>]*>", "", str(d.get("attribution", ""))))
        return TileLayer(str(d["title"]), str(d["url"]), html.escape(words),
                         int(d.get("max_zoom", 18)))


class Presenter:
    """Tells the land file in the words the page shows."""

    def __init__(self, labels: Mapping, units: UnitSystem):
        self.labels = labels
        self.units = units

    def plot(self, plot: Plot, area: Area | None) -> dict:
        drawing = Drawing.of(plot)
        facts = [("parcels", ", ".join(plot.parcels)), ("register", ", ".join(plot.register)),
                 ("community", plot.community), ("area", area.name if area else ""),
                 ("size", self._size(plot.size))]
        years = sorted(y for y in (_year(s.date) for s in plot.steps) if y)
        return {
            "id": plot.id, "title": plot.title or plot.id, "area": area.id if area else "",
            "parcels": ", ".join(plot.parcels), "size": self._hectares(plot.size),
            "years": "–".join(str(y) for y in dict.fromkeys(years[:1] + years[-1:])),
            "certainty": plot.certainty, "drawing": asdict(drawing) if drawing else None,
            # Without a drawing the map may still show the name of the field, if the papers give it.
            "named": bool(area and not drawing and plot.certainty != "unknown"),
            "where": [" ".join(self._place(plot, area, drawing)), plot.where],
            "facts": self._rows(facts), "steps": [self._step(s) for s in plot.steps],
            "people": plot.people, "note": plot.note,
        }

    def sheet(self, m: WarpedMap) -> dict:
        south, west, north, east = m.bounds
        fit = (self.labels["map_off"].format(m=max(1, round(m.residual_m))) if m.residual_m
               else self.labels["map_unmeasured"])
        return {"id": m.id, "title": f"{m.title}, {m.year}" if m.year else m.title,
                "file": m.file, "bounds": [[south, west], [north, east]],
                "attribution": html.escape(m.source), "notes": [m.source, m.note, fit]}

    def _place(self, plot: Plot, area: Area | None, drawing: Drawing | None) -> list[str]:
        """How well the place is known, and why the map shows it so, or why it does not."""
        say = self.labels["place"]
        if plot.certainty == "unknown":
            return [say["unknown"]]
        if plot.certainty == "field":
            return ([say["field"].format(area=area.name), say["field_drawn"]] if area
                    else [say["field_unnamed"]])
        if not drawing:
            return [say[plot.certainty], say["not_drawn"]]
        inside = [say["likely_radius"].format(m=round(drawing.radius))] if drawing.radius else []
        return [say[plot.certainty], say[f"{plot.certainty}_drawn"], *inside]

    def _step(self, step: Step) -> dict:
        rows = [("what", step.what), ("size", self._size(step.size)), ("price", step.price),
                ("neighbours", "; ".join(step.neighbours)),
                ("documents", ", ".join(step.documents))]
        return {"date": _date(step.date, self.labels) or self.labels["no_date"],
                "kind": self.labels["kinds"].get(step.kind, step.kind),
                "from": "; ".join(step.giver), "to": "; ".join(step.receiver),
                "rows": self._rows(rows), "checked": step.checked, "doubts": step.check,
                "note": step.note}

    def _rows(self, rows: list[tuple[str, str]]) -> list[list[str]]:
        return [[self.labels["facts"][k], v] for k, v in rows if v]

    def _size(self, text: str) -> str:
        """As the paper writes it, and today's measure after it unless that says the same."""
        today = self._hectares(text)
        return f"{text} = {today}" if today and today.split()[0] not in text else text

    def _hectares(self, text: str) -> str:
        m2 = self.units.parse(text)
        if m2 is None:
            return ""
        number, unit = format_area(m2).split(" ")
        return f"{_number(number, self.labels)} {self.labels['area_units'][unit]}"


class PageExporter(Exporter):
    """index.html: the map and the stories in one file."""

    def __init__(self, labels: Mapping, units: UnitSystem, tiles: list[Mapping]):
        self.labels = labels
        self.presenter = Presenter(labels, units)
        self.tiles = ([TileLayer.from_config(t) for t in tiles]
                      or [TileLayer.topographic(labels["topo_map"])])

    def export(self, land: Land, maps: list[WarpedMap], out: Path) -> Path:
        file = out / "index.html"
        file.write_text(self._fill(self._data(land, maps)), encoding="utf-8")
        return file

    def _data(self, land: Land, maps: list[WarpedMap]) -> dict:
        today = f"{date.today():%d.%m.%Y}"
        return {
            "title": land.title or self.labels["land_title"], "about": land.about,
            "words": self.labels["page"], "certainty": self.labels["certainty"],
            "footer": [self.labels["land_private_notice"], self.labels["made"].format(date=today)],
            "tiles": [asdict(t) for t in self.tiles],
            "sheets": [self.presenter.sheet(m) for m in maps],
            "areas": [asdict(a) for a in land.areas],
            "plots": [self.presenter.plot(p, land.area(p.area)) for p in land.plots],
        }

    def _fill(self, data: dict) -> str:
        def vendor(name: str) -> str:
            return (_HERE / "vendor" / name).read_text(encoding="utf-8")
        parts = {
            "lang": self.labels["lang"], "title": html.escape(data["title"]),
            "noscript": html.escape(self.labels["noscript"]),
            "leaflet_licence": vendor("leaflet-LICENSE.txt"), "leaflet_css": vendor("leaflet.css"),
            # The source map is not there, and a browser would look for it next to the page.
            "leaflet_js": re.sub(r"//# sourceMappingURL=.*", "", vendor("leaflet.js")),
            # Without "<" nothing in the data can end the script element it stands in.
            "data": json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"),
        }
        template = (_HERE / "page.html").read_text(encoding="utf-8")
        # One pass: a title that looks like a placeholder stays a title.
        return re.sub(r"@@(\w+)@@", lambda m: parts[m.group(1)], template)


# ------------------------------------------------------------ the same data for other programs

class CsvExporter(Exporter):
    """plots.csv: one row per step, for a spreadsheet."""

    def __init__(self, labels: Mapping, units: UnitSystem):
        self.labels = labels
        self.units = units

    def export(self, land: Land, maps: list[WarpedMap], out: Path) -> Path:
        # A plot nobody has a document for still gets its row.
        rows = [self._row(p, land.area(p.area), s) for p in land.plots for s in p.steps or [Step()]]
        file = out / "plots.csv"
        # Where decimals have a comma, spreadsheets expect semicolons between the columns. The
        # byte order mark tells them that the file is UTF-8.
        with file.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";" if self.labels["decimal"] == "," else ",")
            w.writerow(self.labels["columns"].values())
            w.writerows([self._cell(row[k]) for k in self.labels["columns"]] for row in rows)
        return file

    def _row(self, plot: Plot, area: Area | None, step: Step) -> dict[str, str]:
        known = step != Step()
        return {
            "id": plot.id, "title": plot.title, "area": area.name if area else "",
            "parcels": ", ".join(plot.parcels), "register": ", ".join(plot.register),
            "community": plot.community, "certainty": self.labels["certainty"][plot.certainty],
            "size": plot.size, "size_ha": self._hectares(plot.size),
            "date": _date(step.date, self.labels), "year": str(_year(step.date) or ""),
            "kind": self.labels["kinds"].get(step.kind, step.kind) if known else "",
            "from": "; ".join(step.giver), "to": "; ".join(step.receiver), "what": step.what,
            "step_size": step.size, "step_size_ha": self._hectares(step.size),
            "price": step.price, "neighbours": "; ".join(step.neighbours),
            "documents": ", ".join(step.documents),
            "checked": self.labels["yes" if step.checked else "no"] if known else "",
            "doubts": "; ".join(step.check), "note": step.note,
            "plot_note": plot.note,
        }

    def _hectares(self, text: str) -> str:
        m2 = self.units.parse(text)
        return "" if m2 is None else _number(f"{m2 / 10_000:.4f}", self.labels)

    @staticmethod
    def _cell(text: str) -> str:
        """A spreadsheet runs a cell that begins like a formula; an apostrophe keeps it text."""
        return f"'{text}" if text[:1] in ("=", "+", "-", "@") else text


class GeoJsonExporter(Exporter):
    """plots.geojson: the plots with a known place, for a map program."""

    def __init__(self, units: UnitSystem):
        self.units = units

    def export(self, land: Land, maps: list[WarpedMap], out: Path) -> Path:
        features = [self._feature(p, land.area(p.area), d)
                    for p in land.plots if (d := Drawing.of(p))]
        file = out / "plots.geojson"
        file.write_text(json.dumps({"type": "FeatureCollection", "features": features},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
        return file

    def _feature(self, plot: Plot, area: Area | None, drawing: Drawing) -> dict:
        return {
            "type": "Feature", "id": plot.id, "geometry": self._geometry(drawing),
            "properties": {
                "title": plot.title, "certainty": plot.certainty, "radius_m": drawing.radius,
                "parcels": plot.parcels, "register": plot.register, "community": plot.community,
                "area": area.name if area else "", "size": plot.size,
                "size_m2": self.units.parse(plot.size), "where": plot.where,
            }}

    @staticmethod
    def _geometry(drawing: Drawing) -> dict:
        """GeoJSON wants [lon, lat], and the ring closed and counterclockwise."""
        if not drawing.outline:
            return {"type": "Point", "coordinates": [drawing.at[1], drawing.at[0]]}
        ring = [[lon, lat] for lat, lon in drawing.outline]
        turn = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
        ring = ring if turn > 0 else ring[::-1]
        return {"type": "Polygon", "coordinates": [ring + ring[:1]]}
