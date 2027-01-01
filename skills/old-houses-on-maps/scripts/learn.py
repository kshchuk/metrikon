"""House marks that size and shape cannot catch (hollow, half filled, touching a road), by example.

    python learn.py sheet.png --marks marks.csv --box 400,300,1600,1200 --symbol 14
    python learn.py sheet.png --marks marks.csv --box 400,300,1600,1200 --symbol 14 --keep 0.6

marks.csv as for detect.py; every house inside the box must be marked, 30 at least. --symbol is the
usual width of a mark in pixels. The program learns how the edges around a house run, in all eight
turns and mirror images. First it learns from one half of the box and is tested on the other, and
prints precision and recall for several limits. With --keep it then searches the whole sheet.
The result is a list of places to look at, best first, not a list of houses.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass

import cv2
import numpy as np
from score import Box, Comparison, Point, read_points

SIZE = 12                           # a mark is brought to this width before anything else
TURNS = 8                           # directions of an edge
STEP = np.arange(-9, 10, 3)         # where around a point the picture is read


@dataclass(frozen=True)
class Find(Point):
    score: float = 0


class EdgePicture:
    """Darkness against the surroundings, and the strength of its edges in eight directions."""

    def __init__(self, bgr: np.ndarray):
        lab = cv2.cvtColor(bgr.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)
        ground = cv2.GaussianBlur(lab[..., 0], (0, 0), SIZE)
        dark = np.clip((ground - lab[..., 0]) / 40, 0, 1.5)
        dark[np.hypot(lab[..., 1], lab[..., 2]) > 25] = 0       # coloured lines are not houses
        gx, gy = (cv2.Sobel(dark, cv2.CV_32F, *d) for d in ((1, 0), (0, 1)))
        unit = 2 * np.pi / TURNS
        turn = np.arctan2(gy, gx) % (2 * np.pi)
        layers = [dark]
        for i in range(TURNS):
            off = np.abs((turn - i * unit + np.pi) % (2 * np.pi) - np.pi)
            layers.append(np.hypot(gx, gy) * np.clip(1 - off / unit, 0, 1) / 4)
        self.layers = np.stack([cv2.GaussianBlur(c, (0, 0), 1.3) for c in layers])

    def around(self, p: np.ndarray) -> np.ndarray:
        """What the layers say on a grid around each point: (points, rows, columns, layers)."""
        p = np.round(p).astype(int)
        y = np.clip(p[:, 1, None, None] + STEP[None, :, None], 0, self.layers.shape[1] - 1)
        x = np.clip(p[:, 0, None, None] + STEP[None, None, :], 0, self.layers.shape[2] - 1)
        return np.moveaxis(self.layers[:, y, x], 0, -1)


def turned(f: np.ndarray) -> np.ndarray:
    """The same examples in all quarter turns and mirror images."""
    mirrored = f[:, :, ::-1]
    mirrored = np.concatenate([mirrored[..., :1],
                               mirrored[..., 1:][..., [(4 - i) % 8 for i in range(8)]]], -1)
    out = []
    for g in (f, mirrored):
        for r in range(4):
            t = np.rot90(g, r, (1, 2))
            out.append(np.concatenate([t[..., :1], np.roll(t[..., 1:], -2 * r, axis=-1)], -1))
    return np.concatenate(out)


class HouseModel:
    """A score for every place: 0 for other ground, 1 for a usual house (Fisher)."""

    def __init__(self, picture: EdgePicture, houses: np.ndarray, elsewhere: np.ndarray):
        near = np.concatenate([houses + d for d in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))])
        pos = turned(picture.around(near)).reshape(8 * len(near), -1)
        neg = picture.around(elsewhere).reshape(len(elsewhere), -1)
        spread = np.cov(neg.T)
        spread += 0.03 * np.trace(spread) / len(spread) * np.eye(len(spread))
        w = np.linalg.solve(spread, pos.mean(0) - neg.mean(0))
        zero = np.median(neg @ w)
        one = np.median(picture.around(houses).reshape(len(houses), -1) @ w)
        self._weights = (w / (one - zero)).reshape(len(STEP), len(STEP), -1).astype(np.float32)
        self._zero = float(zero / (one - zero))

    def search(self, picture: EdgePicture, lowest: float = 0.3) -> list[Find]:
        """Local maxima of the score over the whole picture."""
        rows, cols = picture.layers.shape[1:]
        score = np.full((rows, cols), -self._zero, np.float32)
        for i, dy in enumerate(STEP):
            for j, dx in enumerate(STEP):
                part = np.tensordot(self._weights[i, j], picture.layers, 1)
                score += cv2.warpAffine(part, np.float32([[1, 0, -dx], [0, 1, -dy]]), (cols, rows))
        top = (score == cv2.dilate(score, np.ones((9, 9), np.uint8))) & (score > lowest)
        return [Find(float(x), float(y), score=float(score[y, x])) for y, x in zip(*np.nonzero(top))]


def cross_check(picture: EdgePicture, houses: np.ndarray, ground: np.ndarray, box: Box) -> None:
    """Learn on one side of the box, test on the other, both ways."""
    middle, tested = np.median(houses[:, 0]), []
    for left in (True, False):
        model = HouseModel(picture, houses[(houses[:, 0] < middle) == left],
                           ground[(ground[:, 0] < middle) == left])
        tested += [f for f in model.search(picture) if (f.x < middle) != left and f in box]
    marks = [Point(x, y) for x, y in houses]
    print("learned on one half, tested on the other:\n limit precision recall  places to look at")
    for limit in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        found = [f for f in tested if f.score >= limit]
        c = Comparison(found, marks, SIZE / 2)
        print(f"  {limit:.1f}   {c.precision:>6.2f} {c.recall:>7.2f} {len(found):>8}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("sheet")
    p.add_argument("--marks", required=True)
    p.add_argument("--box", required=True, type=Box.parse)
    p.add_argument("--symbol", required=True, type=float, help="usual width of a mark, pixels")
    p.add_argument("--keep", type=float, help="lowest score to list; choose it from the table")
    p.add_argument("--out", default="learned")
    a = p.parse_args(argv)
    bgr = cv2.imread(a.sheet)
    if bgr is None:
        raise SystemExit(f"cannot read {a.sheet}")
    k = SIZE / a.symbol
    picture = EdgePicture(cv2.resize(bgr, None, fx=k, fy=k,
                                     interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC))
    box = Box(a.box.x0 * k, a.box.y0 * k, a.box.x1 * k, a.box.y1 * k)
    houses = np.array([(m.x * k, m.y * k) for m in read_points(a.marks)
                       if m.kind == "house" and m in a.box]).reshape(-1, 2)
    if len(houses) < 30:
        raise SystemExit(f"{len(houses)} houses marked inside the box; mark at least 30")
    rng = np.random.default_rng(0)
    ground = rng.uniform([box.x0, box.y0], [box.x1, box.y1], (8000, 2))
    away = np.hypot(*(ground[:, None] - houses[None]).transpose(2, 0, 1)).min(axis=1)
    ground = ground[away > SIZE / 2]
    cross_check(picture, houses, ground, box)
    if a.keep is None:
        print("choose the limit that still finds nearly all houses, then run again with --keep")
        return
    found = HouseModel(picture, houses, ground).search(picture, a.keep)
    view = bgr.copy()
    with open(a.out + ".csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["x", "y", "score"])
        for q in sorted(found, key=lambda q: -q.score):
            out.writerow([round(q.x / k, 1), round(q.y / k, 1), round(q.score, 2)])
            cv2.circle(view, (round(q.x / k), round(q.y / k)), round(a.symbol), (0, 0, 255), 2)
    cv2.imwrite(a.out + "-view.jpg", view)
    print(f"{len(found)} places -> {a.out}.csv, {a.out}-view.jpg")


if __name__ == "__main__":
    main()
