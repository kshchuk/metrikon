"""Small dark house marks on a scanned map, found by size and shape.

    python detect.py sheet.png --marks marks.csv --measure
    python detect.py sheet.png --marks marks.csv --box 400,300,1600,1200 --area 60,400 --out found
    python detect.py sheet.png --area 60,400 --aspect 2.2 --out found

The whole sheet is searched; --box is the part in which precision and recall are counted.
marks.csv has the header ``x,y,kind``, pixels marked by hand: "house" for every house inside the
box, "other" for things that only look like one. --measure prints what the marks measure and
proposes settings. Otherwise: precision, recall, and for every missed house the condition that
refused it. Writes <out>.csv and <out>-view.jpg.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass

import cv2
import numpy as np
from score import Box, Comparison, Point, read_points


@dataclass(frozen=True)
class Blob(Point):
    """A dark patch and its measurements."""
    area: int = 0
    solidity: float = 0             # share of its convex hull
    rect: float = 0                 # share of the smallest box around it
    aspect: float = 0               # length to width of that box
    level: float = 0                # darkness level at which it was seen
    frame: tuple[int, int, int, int] = (0, 0, 0, 0)

    @classmethod
    def of(cls, part: np.ndarray, x: int, y: int, level: float) -> Blob:
        points = cv2.findNonZero(part)
        # Corners of the pixels, not their centres: otherwise small marks measure too small.
        corners = np.vstack([points + d for d in ((0, 0), (0, 1), (1, 0), (1, 1))])
        (_, (a, b), _) = cv2.minAreaRect(corners)
        area, (cx, cy) = len(points), points.reshape(-1, 2).mean(axis=0)
        return cls(float(x + cx), float(y + cy), area=area, level=level,
                   solidity=area / max(cv2.contourArea(cv2.convexHull(corners)), 1),
                   rect=area / max(a * b, 1), aspect=max(a, b) / max(min(a, b), 1),
                   frame=(x, y, x + part.shape[1], y + part.shape[0]))


@dataclass(frozen=True)
class Limits:
    """What a patch must measure to be taken for a house."""
    area: tuple[float, float]
    solidity: float
    rect: float
    aspect: float

    def refusal(self, b: Blob) -> str:
        """Why a blob is not accepted; empty when it is."""
        lo, hi = self.area
        checks = ((b.area < lo, f"area {b.area} < {lo:g}"),
                  (b.area > hi, f"area {b.area} > {hi:g}"),
                  (b.solidity < self.solidity, f"solidity {b.solidity:.2f} < {self.solidity:g}"),
                  (b.rect < self.rect, f"rect {b.rect:.2f} < {self.rect:g}"),
                  (b.aspect > self.aspect, f"aspect {b.aspect:.1f} > {self.aspect:g}"))
        return ", ".join(text for bad, text in checks if bad)


class Blobs:
    """All dark, colourless patches of a sheet, at several darkness levels."""

    def __init__(self, bgr: np.ndarray, levels: list[float], chroma: float, cut: int, soft: float):
        lab = cv2.cvtColor(bgr.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)
        light = cv2.GaussianBlur(lab[..., 0], (0, 0), soft) if soft else lab[..., 0]
        grey = np.hypot(lab[..., 1], lab[..., 2]) < chroma
        self.all = [b for v in levels for b in self._at_level((light < v) & grey, v, cut)]

    @staticmethod
    def _at_level(ink: np.ndarray, level: float, cut: int) -> list[Blob]:
        ink = ink.astype(np.uint8)
        # Fill drawn outlines first, then cut off the lines that touch the mark (roads, letters).
        rings, tree = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        for c, h in zip(rings, tree[0] if tree is not None else ()):
            if h[3] >= 0 and cv2.contourArea(c) < 400:      # a small hole, not a street block
                cv2.drawContours(ink, [c], -1, 1, cv2.FILLED)
        if cut > 1:
            ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((cut, cut), np.uint8))
        _, label, stats, _ = cv2.connectedComponentsWithStats(ink)
        return [Blob.of((label[y:y + h, x:x + w] == i).astype(np.uint8), int(x), int(y), level)
                for i, (x, y, w, h, area) in enumerate(stats) if i and area >= 6]

    def near(self, p: Point, reach: float) -> list[Blob]:
        return sorted((b for b in self.all if b.distance(p) <= reach), key=p.distance)

    def why_none(self, p: Point) -> str:
        """Why no patch has its middle at a marked house."""
        over = [b.area for b in self.all
                if b.frame[0] <= p.x <= b.frame[2] and b.frame[1] <= p.y <= b.frame[3]]
        if over:
            return (f"grown together with something larger (area {min(over)}):"
                    " lower --dark, raise --cut")
        return "nothing dark here: raise --dark or --chroma, lower --cut"

    def accepted(self, limits: Limits, reach: float) -> list[Blob]:
        out: list[Blob] = []
        for b in self.all:                          # the same mark appears at several levels
            if not limits.refusal(b) and all(b.distance(o) > reach for o in out):
                out.append(b)
        return out


def measure(blobs: Blobs, marks: list[Point], reach: float) -> None:
    """Measurements of the hand-marked examples, and limits that would let the houses through."""
    good = []
    for kind in ("house", "other"):
        print(f"{kind}:  x,y | darkness level, area, solidity, rect, aspect")
        for m in (m for m in marks if m.kind == kind):
            near = blobs.near(m, reach)
            if not near:
                print(f"  {m.x:.0f},{m.y:.0f} | {blobs.why_none(m)}")
                continue
            # The level where the mark is whole, but not yet grown together with its neighbours.
            b = max(near, key=lambda b: b.area * (b.rect * b.solidity) ** 2)
            print(f"  {m.x:.0f},{m.y:.0f} | {b.level:g}, {b.area}, {b.solidity:.2f}, {b.rect:.2f},"
                  f" {b.aspect:.1f}")
            if kind == "house":
                good.append(b)
    if len(good) < 10:
        print("fewer than 10 houses measured: no proposal; if the marks are hollow or touch lines,"
              " use learn.py")
        return
    low, high = np.percentile([(b.area, b.solidity, b.rect, b.aspect) for b in good], [10, 90], 0)
    print(f"proposed from {len(good)} houses (10th-90th percentile with some room):\n"
          f"  --area {0.7 * low[0]:.0f},{1.4 * high[0]:.0f} --solidity {low[1] - 0.05:.2f}"
          f" --rect {low[2] - 0.06:.2f} --aspect {high[3] + 0.3:.1f}")


def write(out: str, bgr: np.ndarray, found: list[Blob], houses: list[Point]) -> None:
    with open(out + ".csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["x", "y", "area", "solidity", "rect", "aspect"])
        w.writerows([round(b.x, 1), round(b.y, 1), b.area, round(b.solidity, 2), round(b.rect, 2),
                     round(b.aspect, 2)] for b in found)
    view = bgr.copy()
    for points, radius, colour in ((found, 14, (0, 0, 255)), (houses, 18, (255, 120, 0))):
        for p in points:
            cv2.circle(view, (round(p.x), round(p.y)), radius, colour, 2)
    cv2.imwrite(out + "-view.jpg", view)
    print(f"{out}.csv, {out}-view.jpg written (red: found, blue: marked by hand)")


def main(argv: list[str] | None = None) -> None:
    def numbers(text: str) -> list[float]:
        return [float(v) for v in text.split(",")]
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("sheet")
    p.add_argument("--marks")
    p.add_argument("--box", type=Box.parse, help="x0,y0,x1,y1: where every house is marked")
    p.add_argument("--measure", action="store_true")
    p.add_argument("--dark", type=numbers, default=[38, 46, 54],
                   help="darkness levels to try, CIE L from 0 (black) to 100")
    p.add_argument("--chroma", type=float, default=17, help="ink more colourful than this is left")
    p.add_argument("--soft", type=float, default=0.6, help="blur before the darkness test, pixels")
    p.add_argument("--cut", type=int, default=3, help="lines thinner than this are cut off")
    p.add_argument("--area", type=numbers, default=[40, 900], help="smallest,largest; pixels")
    p.add_argument("--solidity", type=float, default=0.84)
    p.add_argument("--rect", type=float, default=0.70)
    p.add_argument("--aspect", type=float, default=2.2)
    p.add_argument("--reach", type=float, default=8, help="mark and blob are the same within this")
    p.add_argument("--out", default="found")
    a = p.parse_args(argv)
    bgr = cv2.imread(a.sheet)
    if bgr is None:
        raise SystemExit(f"cannot read {a.sheet}")
    marks = read_points(a.marks) if a.marks else []
    blobs = Blobs(bgr, a.dark, a.chroma, a.cut, a.soft)
    if a.measure:
        measure(blobs, marks, a.reach)
        return
    limits = Limits(tuple(a.area), a.solidity, a.rect, a.aspect)
    found = blobs.accepted(limits, a.reach)
    print(f"{len(found)} marks accepted")
    houses = [m for m in marks if m.kind == "house"]
    if houses:
        result = Comparison(found, houses, a.reach, a.box)
        result.report()
        for m in result.missed:
            near = blobs.near(m, a.reach)
            why = min((limits.refusal(b) for b in near), key=len) if near else blobs.why_none(m)
            print(f"  missed {m.x:.0f},{m.y:.0f}: {why}")
    write(a.out, bgr, found, houses)


if __name__ == "__main__":
    main()
