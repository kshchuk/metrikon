"""Do neighbouring numbers lie next to each other here, and how close does that bring us?

    python numbering.py known.csv 131 164/2

known.csv: parcels (or houses) whose place is certain, header ``number,lat,lon``. One commune and
one numbering only; building parcels and land parcels are two separate series.
First the test: is the walk from number to number shorter than in a random order? Then each known
parcel is hidden and guessed from the numbers around it; the error of these guesses is the radius
to use. Last, the guess for the numbers asked; where the two known numbers around it lie far apart,
the radius grows to half their distance.
"""
from __future__ import annotations

import csv
import math
import re
import sys

import numpy as np


def value(number: str) -> float:
    """'164/2' -> 164.002: parts of a divided parcel stay with their parent."""
    m = re.match(r"\s*(\d+)(?:\s*/\s*(\d+))?", number)
    if not m:
        raise SystemExit(f"not a parcel number: {number!r}")
    return int(m.group(1)) + int(m.group(2) or 0) / 1000


def distance(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.hypot(*(a - b)))


class Walk:
    """Known places in the order of their numbers."""

    def __init__(self, numbers: np.ndarray, places: np.ndarray):
        order = np.argsort(numbers)
        self.numbers, self.places = numbers[order], places[order]       # places in metres

    def around(self, n: float) -> list[int]:
        """The next lower and the next higher known number (one of them at an end)."""
        i = int(np.searchsorted(self.numbers, n))
        return [j for j in (i - 1, i) if 0 <= j < len(self.numbers)]

    def guess(self, n: float) -> np.ndarray:
        """Between the two, as far along as the number is."""
        near = self.around(n)
        return np.array([np.interp(n, self.numbers[near], self.places[near, axis])
                         for axis in (0, 1)])

    def step(self) -> float:
        """Average way from one number to the next."""
        return float(np.hypot(*np.diff(self.places, axis=0).T).mean())

    def steps_by_chance(self, tries: int = 2000) -> np.ndarray:
        rng = np.random.default_rng(0)
        return np.array([Walk(self.numbers, rng.permutation(self.places)).step()
                         for _ in range(tries)])

    def errors(self) -> tuple[np.ndarray, np.ndarray]:
        """Each place hidden and guessed: (from its numbers, by taking the middle of all others)."""
        by_number, by_middle = [], []
        for i, place in enumerate(self.places):
            rest = Walk(np.delete(self.numbers, i), np.delete(self.places, i, axis=0))
            by_number.append(distance(rest.guess(self.numbers[i]), place))
            by_middle.append(distance(rest.places.mean(axis=0), place))
        return np.array(by_number), np.array(by_middle)


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        raise SystemExit(__doc__)
    with open(args[0], newline="", encoding="utf-8") as f:
        rows = sorted(csv.DictReader(f), key=lambda r: value(r["number"]))
    if len(rows) < 8:
        raise SystemExit(f"{len(rows)} known places are too few to test the order; 8 at least")
    degrees = np.array([[float(r["lat"]), float(r["lon"])] for r in rows])
    middle = degrees.mean(axis=0)
    metres = np.array([111_200, 111_320 * math.cos(math.radians(middle[0]))])
    walk = Walk(np.array([value(r["number"]) for r in rows]), (degrees - middle) * metres)

    chance = walk.steps_by_chance()
    p = (1 + (chance <= walk.step()).sum()) / (1 + len(chance))
    print(f"{len(rows)} known places; from number to number {walk.step():.0f} m on average, in"
          f" random order {chance.mean():.0f} m; chance {p:.3f}")
    errors, plain = walk.errors()
    radius, blind = np.percentile(errors, 80), np.percentile(plain, 80)
    print(f"hidden and guessed: half within {np.median(errors):.0f} m, four of five within"
          f" {radius:.0f} m (always guessing the middle: {blind:.0f} m)")
    if p > 0.05 or radius > 0.8 * blind:
        print("the numbers do not narrow the place down here; do not use them")
        return
    for text in args[1:]:
        near = walk.around(value(text))
        lat, lon = walk.guess(value(text)) / metres + middle
        gap = distance(walk.places[near[0]], walk.places[near[-1]])
        print(f"{text}: around {lat:.4f}, {lon:.4f}, radius {max(radius, gap / 2):.0f} m (next to"
              f" {' and '.join(rows[j]['number'] for j in near)}, {gap:.0f} m apart)")


if __name__ == "__main__":
    main()
