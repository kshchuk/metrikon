"""Forest in a satellite scene, learned from places that are certain, not from a fixed NDVI.

    python separate.py scene1985.npy --forest sure_forest.png --open sure_open.png --out 1985

scene.npy: reflectance as (bands, rows, columns); NaN where there is cloud or no data.
The two masks (white = yes) are on the same grid: places that were forest, or open, both in the
year of the scene and in the year of the source that the masks come from. They must not overlap.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from itertools import combinations

import cv2
import numpy as np


def features(bands: np.ndarray) -> np.ndarray:
    """(pixels, features): the bands and the normalised difference of every pair of them."""
    pairs = [(x - y) / (np.abs(x) + np.abs(y) + 1e-6) for x, y in combinations(bands, 2)]
    return np.stack([*bands, *pairs]).reshape(len(bands) + len(pairs), -1).T


@dataclass(frozen=True)
class Separation:
    """Fisher weights, and the cut halfway between the medians of the two kinds."""
    weights: np.ndarray
    cut: float

    @classmethod
    def learn(cls, forest: np.ndarray, open_: np.ndarray) -> Separation:
        spread = np.cov(forest.T) + np.cov(open_.T)
        spread += 1e-4 * np.trace(spread) / len(spread) * np.eye(len(spread))
        w = np.linalg.solve(spread, forest.mean(0) - open_.mean(0))
        return cls(w, float((np.median(forest @ w) + np.median(open_ @ w)) / 2))

    def score(self, X: np.ndarray) -> np.ndarray:
        """Above 0 is forest."""
        return X @ self.weights - self.cut


def read_mask(file: str, shape: tuple[int, int]) -> np.ndarray:
    m = cv2.imread(file, cv2.IMREAD_GRAYSCALE)
    if m is None or m.shape != shape:
        raise SystemExit(f"{file}: cannot read it, or its size is not {shape[1]}x{shape[0]}")
    return (m > 127).ravel()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("scene")
    p.add_argument("--forest", required=True)
    p.add_argument("--open", required=True)
    p.add_argument("--block", type=int, default=32, help="side of the checking squares, pixels")
    p.add_argument("--out", default="forest")
    a = p.parse_args(argv)
    bands = np.load(a.scene).astype(np.float32)
    shape = bands.shape[1:]
    X = features(bands)
    clear = np.isfinite(X).all(axis=1)
    forest, open_ = (read_mask(f, shape) & clear for f in (a.forest, a.open))
    if (forest & open_).any():
        raise SystemExit("the two masks overlap")
    # Neighbouring pixels are almost copies of each other, so whole squares are kept for the check.
    row, col = np.indices(shape)
    half = ((row // a.block + col // a.block) % 2).ravel().astype(bool)
    for name, m in (("forest", forest), ("open", open_)):
        if min((m & half).sum(), (m & ~half).sum()) < 200:
            raise SystemExit(f"too few certain pixels of {name} in one half; mark more places"
                             " or use a smaller --block")
    test = Separation.learn(X[forest & half], X[open_ & half])
    print(f"squares kept for the check: forest found {(test.score(X[forest & ~half]) > 0).mean():.2f},"
          f" open ground kept open {(test.score(X[open_ & ~half]) < 0).mean():.2f}")

    score = np.full(len(X), np.nan)
    score[clear] = Separation.learn(X[forest], X[open_]).score(X[clear])
    # How much of the scene lies between the two kinds: young trees, scrub, gardens, mixed pixels.
    lo, hi = sorted((np.percentile(score[open_], 95), np.percentile(score[forest], 5)))
    doubt = ((score[clear] > lo) & (score[clear] < hi)).mean()
    print(f"forest {(score[clear] > 0).mean():.0%} of the clear pixels, in doubt {doubt:.0%},"
          f" no data {(~clear).mean():.0%}")
    mask = np.where(~clear, 128, np.where(np.nan_to_num(score) > 0, 255, 0)).astype(np.uint8)
    cv2.imwrite(a.out + ".png", mask.reshape(shape))
    print(f"{a.out}.png written (white forest, black open, grey no data)")


if __name__ == "__main__":
    main()
