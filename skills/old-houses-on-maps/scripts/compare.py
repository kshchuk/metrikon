"""Which old houses have no building near them today, and does that mean anything?

    python compare.py checked.csv modern.csv --map maps/survey1880.json --error 60

modern.csv has the columns lat,lon. The old points have them too, or x,y: pixels on a sheet that
`metrikon land build` has laid straight; then --map names the .json file beside that image.
--error is how far, in metres, a house mark can be from its true place: error of the sheet on known
points, after its common shift is removed, plus half the size of the drawn mark.
The same old points, moved away in random directions, show how often a building would be near by
chance: where that is nearly as frequent, "a building stands there today" proves nothing.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import dataclass

import numpy as np

GONE, MAYBE, NEAR = "gone", "maybe gone", "building near"


@dataclass(frozen=True)
class Sheet:
    """A map image laid straight: even in longitude and in Web Mercator, not in latitude."""
    bounds: tuple[float, float, float, float]       # south, west, north, east
    width: int
    height: int

    @classmethod
    def read(cls, file: str) -> Sheet:
        with open(file, encoding="utf-8") as f:
            m = json.load(f)["result"]
        return cls(tuple(m["bounds"]), m["width"], m["height"])

    def place(self, x: float, y: float) -> tuple[float, float]:
        """(latitude, longitude) of a pixel."""
        south, west, north, east = self.bounds
        top, bottom = (math.asinh(math.tan(math.radians(v))) for v in (north, south))
        v = top - (y + 0.5) / self.height * (top - bottom)
        return (math.degrees(math.atan(math.sinh(v))),
                west + (x + 0.5) / self.width * (east - west))


class Neighbours:
    """Distances from old points to the nearest building of today."""

    def __init__(self, modern: np.ndarray, error: float):
        self._modern, self._error = modern, error

    def nearest(self, old: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Distance of each point, and the vector to its nearest building."""
        v = self._modern[None] - old[:, None]
        d = np.hypot(v[..., 0], v[..., 1])
        i = d.argmin(axis=1)
        return d.min(axis=1), v[np.arange(len(old)), i]

    def share_near(self, old: np.ndarray) -> float:
        return float((self.nearest(old)[0] <= self._error).mean())

    def by_chance(self, old: np.ndarray) -> float:
        """The same share for the points moved away in random directions."""
        rng, out = np.random.default_rng(0), []
        for _ in range(50):
            t, far = rng.uniform(0, 2 * math.pi), rng.uniform(4, 8) * self._error
            out.append(self.share_near(old + far * np.array([math.cos(t), math.sin(t)])))
        return float(np.mean(out))

    def better_shift(self, old: np.ndarray) -> tuple[float, float, float] | None:
        """(share near, east, north) if a small shift brings many more points to a building.

        A sheet that lies a little off hides most of the houses that still stand.
        """
        steps = np.arange(-4, 5) * self._error / 2
        share, e, n = max((self.share_near(old + [e, n]), e, n) for e in steps for n in steps)
        if share <= self.share_near(old) + 0.1:
            return None
        d, v = self.nearest(old + [e, n])
        east, north = np.median(v[d <= self._error], axis=0) + [e, n]
        return share, float(east), float(north)


def metres(p: np.ndarray, origin: np.ndarray) -> np.ndarray:
    """(east, north) from the origin; good to a few metres over some tens of kilometres."""
    k = 111_320 * math.cos(math.radians(origin[0]))
    return np.stack([(p[:, 1] - origin[1]) * k, (p[:, 0] - origin[0]) * 111_200], axis=1)


def places(rows: list[dict], sheet: Sheet | None = None) -> np.ndarray:
    """(latitude, longitude) of each row."""
    return np.array([sheet.place(float(r["x"]), float(r["y"])) if sheet
                     else (float(r["lat"]), float(r["lon"])) for r in rows])


def read(file: str) -> list[dict]:
    with open(file, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("old")
    p.add_argument("modern")
    p.add_argument("--error", type=float, required=True)
    p.add_argument("--map", type=Sheet.read, help="<id>.json beside the sheet, for pixels")
    p.add_argument("--shift", type=lambda s: [float(v) for v in s.split(",")], default=[0, 0],
                   help="metres east,north from where the sheet shows a thing to where it is")
    p.add_argument("--out", default="compared.csv")
    a = p.parse_args(argv)
    rows = read(a.old)
    old_ll, new_ll = places(rows, a.map), places(read(a.modern))
    origin = old_ll.mean(axis=0)
    old, new = metres(old_ll, origin) + a.shift, metres(new_ll, origin)
    # Buildings far outside the area cannot be the nearest one and only cost memory.
    new = new[((new > old.min(0) - 10 * a.error) & (new < old.max(0) + 10 * a.error)).all(axis=1)]
    if not len(new):
        raise SystemExit("no modern building in the area: check the columns lat and lon")
    today = Neighbours(new, a.error)
    d, _ = today.nearest(old)
    status = np.where(d > 2 * a.error, GONE, np.where(d > a.error, MAYBE, NEAR))
    for k in (GONE, MAYBE, NEAR):
        print(f"{(status == k).sum():>5} {k}")
    print(f"building near: {today.share_near(old):.0%} of the old houses; {today.by_chance(old):.0%}"
          " of the same points moved away at random")
    better = today.better_shift(old)
    if better:
        print("moved {1:+.0f} m east and {2:+.0f} m north, {0:.0%} would have a building near:\n"
              "the sheet may be shifted; check on a church or a river bend, then use"
              " --shift".format(*better))
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        added = [c for c in ("lat", "lon") if c not in rows[0]] + ["status", "nearest_m"]
        w = csv.DictWriter(f, [*rows[0], *added])
        w.writeheader()
        w.writerows({**r, "lat": round(lat, 6), "lon": round(lon, 6), "status": s,
                     "nearest_m": round(x)} for r, (lat, lon), s, x in zip(rows, old_ll, status, d))
    print(f"{a.out} written")


if __name__ == "__main__":
    main()
