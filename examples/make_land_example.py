"""Build a small invented land file and "old map" to try ``metrikon land``.

Writes into ``examples/land-example/``:

* ``land.toml`` — two fields with names and five plots with their histories,
  covering every certainty. One sale is wrong on purpose (the seller never got
  the plot), for ``metrikon land check`` to notice;
* ``maps/sheet.jpg`` — a drawn "survey of 1880", scanned a little crookedly,
  with longitudes counted from Ferro as old Austrian sheets do.

The terrain is a real, unremarkable spot; all people, places and everything
drawn on the sheet are invented.

Usage::

    python examples/make_land_example.py [--out examples/land-example]
"""
from __future__ import annotations

import argparse
import itertools
import math
import random
import tomllib
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from metrikon.land.model import MERIDIANS

HERE = Path(__file__).resolve().parent

# The neat line of the sheet: 4' of longitude (east of Ferro) by 3' of latitude.
WEST, EAST = 38 + 59 / 60, 39 + 3 / 60
SOUTH, NORTH = 49 + 25.5 / 60, 49 + 28.5 / 60
CROSS = (49 + 27 / 60, 39 + 1 / 60)         # a fifth control point inside the frame
FRAME_W, FRAME_H = 1600, 1846               # its pixels: the ground proportions, ~3 m each
MARGIN_X, MARGIN_Y = 180, 200
CANVAS = (FRAME_W + 2 * MARGIN_X, FRAME_H + 2 * MARGIN_Y)
SS = 2                                      # drawn twice as large, then averaged

PAPER = (231, 219, 190)
INK = (52, 40, 30)
WATER = (70, 112, 140)

LAND = """\
title = "Land of the Nowak family"
about = "Invented people and plots, to try `metrikon land`."

[[maps]]
id = "survey1880"
title = "Survey map 1:25 000, Example Village"
year = "1880"
source = "Invented sheet drawn by examples/make_land_example.py"
file = "maps/sheet.jpg"
meridian = "ferro"
points = [
@POINTS@
]

[[areas]]
id = "hillside"
name = "Hillside"
community = "Example Village"
at = [49.4610, 21.3360]
radius = 350

[[areas]]
id = "long-meadow"
name = "Long Meadow"
community = "Example Village"
at = [49.4418, 21.3610]
radius = 400

[[plots]]
id = "p101"
title = "Meadow by the brook"
parcels = ["101/1", "101/2"]
register = ["24"]
community = "Example Village"
area = "long-meadow"
size = "3 morgi 800 sążni"
certainty = "exact"
at = [49.4440, 21.3590]
outline = [[49.4452, 21.3571], [49.4449, 21.3612], [49.4429, 21.3607], [49.4431, 21.3568]]
where = "Parcel numbers of the land register, found on the sheet."

[[plots.steps]]
date = "../1863"
kind = "register"
to = ["Jan Nowak"]
documents = ["land/register"]
checked = true

[[plots.steps]]
date = "1879-03"
kind = "inheritance"
from = ["Jan Nowak"]
to = ["Piotr Nowak"]
documents = ["inheritance/1879"]
checked = true

[[plots.steps]]
date = "1904-12-13"
kind = "sale"
from = ["Piotr Nowak"]
to = ["Michał Kowal"]
price = "600 crowns"
neighbours = ["Anna Wrona", "the brook"]
documents = ["contracts/1904"]
checked = true

[[plots]]
id = "p102"
title = "Orchard below the road"
parcels = ["214"]
community = "Example Village"
size = "1200 sążni"
certainty = "likely"
at = [49.4478, 21.3447]
radius = 150
where = "Below the road, next to the third house from the chapel."

[[plots.steps]]
date = "1884~"
kind = "gift"
from = ["Anna Kowal"]
to = ["Maria Nowak"]
documents = ["contracts/1884"]

# Wrong on purpose: Paweł Kowal never received this plot.
[[plots.steps]]
date = "1908"
kind = "sale"
from = ["Paweł Kowal"]
to = ["Jan Wrona"]
documents = ["contracts/1908"]

[[plots]]
id = "p103"
title = "Arable field on the hillside"
community = "Example Village"
area = "hillside"
size = "2 morgi"
certainty = "field"
where = "The contracts name the field and the neighbours, not a parcel."

[[plots.steps]]
date = "1843/1845"
kind = "register"
to = ["Michał Kowal"]
documents = ["land/survey-list"]

[[plots.steps]]
date = "1871"
kind = "dowry"
from = ["Michał Kowal"]
to = ["Anna Kowal"]
documents = ["contracts/1871"]

[[plots.steps]]
date = "1895/.."
kind = "inheritance"
from = ["Anna Kowal"]
to = ["Maria Nowak"]
what = "one half"

[[plots]]
id = "p104"
title = "Share in a pasture"
certainty = "unknown"
note = "Only a receipt mentions it; where it was is not known."

[[plots.steps]]
date = "1899-06-17"
kind = "lease"
from = ["Piotr Nowak"]
to = ["Jan Wrona"]
price = "4 crowns a year"
documents = ["receipts/1899"]

[[plots]]
id = "p105"
title = "House plot"
parcels = ["57"]
community = "Example Village"
size = "300 sążni"
certainty = "exact"
at = [49.4487, 21.3515]

[[plots.steps]]
date = "1872-04"
kind = "building"
to = ["Jan Nowak"]
what = "a wooden house"

[[plots.steps]]
date = "1890-11-02"
kind = "inheritance"
from = ["Jan Nowak"]
to = ["Maria Nowak"]
documents = ["inheritance/1890"]
"""


