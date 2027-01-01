"""Forest tint on a scanned map: compare the possible contrasts, then make a mask.

    python tint.py sheet.png marks.csv --m-per-px 2.5
    python tint.py sheet.png marks.csv --m-per-px 2.5 --sigma 8 --channel b-a --min-ha 0.5 --out old

marks.csv has the header ``x,y,kind``: pixels marked by hand, kind "forest" or "open". Every second
mark of a kind only checks the result, so mark at least 20 of each and mix easy and hard places.
Writes <out>.png (white = forest), <out>-view.jpg (outline in red, wrong marks circled).
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass

import cv2
import numpy as np

CHANNELS = ("L", "a", "b", "b-a", "ink", "fit")


@dataclass(frozen=True)
class Marks:
    """Points marked by hand."""
    xy: np.ndarray                  # (n, 2), pixels
    forest: np.ndarray              # True = forest, False = open ground

    @classmethod
    def read(cls, file: str) -> Marks:
        with open(file, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        wrong = {r["kind"] for r in rows} - {"forest", "open"}
        if wrong:
            raise SystemExit(f"{file}: kind must be forest or open, found {sorted(wrong)}")
        return cls(np.array([[float(r["x"]), float(r["y"])] for r in rows]),
                   np.array([r["kind"] == "forest" for r in rows]))

    def halves(self) -> tuple[Marks, Marks]:
        """(to learn from, to check with): every second mark of each kind."""
        learn = np.zeros(len(self.forest), bool)
        for kind in (True, False):
            learn[np.flatnonzero(self.forest == kind)[::2]] = True
        if min(self.forest[learn].sum(), (~self.forest[learn]).sum()) < 5:
            raise SystemExit("too few marks: at least 10 of each kind, better 20")
        return Marks(self.xy[learn], self.forest[learn]), Marks(self.xy[~learn], self.forest[~learn])

    def on(self, image: np.ndarray) -> np.ndarray:
        """The values of an image at the marks."""
        i = np.round(self.xy).astype(int)
        return image[i[:, 1].clip(0, image.shape[0] - 1), i[:, 0].clip(0, image.shape[1] - 1)]

    def shares_right(self, said: np.ndarray) -> tuple[float, float]:
        """(forest found, open ground kept open)."""
        return float(said[self.forest].mean()), float((~said[~self.forest]).mean())


@dataclass(frozen=True)
class Cut:
    """A threshold, and the side (+1 or -1) on which forest lies."""
    value: float
    side: int

    @classmethod
    def between(cls, v: np.ndarray, forest: np.ndarray) -> Cut:
        """Halfway between the medians of the two kinds."""
        p, n = np.median(v[forest]), np.median(v[~forest])
        return cls(float((p + n) / 2), 1 if p >= n else -1)

    def forest(self, v: np.ndarray) -> np.ndarray:
        return (v - self.value) * self.side > 0


class Contrasts:
    """Paper and tint colour around each pixel, without the ink of lines, symbols and letters."""

    def __init__(self, rgb: np.ndarray, sigma: float, ink_step: float, marks: Marks):
        lab = cv2.cvtColor(rgb.astype(np.float32) / 255, cv2.COLOR_RGB2LAB)
        ink = self._ink(lab, sigma, ink_step)
        clean = 1 - ink
        weight = cv2.GaussianBlur(clean, (0, 0), sigma) + 1e-3
        L, a, b = (cv2.GaussianBlur(lab[..., i] * clean, (0, 0), sigma) / weight for i in range(3))
        self._image = {"L": L, "a": a, "b": b, "b-a": b - a,
                       "ink": 100 * cv2.GaussianBlur(ink, (0, 0), sigma)}
        self._image["fit"] = self._mixture(marks)

    def __getitem__(self, channel: str) -> np.ndarray:
        return self._image[channel]

    @staticmethod
    def _ink(lab: np.ndarray, sigma: float, step: float) -> np.ndarray:
        # The median over a window wider than a pen stroke is the colour without the stroke.
        k = 2 * max(3, round(1.5 * sigma)) + 1
        scaled = np.dstack([lab[..., 0] * 2.55, lab[..., 1] + 128, lab[..., 2] + 128])
        ground = cv2.medianBlur(scaled.clip(0, 255).astype(np.uint8), k).astype(np.float32)
        return ((np.abs(scaled - ground) / (2.55, 1, 1)).max(axis=2) > step).astype(np.float32)

    def _mixture(self, marks: Marks) -> np.ndarray:
        """Weighted sum of L, a, b and ink that separates the two kinds best (Fisher)."""
        names = ("L", "a", "b", "ink")
        X = np.stack([marks.on(self._image[n]) for n in names], axis=1)
        pos, neg = X[marks.forest], X[~marks.forest]
        spread = np.cov(pos.T) + np.cov(neg.T) + 0.5 * np.eye(len(names))
        w = np.linalg.solve(spread, pos.mean(0) - neg.mean(0))
        return sum(wi * self._image[n] for wi, n in zip(w, names))


def otsu(image: np.ndarray) -> float:
    lo, hi = np.percentile(image, [0.5, 99.5])
    u8 = ((image - lo) / (hi - lo + 1e-9) * 255).clip(0, 255).astype(np.uint8)
    t, _ = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return float(lo + (t + 0.5) / 255 * (hi - lo))


def tidy(mask: np.ndarray, sigma: float, px: float) -> np.ndarray:
    """Smooth the edge, then remove patches and fill holes below px pixels."""
    r = max(1, round(0.7 * sigma))
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, disc)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, disc) > 0
    for value in (True, False):
        _, lab, stats, _ = cv2.connectedComponentsWithStats((mask == value).astype(np.uint8))
        small = stats[:, cv2.CC_STAT_AREA] < px
        small[0] = False                            # label 0 is the other value
        mask = np.where(small[lab], not value, mask)
    return mask


def compare_settings(rgb: np.ndarray, learn: Marks, check: Marks, ink_step: float) -> None:
    """A table: how well each contrast tells forest from open ground at each smoothing."""
    print("share of the checking marks found right (0.50 = chance)\nsigma px "
          + "".join(f"{c:>7}" for c in CHANNELS))
    for sigma in (2, 4, 8, 16):
        seen = Contrasts(rgb, sigma, ink_step, learn)
        row = [np.mean(check.shares_right(
            Cut.between(learn.on(seen[c]), learn.forest).forest(check.on(seen[c])))) for c in CHANNELS]
        print(f"{sigma:>8} " + "".join(f"{x:>7.2f}" for x in row))
    print("start with the smallest sigma after which the numbers stop rising, and the simplest"
          " channel\nwithin 0.03 of the best; then run again with --sigma and --channel")


def make_mask(rgb: np.ndarray, marks: Marks, a: argparse.Namespace) -> None:
    learn, check = marks.halves()
    seen = Contrasts(rgb, a.sigma, a.ink_step, learn)[a.channel]
    cut = Cut.between(learn.on(seen), learn.forest)
    other = Cut(otsu(seen), cut.side)
    for name, c in (("the marks", cut), ("Otsu", other)):
        print(f"threshold from {name} {c.value:.2f}:"
              f" {np.mean(marks.shares_right(c.forest(marks.on(seen)))):.2f} of all marks right")
    if a.threshold:
        cut = other if a.threshold == "otsu" else Cut(float(a.threshold), cut.side)
    mask = tidy(cut.forest(seen), a.sigma, a.min_ha * 10_000 / a.m_per_px ** 2)
    found, kept = check.shares_right(check.on(mask))
    print(f"finished mask, checking marks only: forest found {found:.2f}, open ground kept open"
          f" {kept:.2f} ({len(check.xy)} marks); forest on {mask.mean():.0%} of the sheet")
    view = rgb[..., ::-1].copy()
    edges, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    cv2.drawContours(view, edges, -1, (0, 0, 255), 2)
    wrong = marks.on(mask) != marks.forest
    for (x, y), is_forest in zip(marks.xy[wrong], marks.forest[wrong]):
        print(f"  wrong at {x:.0f},{y:.0f}: marked {'forest' if is_forest else 'open'}")
        cv2.circle(view, (round(x), round(y)), 14, (255, 0, 255), 3)
    cv2.imwrite(a.out + ".png", mask.astype(np.uint8) * 255)
    cv2.imwrite(a.out + "-view.jpg", view)
    print(f"{a.out}.png, {a.out}-view.jpg written: look at the second one")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("sheet")
    p.add_argument("marks")
    p.add_argument("--m-per-px", type=float, required=True)
    p.add_argument("--sigma", type=float, help="smoothing in pixels; without it only a comparison")
    p.add_argument("--channel", choices=CHANNELS, default="fit")
    p.add_argument("--threshold", help='a number or "otsu"; default: halfway between the marks')
    p.add_argument("--ink-step", type=float, default=12, help="colour step that counts as ink")
    p.add_argument("--min-ha", type=float, default=0.5, help="smallest patch and smallest hole")
    p.add_argument("--out", default="forest")
    a = p.parse_args(argv)
    bgr = cv2.imread(a.sheet)
    if bgr is None:
        raise SystemExit(f"cannot read {a.sheet}")
    marks = Marks.read(a.marks)
    if a.sigma is None:
        compare_settings(bgr[..., ::-1], *marks.halves(), a.ink_step)
    else:
        make_mask(bgr[..., ::-1], marks, a)


if __name__ == "__main__":
    main()
