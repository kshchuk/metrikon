"""The plots as places for Gramps Web: ``gramps-land.json``.

The file says what the tree should hold; ``deploy/gramps-web/add_land.py``
writes it there. Fields (areas) and plots become places, each with a note a
relative can read, and ``links`` says which documents belong to which plot, so
that their events can be shown on the map.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from .dates import HistoricDate
from .drawing import Drawing
from .export import Exporter, WarpedMap
from .model import Area, Land, Plot, Step
from .units import UnitSystem, format_area


def source_titles(conn: sqlite3.Connection | None) -> dict[str, str]:
    """{document id: title of its source in the tree}, as gedcom.py writes TITL."""
    if conn is None:
        return {}
    return {doc: " ".join(name.split())
            for doc, name in conn.execute("SELECT id, filename FROM document")}


class PlotNote:
    """The story of a plot as plain text."""

    def __init__(self, labels: Mapping, units: UnitSystem, titles: Mapping[str, str]):
        self._labels, self._units, self._titles = labels, units, titles

    def text(self, land: Land, plot: Plot, placed: bool) -> str:
        t = self._labels
        facts, area = t["facts"], land.area(plot.area)
        lines = [f"{label}: {value}" for label, value in (
            (facts["parcels"], ", ".join(plot.parcels)),
            (facts["register"], ", ".join(plot.register)),
            (facts["community"], plot.community or (area.community if area else "")),
            (facts["area"], area.name if area else ""),
            (facts["size"], self._size(plot.size)),
            (t["page"]["where"], plot.where),
            (t["page"]["people"], ", ".join(plot.people)),
        ) if value]
        lines.append(self._certainty(plot, area, placed))
        if plot.note:
            lines.append(plot.note)
        if plot.steps:
            lines += ["", f"{t['page']['steps']}:"]
            for number, step in enumerate(plot.steps, 1):
                lines += self._step(number, step)
        return "\n".join(lines)

    def _certainty(self, plot: Plot, area: Area | None, placed: bool) -> str:
        """How sure we are, and why there is no point when there is none."""
        words = self._labels["place"]
        if plot.certainty == "unknown":
            return words["unknown"]
        if plot.certainty == "field":
            if not area:
                return words["field_unnamed"]
            return f"{words['field'].format(area=area.name)} {words['field_drawn']}"
        return words[plot.certainty] + ("" if placed else f" {words['not_drawn']}")

    def _step(self, number: int, step: Step) -> list[str]:
        t = self._labels
        facts = t["facts"]
        head = ", ".join(x for x in (self._date(step.date), t["kinds"][step.kind]) if x)
        people = " → ".join(x for x in (", ".join(step.giver), ", ".join(step.receiver)) if x)
        documents = ", ".join(self._titles.get(d, d).removesuffix(".pdf") for d in step.documents)
        details = [f"{label}: {value}" for label, value in (
            (facts["what"], step.what),
            (facts["size"], self._size(step.size)),
            (facts["price"], step.price),
            (facts["neighbours"], ", ".join(step.neighbours)),
            (facts["documents"], documents),
        ) if value]
        if step.note:
            details.append(step.note)
        if not step.checked:
            details.append(t["page"]["not_compared"])
        title = f"{number}. {head}" + (f": {people}" if people else "")
        return [title] + ["   " + x for x in details]

    def _date(self, text: str) -> str:
        try:
            return HistoricDate.parse(text).human(self._labels)
        except ValueError:
            return text

    def _size(self, text: str) -> str:
        """The metric size beside the old measure; the old words alone if not understood."""
        metric = format_area(self._units.parse(text), self._labels["decimal"] == ",")
        if not metric:
            return text
        number, unit = metric.rsplit(" ", 1)
        return f"{number} {self._labels['area_units'][unit]} ({text})"


class GrampsExporter(Exporter):
    def __init__(self, labels: Mapping, units: UnitSystem, titles: Mapping[str, str], tag: str):
        self._labels, self._titles, self._tag = labels, titles, tag
        self._note = PlotNote(labels, units, titles)

    def export(self, land: Land, maps: list[WarpedMap], out: Path) -> Path:
        file = out / "gramps-land.json"
        file.write_text(json.dumps(self.payload(land), ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return file

    def payload(self, land: Land) -> dict:
        links = [{"place": f"plot:{plot.id}", "document": d, "title": self._titles.get(d)}
                 for plot in land.plots for d in _documents(plot)]
        # Areas first: a plot's parent has to exist before the plot.
        return {"tag": self._tag,
                "places": [self._area(a) for a in land.areas]
                + [self._plot(land, p) for p in land.plots],
                "links": links}

    def _area(self, area: Area) -> dict:
        note = "\n".join(x for x in (area.note, self._labels["page"]["area_text"]) if x)
        return _place(f"area:{area.id}", area.name, "Field",
                      {"name": area.community} if area.community else None, area.at, note, [])

    def _plot(self, land: Land, plot: Plot) -> dict:
        area = land.area(plot.area)
        parent = f"area:{area.id}" if area else (
            {"name": plot.community} if plot.community else None)
        drawing = Drawing.of(plot)
        at = drawing.point if drawing else None
        number = ", ".join(plot.parcels) or plot.id
        name = plot.title or f"{self._labels['columns']['title']} {number}"
        return _place(f"plot:{plot.id}", name, "Parcel", parent, at,
                      self._note.text(land, plot, at is not None), _documents(plot))


def _place(key: str, name: str, kind: str, parent, at, note: str, documents: list[str]) -> dict:
    lat, lon = (f"{v:.6f}" for v in at) if at else (None, None)
    return {"key": key, "name": name, "type": kind, "parent": parent, "lat": lat, "lon": lon,
            "note": note, "documents": documents}


def _documents(plot: Plot) -> list[str]:
    return list(dict.fromkeys(d for step in plot.steps for d in step.documents))
