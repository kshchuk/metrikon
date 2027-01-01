"""What may be drawn of a plot: the one place that decides it.

A marker on a map looks like knowledge. Every output (page, GeoJSON, places for
Gramps) takes the coordinates of a plot from here and from nowhere else.
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import Plot

LatLon = tuple[float, float]


@dataclass(frozen=True)
class Drawing:
    """A plot on the map: an outline, or a point with the distance it may be off by."""
    at: LatLon | None
    radius: float | None
    outline: list[LatLon]

    @staticmethod
    def of(plot: Plot) -> Drawing | None:
        """Only an exact or a likely place may be drawn, even if the file has coordinates."""
        if plot.certainty not in ("exact", "likely"):
            return None
        ring = plot.outline[:-1] if plot.outline[:1] == plot.outline[-1:] else plot.outline
        ring = ring if len(ring) >= 3 else []
        if not ring and plot.at is None:
            return None
        doubt = plot.radius if plot.certainty == "likely" and plot.at else None
        return Drawing(plot.at, doubt, ring)

    @property
    def point(self) -> LatLon:
        """One point for programs that know no outlines: the middle of it if need be."""
        return self.at or tuple(sum(v) / len(self.outline) for v in zip(*self.outline))
