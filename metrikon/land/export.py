"""What `metrikon land build` can produce: one class per result.

A new result (another file format, another site) is a new Exporter in the list
of ``cli.exporters``; nothing that exists has to change for it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from .model import Land


@dataclass(frozen=True)
class WarpedMap:
    """An old map sheet laid straight, ready to put over a web map."""
    id: str
    title: str
    year: str
    source: str
    note: str
    file: str                       # relative to the output folder: "maps/<id>.jpg"
    bounds: tuple[float, float, float, float]   # south, west, north, east
    width: int
    height: int
    residual_m: float               # worst control point, metres; 0 with exactly 4 points
    cached: bool = False            # nothing had changed, the earlier result was kept


class Exporter(ABC):
    @abstractmethod
    def export(self, land: Land, maps: list[WarpedMap], out: Path) -> Path:
        """Write the result into the folder ``out`` and return the file."""
