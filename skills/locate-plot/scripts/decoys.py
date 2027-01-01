"""Does an old outline really fit a modern parcel, or would any outline of that kind fit as well?

    python decoys.py outline.csv parcels.geojson --north known --decoys 99

outline.csv: corners in metres east and north, header ``x,y``, in order along the border.
parcels.geojson: polygons to compare with (longitude, latitude), every parcel of the search area.
The outline is laid over each parcel of a similar size in the best position (share of common area,
IoU). Then deliberately wrong outlines of the same size and style get exactly the same search; where
north is known, every third of them is the real outline turned the wrong way or mirrored.
Only the last lines count: how many of the wrong ones fit at least as well as the real one, and
what weight this leaves to the finding.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from dataclasses import dataclass
from functools import cached_property

import cv2
import numpy as np

CELLS = 28              # the side of a square as large as the outline, in raster cells
NOTHING, NAMEABLE = 3, 20   # weights, by convention: up to 3 says nothing, from 20 worth naming


@dataclass(frozen=True, eq=False)
class Outline:
    points: np.ndarray              # (n, 2) metres, in order along the border

    @cached_property
    def area(self) -> float:
        x, y = self.points.T
        return abs(float(np.sum(x * np.roll(y, -1) - y * np.roll(x, -1)))) / 2

    @cached_property
    def style(self) -> tuple[float, float]:
        """(length to width, share of the convex hull): what makes an outline look similar."""
        q = self.points.astype(np.float32)
        (_, (w, h), _) = cv2.minAreaRect(q)
        hull = cv2.contourArea(cv2.convexHull(q))
        return max(w, h) / max(min(w, h), 1e-6), self.area / max(hull, 1e-6)

    @property
    def crosses_itself(self) -> bool:
        def side(a, b, c):
            return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        p, n = self.points, len(self.points)
        for i in range(n):
            for j in range(i + 2, n - (i == 0)):
                a, b, c, d = p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]
                if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
                    return True
        return False

    def turned(self, degrees: float, mirror: bool = False) -> Outline:
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        return Outline((self.points * [-1, 1] if mirror else self.points) @ [[c, s], [-s, c]])

    def raster(self, cell: float) -> np.ndarray:
        q = (self.points - self.points.min(axis=0)) / cell
        w, h = np.ceil(q.max(axis=0)).astype(int) + 1
        image = np.zeros((h, w), np.uint8)
        cv2.fillPoly(image, [np.round(q * 16).astype(np.int32)], 1, shift=4)
        return image.astype(np.float32)


class Search:
    """Lays an outline over every parcel, in all allowed turns and small shifts."""

    def __init__(self, parcels: list[Outline], angles: list[float], mirrors: tuple[bool, ...],
                 cell: float):
        self._angles, self._mirrors, self._cell = angles, mirrors, cell
        self._parcels = [p.raster(cell) for p in parcels]

    def fits(self, outline: Outline) -> np.ndarray:
        """The best IoU for each parcel."""
        shapes = [outline.turned(a, m).raster(self._cell)
                  for a in self._angles for m in self._mirrors]
        return np.array([max(self._iou(p, s) for s in shapes) for p in self._parcels])

    @staticmethod
    def _iou(parcel: np.ndarray, shape: np.ndarray) -> float:
        h, w = (max(a, b) + 8 for a, b in zip(parcel.shape, shape.shape))
        big = np.zeros((h, w), np.float32)
        y, x = (h - parcel.shape[0]) // 2, (w - parcel.shape[1]) // 2
        big[y:y + parcel.shape[0], x:x + parcel.shape[1]] = parcel
        common = float(cv2.matchTemplate(big, shape, cv2.TM_CCORR).max())
        return common / (parcel.sum() + shape.sum() - common)


class DecoyMaker:
    """Outlines that are wrong on purpose."""

    def __init__(self, real: Outline, north_known: bool):
        self._real, self._north_known = real, north_known
        self._rng = np.random.default_rng(0)

    def make(self, n: int) -> Outline:
        if self._north_known and n % 3 == 0:
            return self._real.turned(self._rng.uniform(40, 320), self._rng.random() < 0.5)
        return self._other_outline()

    def _other_outline(self) -> Outline:
        """Same number of corners and size, similar length and bulk, other sides and angles."""
        size, (long0, full0) = math.sqrt(self._real.area), self._real.style
        for _ in range(20_000):
            q = Outline(self._real.points + self._rng.normal(0, 0.22 * size, self._real.points.shape))
            if q.crosses_itself or q.area < 0.1 * size ** 2:
                continue
            q = Outline((q.points - q.points.mean(axis=0)) * size / math.sqrt(q.area))
            long, full = q.style
            if abs(math.log(long / long0)) < 0.25 and abs(full - full0) < 0.12:
                return q.turned(self._rng.uniform(0, 360))
        raise SystemExit("no wrong outline of this style found; simplify the outline (fewer corners)")


@dataclass(frozen=True)
class Verdict:
    """What a fit is worth, given how the wrong outlines did in the same search."""
    decoys: int
    as_good: int                    # wrong outlines whose best fit reaches the real one
    parcels_as_good: int            # parcels they fitted that well, all wrong outlines together

    @property
    def share(self) -> float:
        # Counting the real one too: no wrong outline among 99 does not mean never.
        return (1 + self.as_good) / (1 + self.decoys)

    @property
    def weight(self) -> float:
        """Likelihood ratio, at most: as if the right place always fitted this well."""
        return 1 / self.share

    @property
    def probability(self) -> float:
        """That the best parcel is the right one, at most.

        It starts from an even chance that the plot still exists as one of the parcels. Against
        it stand the wrong parcels that one outline fits as well by chance, in the whole search.
        """
        wrong = (1 + self.parcels_as_good) / (1 + self.decoys)
        return 1 / (1 + 2 * wrong)

    def __str__(self) -> str:
        if self.weight <= NOTHING:
            text = "the shape says nothing here"
        elif self.weight < NAMEABLE:
            text = "a hint at most; do not name a place"
        else:
            text = "worth naming together with a second, independent clue"
        return (f"share of wrong outlines that fit at least as well: {self.share:.2f}\n"
                f"weight of the fit: at most {self.weight:.0f} -> {text}\n"
                f"chance that the best parcel is the right one: at most {self.probability:.0%}"
                " (if the plot is as likely as not still one of them)")


def read_parcels(file: str) -> tuple[list[str], list[Outline]]:
    with open(file, encoding="utf-8") as f:
        features = json.load(f)["features"]
    names, rings = [], []
    for i, ft in enumerate(features):
        g, prop = ft["geometry"], ft.get("properties") or {}
        polygons = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        rings.append(max((np.array(x[0], float)[:-1, :2] for x in polygons),
                         key=lambda r: Outline(r).area))
        names.append(str(prop.get("id") or prop.get("title") or ft.get("id") or i))
    lon, lat = np.mean([r.mean(axis=0) for r in rings], axis=0)
    k = np.array([111_320 * math.cos(math.radians(lat)), 111_200])
    return names, [Outline((r - [lon, lat]) * k) for r in rings]


def try_decoys(search: Search, maker: DecoyMaker, count: int) -> list[np.ndarray]:
    out, start, told = [], time.time(), time.time()
    for n in range(1, count + 1):
        out.append(search.fits(maker.make(n)))
        if time.time() - told > 8:
            told = time.time()
            left = (told - start) / n * (count - n)
            print(f"  wrong outlines {n}/{count}, about {left:.0f} s left", flush=True)
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("outline")
    p.add_argument("parcels")
    p.add_argument("--north", choices=("known", "unknown"), required=True,
                   help="known: turned by 10 degrees at most; unknown: any turn")
    p.add_argument("--mirror", action="store_true",
                   help="the drawing may be a mirror image (traced from the back)")
    p.add_argument("--size", type=float, default=0.3, help="parcels within this share of the area")
    p.add_argument("--decoys", type=int, default=99)
    a = p.parse_args(argv)
    with open(a.outline, newline="", encoding="utf-8") as f:
        real = Outline(np.array([[float(r["x"]), float(r["y"])] for r in csv.DictReader(f)]))
    names, parcels = read_parcels(a.parcels)
    keep = [i for i, q in enumerate(parcels) if abs(q.area / real.area - 1) <= a.size]
    if not keep:
        raise SystemExit(f"no parcel within {a.size:.0%} of {real.area:.0f} m2")
    known = a.north == "known"
    search = Search([parcels[i] for i in keep],
                    [-10, -5, 0, 5, 10] if known else list(range(0, 360, 10)),
                    (False, True) if a.mirror else (False,), math.sqrt(real.area) / CELLS)
    print(f"{len(keep)} of {len(parcels)} parcels have a similar size;"
          f" {a.decoys} wrong outlines follow", flush=True)
    fits = search.fits(real)
    for i in np.argsort(-fits)[:5]:
        print(f"  {fits[i]:.3f}  {names[keep[i]]}")
    wrong = np.array(try_decoys(search, DecoyMaker(real, known), a.decoys))
    best, top = wrong.max(axis=1), fits.max()
    print(f"best fit {top:.3f}; wrong outlines reach {np.median(best):.3f} (median),"
          f" {best.max():.3f} (best)")
    print(Verdict(a.decoys, int((best >= top).sum()), int((wrong >= top).sum())))


if __name__ == "__main__":
    main()