def _flat(lat: float, lon: float) -> tuple[float, float]:
    """A position (longitude east of Ferro) on the sheet as drawn, before it is scanned."""
    return (MARGIN_X + (lon - WEST) / (EAST - WEST) * FRAME_W,
            MARGIN_Y + (NORTH - lat) / (NORTH - SOUTH) * FRAME_H)


def _on_sheet(at: list[float]) -> tuple[float, float]:
    """The same for [lat, lon] as the land file has it, from Greenwich."""
    return _flat(at[0], at[1] - MERIDIANS["ferro"])


def _font(size: int, italic: bool = False) -> ImageFont.ImageFont:
    names = (["DejaVuSerif-Italic.ttf", "Times New Roman Italic.ttf", "Georgia Italic.ttf"]
             if italic else ["DejaVuSerif.ttf", "Times New Roman.ttf", "Georgia.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


class Pen:
    """Drawing on the sheet in its own pixels, whatever the supersampling."""

    def __init__(self):
        self.image = Image.new("RGB", (CANVAS[0] * SS, CANVAS[1] * SS), PAPER)
        self._draw = ImageDraw.Draw(self.image)

    def line(self, points, width: float = 2, fill=INK) -> None:
        self._draw.line([(x * SS, y * SS) for x, y in points], fill=fill,
                        width=max(1, round(width * SS)), joint="curve")

    def shape(self, points, fill=None, outline=None) -> None:
        self._draw.polygon([(x * SS, y * SS) for x, y in points], fill=fill, outline=outline)

    def text(self, xy, text: str, size: int, italic: bool = False, fill=INK,
             anchor: str = "mm") -> None:
        self._draw.text((xy[0] * SS, xy[1] * SS), text, font=_font(size * SS, italic), fill=fill,
                        anchor=anchor)


def _curve(points, wiggle: float, seed: int) -> list[tuple[float, float]]:
    """A gently wandering line through the given points."""
    rnd = random.Random(seed)
    out = []
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        length = math.hypot(x1 - x0, y1 - y0)
        nx, ny, phase = -(y1 - y0) / length, (x1 - x0) / length, rnd.uniform(2, 4)
        for i in range(40):
            t = i / 40
            off = wiggle * math.sin(math.pi * t) * math.sin(phase * 2 * math.pi * t)
            out.append((x0 + (x1 - x0) * t + nx * off, y0 + (y1 - y0) * t + ny * off))
    return [*out, points[-1]]


def _hill(pen: Pen, centre, rx: float, ry: float, seed: int) -> None:
    """Hachures: short strokes down the slope, heavier where it is steeper."""
    rnd = random.Random(seed)
    cx, cy = centre
    lobes = rnd.uniform(0, 2 * math.pi)         # so that no hill is a perfect oval
    for ring in range(2, 9):
        k = ring / 8
        strokes = int((rx + ry) * k / 5)
        width = 1 + 1.4 * math.sin(math.pi * k)
        for i in range(strokes):
            a = 2 * math.pi * (i + rnd.random() * 0.4) / strokes
            bulge = 1 + 0.13 * math.sin(3 * a + lobes)
            r0, r1 = (k + rnd.uniform(-0.02, 0.02)) * bulge, (k + rnd.uniform(0.07, 0.1)) * bulge
            pen.line([(cx + rx * r * math.cos(a), cy + ry * r * math.sin(a)) for r in (r0, r1)],
                     width, (112, 88, 62))


def _wood(pen: Pen, centre, rx: float, ry: float, seed: int) -> None:
    rnd = random.Random(seed)
    for _ in range(int(rx * ry / 220)):
        a, r = rnd.uniform(0, 2 * math.pi), math.sqrt(rnd.random())
        x, y = centre[0] + rx * r * math.cos(a), centre[1] + ry * r * math.sin(a)
        s = rnd.uniform(3, 5)
        pen.line([(x + s * math.cos(t / 10 * 2 * math.pi), y + s * math.sin(t / 10 * 2 * math.pi))
                  for t in range(11)], 1.2, (72, 88, 56))


def _house(pen: Pen, x: float, y: float, angle: float, long: float = 17, wide: float = 10) -> None:
    c, s = math.cos(angle), math.sin(angle)
    pen.shape([(x + c * dx - s * dy, y + s * dx + c * dy)
               for dx, dy in ((-long / 2, -wide / 2), (long / 2, -wide / 2),
                              (long / 2, wide / 2), (-long / 2, wide / 2))], fill=(25, 20, 18))


def _village(pen: Pen, road) -> None:
    rnd = random.Random(7)
    for i in range(22, len(road) - 20, 5):
        (x0, y0), (x1, y1) = road[i], road[i + 1]
        if not 420 < x0 < 1350:
            continue
        angle = math.atan2(y1 - y0, x1 - x0)
        side = rnd.choice((-1, 1)) * rnd.uniform(22, 34)
        _house(pen, x0 - math.sin(angle) * side, y0 + math.cos(angle) * side,
               angle + rnd.uniform(-0.2, 0.2))


def _chapel(pen: Pen, x: float, y: float) -> None:
    _house(pen, x, y, 0, 22, 14)
    pen.line([(x, y - 7), (x, y - 34)], 3)
    pen.line([(x - 9, y - 26), (x + 9, y - 26)], 3)


def _degrees(value: float) -> str:
    minutes, seconds = divmod(round(value * 3600), 60)
    d, m = divmod(minutes, 60)
    return f"{d}°{m:02d}′" + (f"{seconds:02d}″" if seconds else "")


def _frame(pen: Pen) -> None:
    left, top, right, bottom = MARGIN_X, MARGIN_Y, MARGIN_X + FRAME_W, MARGIN_Y + FRAME_H
    for gap, width in ((0, 2), (16, 7)):
        pen.line([(left - gap, top - gap), (right + gap, top - gap), (right + gap, bottom + gap),
                  (left - gap, bottom + gap), (left - gap, top - gap)], width)
    for i in range(1, 4):                       # minute ticks of longitude
        x = left + FRAME_W * i / 4
        for y in (top, bottom + 16):
            pen.line([(x, y - 16), (x, y)], 2)
    for i in range(1, 6):                       # half minutes of latitude
        y = top + FRAME_H * i / 6
        for x in (left, right + 16):
            pen.line([(x - 16, y), (x, y)], 2)
    for lon, x in ((WEST, left), (EAST, right)):
        pen.text((x, top - 40), _degrees(lon), 30)
        pen.text((x, bottom + 45), _degrees(lon), 30)
    for lat, y in ((NORTH, top + 14), (SOUTH, bottom - 14)):
        pen.text((left - 24, y), _degrees(lat), 26, anchor="rm")
        pen.text((right + 24, y), _degrees(lat), 26, anchor="lm")
    x, y = _flat(*CROSS)
    pen.line([(x - 22, y), (x + 22, y)], 2)
    pen.line([(x, y - 22), (x, y + 22)], 2)
    pen.text((x, top - 40), _degrees(CROSS[1]), 26)
    pen.text((left - 24, y), _degrees(CROSS[0]), 26, anchor="rm")


def _margins(pen: Pen) -> None:
    middle, bottom = CANVAS[0] / 2, MARGIN_Y + FRAME_H
    pen.text((middle, 62), "EXAMPLE  VILLAGE", 64)
    pen.text((middle, 118), "Survey of 1880  ·  1 : 25 000  ·  invented sheet", 30, italic=True)
    km = FRAME_H / ((NORTH - SOUTH) * 111.32)   # pixels per kilometre
    x0, y = middle - km / 2, bottom + 112
    pen.line([(x0, y), (x0 + km, y)], 3)
    for i in range(6):
        pen.line([(x0 + km * i / 5, y - 10), (x0 + km * i / 5, y + 10)], 3)
    pen.text((x0 - 20, y), "0", 26, anchor="rm")
    pen.text((x0 + km + 20, y), "1 km", 26, anchor="lm")
    pen.text((middle, bottom + 160), "Longitudes are counted east of Ferro", 26, italic=True)


def _drawing(land: dict) -> Image.Image:
    """The sheet as the engraver left it, with the fields and parcels of the land file."""
    areas = {a["id"]: a for a in land["areas"]}
    plots = {p["id"]: p for p in land["plots"]}
    pen = Pen()

    for i, (centre, rx, ry) in enumerate([((520, 560), 300, 230), ((1420, 760), 250, 330),
                                          ((480, 1620), 270, 260), ((1330, 1870), 300, 170)]):
        _hill(pen, centre, rx, ry, 10 + i)
    for i, (centre, rx, ry) in enumerate([((1500, 420), 200, 150), ((300, 1300), 110, 220),
                                          ((1560, 1550), 130, 170)]):
        _wood(pen, centre, rx, ry, 20 + i)

    brook = _curve([(1250, 200), (1180, 620), (1240, 1000), (1060, 1330), (990, 1720),
                    (880, 2046)], 30, 1)
    pen.line(brook[:100], 4, WATER)
    pen.line(brook[99:], 7, WATER)
    pen.text((1172, 1500), "Alder Brook", 32, italic=True, fill=WATER)

    road = _curve([(150, 1250), (500, 1080), (820, 960), (1080, 860), (1450, 560),
                   (1750, 420)], 6, 2)
    pen.line(road, 13)
    pen.line(road, 7, PAPER)
    _village(pen, road)
    _chapel(pen, 760, 900)
    pen.text((800, 820), "Example Village", 46)

    # The two parcels whose place is known, drawn where the land file says they are.
    meadow = [_on_sheet(p) for p in plots["p101"]["outline"]]
    pen.shape(meadow, outline=INK)
    pen.line([*meadow, meadow[0]], 3)
    pen.text(_on_sheet(plots["p101"]["at"]), "101", 30)
    x, y = _on_sheet(plots["p105"]["at"])
    _house(pen, x, y, -0.3)
    pen.text((x + 28, y + 14), "57", 24)

    for area in areas.values():
        pen.text(_on_sheet(area["at"]), area["name"], 44, italic=True)

    # Whatever ran past the neat line is trimmed by painting the margins again.
    left, top, right, bottom = MARGIN_X, MARGIN_Y, MARGIN_X + FRAME_W, MARGIN_Y + FRAME_H
    for x0, y0, x1, y1 in ((0, 0, CANVAS[0], top), (0, bottom, *CANVAS),
                           (0, 0, left, CANVAS[1]), (right, 0, *CANVAS)):
        pen.shape([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], fill=PAPER)
    _frame(pen)
    _margins(pen)
    return pen.image.resize(CANVAS, Image.LANCZOS)


def _scan(drawing: Image.Image) -> tuple[Image.Image, np.ndarray]:
    """The sheet on the scanner: a little turned, on uneven paper; with the transform."""
    w, h = CANVAS
    size = (w + 100, h + 100)
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    placed = np.float32([[75, 28], [w + 72, 62], [w + 30, h + 72], [28, h + 36]])
    matrix = cv2.getPerspectiveTransform(corners, placed)
    sheet = cv2.warpPerspective(np.asarray(drawing), matrix, size, flags=cv2.INTER_CUBIC,
                                borderValue=(244, 242, 238))
    noise = np.random.default_rng(1880)
    stains = cv2.resize(noise.normal(0, 5, (24, 20)).astype(np.float32), size,
                        interpolation=cv2.INTER_CUBIC)
    grain = noise.normal(0, 3.5, sheet.shape[:2]).astype(np.float32)
    aged = np.clip(sheet + (stains + grain)[..., None], 0, 255).astype(np.uint8)
    return Image.fromarray(aged), matrix


def _control_points(matrix: np.ndarray) -> str:
    """Where the corners and the cross of the graticule are on the scan."""
    known = [(NORTH, WEST), (NORTH, EAST), (SOUTH, EAST), (SOUTH, WEST), CROSS]
    pixels = cv2.perspectiveTransform(np.float64([[_flat(*k) for k in known]]), matrix)[0]
    return "\n".join(f"    [{x:.1f}, {y:.1f}, {lat:.6f}, {lon:.6f}],"
                     for (x, y), (lat, lon) in zip(pixels, known))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(HERE / "land-example"))
    out = Path(ap.parse_args().out)
    (out / "maps").mkdir(parents=True, exist_ok=True)

    scan, matrix = _scan(_drawing(tomllib.loads(LAND.replace("@POINTS@", ""))))
    scan.save(out / "maps" / "sheet.jpg", "JPEG", quality=88)
    (out / "land.toml").write_text(LAND.replace("@POINTS@", _control_points(matrix)),
                                   encoding="utf-8")
    print(f"wrote {out / 'land.toml'} and {out / 'maps' / 'sheet.jpg'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
