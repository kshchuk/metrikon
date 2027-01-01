"""Compare points found by any method with points marked by hand.

    python score.py found.csv marks.csv --reach 8 --box 400,300,1600,1200

Both files have at least the columns x,y. A column ``kind`` in the marks is optional; rows that say
anything but "house" are not houses. Inside the box every house must be marked: an unmarked house
would be counted as a false find.
"""
from __future__ import annotations

import argparse
import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    kind: str = "house"

    def distance(self, other: Point) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


@dataclass(frozen=True)
class Box:
    """The part of the sheet in which every house is marked."""
    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def parse(cls, text: str) -> Box:
        return cls(*(float(v) for v in text.split(",")))

    def __contains__(self, p: Point) -> bool:
        return self.x0 <= p.x <= self.x1 and self.y0 <= p.y <= self.y1


def read_points(file: str) -> list[Point]:
    with open(file, newline="", encoding="utf-8") as f:
        return [Point(float(r["x"]), float(r["y"]), r.get("kind") or "house")
                for r in csv.DictReader(f)]


class Comparison:
    """Which finds are houses; each point is used once, the closest pairs first."""

    def __init__(self, found: Sequence[Point], houses: Sequence[Point], reach: float,
                 box: Box | None = None):
        if box:
            found = [p for p in found if p in box]
            houses = [p for p in houses if p in box]
        near = sorted((p.distance(h), i, j) for i, p in enumerate(found)
                      for j, h in enumerate(houses))
        used_i: set[int] = set()
        used_j: set[int] = set()
        for d, i, j in near:
            if d <= reach and i not in used_i and j not in used_j:
                used_i.add(i)
                used_j.add(j)
        self.hits = len(used_i)
        self.missed = [h for j, h in enumerate(houses) if j not in used_j]
        self.false = [p for i, p in enumerate(found) if i not in used_i]

    @property
    def precision(self) -> float:
        return self.hits / max(self.hits + len(self.false), 1)

    @property
    def recall(self) -> float:
        return self.hits / max(self.hits + len(self.missed), 1)

    def report(self) -> None:
        print(f"precision {self.precision:.2f} ({self.hits} of {self.hits + len(self.false)} finds"
              f" are houses), recall {self.recall:.2f} ({self.hits} of"
              f" {self.hits + len(self.missed)} houses found)")
        for p in self.false:
            print(f"  false {p.x:.0f},{p.y:.0f}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("found")
    p.add_argument("marks")
    p.add_argument("--reach", type=float, default=8)
    p.add_argument("--box", type=Box.parse)
    a = p.parse_args(argv)
    houses = [m for m in read_points(a.marks) if m.kind == "house"]
    result = Comparison(read_points(a.found), houses, a.reach, a.box)
    result.report()
    for m in result.missed:
        print(f"  missed {m.x:.0f},{m.y:.0f}")


if __name__ == "__main__":
    main()
