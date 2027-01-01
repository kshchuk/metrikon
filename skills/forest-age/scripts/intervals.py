"""Dated forest masks -> the interval in which each place became forest.

    python intervals.py 1880:old.png:60 1985:ls85.png:30 2024:now.png:30 --m-per-px 10

Each argument is date:mask:error. Masks (white forest, black open, grey no data) share one grid;
error is how far, in metres, an edge on that source can be from its true place. Nothing is claimed
inside that distance of an edge: ground counts as open only when it lies farther than the error
from any forest of that date. Writes <out>.png (class numbers), <out>-view.png (colours) and
prints the legend with the colour and the share of each class.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import cached_property

import cv2
import numpy as np

COLOURS = ((20, 83, 45), (74, 146, 72), (163, 190, 60), (240, 200, 60), (214, 96, 40),
           (130, 90, 170), (60, 130, 190), (190, 60, 110))
PAPER = (245, 245, 245)


@dataclass(frozen=True, eq=False)
class Source:
    """What one dated map or scene says about forest."""
    date: str
    image: np.ndarray               # white forest, black open, grey no data
    error: float                    # in pixels

    @cached_property
    def forest(self) -> np.ndarray:
        return self.image > 200

    @cached_property
    def blank(self) -> np.ndarray:
        return (self.image > 50) & ~self.forest

    @cached_property
    def surely_open(self) -> np.ndarray:
        return self._far_from(self.forest) & ~self.blank

    @cached_property
    def surely_forest(self) -> np.ndarray:
        return self._far_from(~self.forest) & ~self.blank

    def _far_from(self, what: np.ndarray) -> np.ndarray:
        if not what.any():
            return np.ones(what.shape, bool)
        return cv2.distanceTransform((~what).astype(np.uint8), cv2.DIST_L2, 5) > self.error


class IntervalMap:
    """Class number per pixel and the sentence that belongs to each number."""

    def __init__(self, sources: list[Source]):
        self._sources = sources             # oldest first
        self.legend = ["open now, no forest known before"]
        self.classes = np.zeros(sources[0].image.shape, np.uint8)
        self._explain_forest()
        self._explain_open()
        self._set(sources[-1].blank, f"no data for {sources[-1].date}")

    def drop_small(self, px: float) -> None:
        """Patches below px pixels get no date."""
        known = range(1, len(self.legend))
        self.legend.append("patch too small to give a date")
        for k in known:
            _, lab, stats, _ = cv2.connectedComponentsWithStats((self.classes == k).astype(np.uint8))
            small = stats[:, cv2.CC_STAT_AREA] < px
            small[0] = False
            self.classes[small[lab]] = len(self.legend) - 1

    def _set(self, where: np.ndarray, text: str) -> None:
        if where.any():
            self.legend.append(text)
            self.classes[where] = len(self.legend) - 1

    def _explain_forest(self) -> None:
        src = self._sources
        left = src[-1].forest.copy()                # not explained yet
        for k in range(len(src) - 2, -1, -1):       # the latest date on which it was surely open
            new = left & src[k].surely_open
            left &= ~new
            before = np.zeros(left.shape, bool)
            for s in src[:k]:
                before |= s.surely_forest
            for s in src[k + 1:]:                   # the first date after that with forest
                self._set(new & s.forest & ~before,
                          f"became forest between {src[k].date} and {s.date}")
                self._set(new & s.forest & before, f"forest before {src[k].date}, open in"
                          f" {src[k].date}, forest again by {s.date}")
                new = new & ~s.forest
        always = np.logical_and.reduce([s.forest for s in src])
        self._set(left & always, f"forest on every date since {src[0].date}")
        self._set(left & ~always, "forest now, too close to an old edge to say since when")

    def _explain_open(self) -> None:
        src = self._sources
        for earlier, later in zip(src[-2::-1], src[:0:-1]):
            self._set(src[-1].surely_open & earlier.surely_forest & (self.classes == 0),
                      f"forest in {earlier.date}, open by {later.date}")


def read_sources(texts: list[str], m_per_px: float) -> list[Source]:
    out: list[Source] = []
    for text in texts:
        date, rest = text.split(":", 1)
        file, error = rest.rsplit(":", 1)
        image = cv2.imread(file, cv2.IMREAD_GRAYSCALE)
        if image is None or (out and image.shape != out[0].image.shape):
            raise SystemExit(f"{file}: cannot read it, or its size differs from the first mask")
        out.append(Source(date, image, float(error) / m_per_px))
    if len(out) < 2:
        raise SystemExit("at least two dates are needed")
    return out


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("source", nargs="+", help="date:mask.png:error in metres, oldest first")
    p.add_argument("--m-per-px", type=float, required=True)
    p.add_argument("--min-ha", type=float, default=0.3, help="smaller patches get no date")
    p.add_argument("--inside", help="mask: count the shares only inside this area")
    p.add_argument("--out", default="intervals")
    a = p.parse_args(argv)
    sources = read_sources(a.source, a.m_per_px)
    result = IntervalMap(sources)
    result.drop_small(a.min_ha * 10_000 / a.m_per_px ** 2)
    area = np.ones(result.classes.shape, bool)
    if a.inside:
        area = cv2.imread(a.inside, cv2.IMREAD_GRAYSCALE) > 127
    print(f"area {area.sum() * a.m_per_px ** 2 / 1e4:.0f} ha")
    for s in sources:
        print(f"  forest {s.date}: {s.forest[area].mean():.0%}")
    view = np.full((*result.classes.shape, 3), PAPER, np.uint8)
    for k, text in enumerate(result.legend):
        colour = COLOURS[(k - 1) % len(COLOURS)] if k else PAPER
        view[result.classes == k] = colour
        print("  {} {:>4.0%}  #{:02x}{:02x}{:02x}  {}".format(
            k, (result.classes[area] == k).mean(), *colour, text))
    cv2.imwrite(a.out + ".png", result.classes)
    cv2.imwrite(a.out + "-view.png", view[..., ::-1])
    print(f"{a.out}.png, {a.out}-view.png written")


if __name__ == "__main__":
    main()
