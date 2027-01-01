"""`metrikon land`: laying a scanned map sheet over the modern map.

The sheet is drawn here with a transform that is known exactly, so where its
marks must land is plain Web Mercator arithmetic.
"""
import atexit
import os
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-georef-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np
import pytest
from PIL import Image

from metrikon.land import georef
from metrikon.land.model import MERIDIANS, LandError, MapSheet

FERRO = MERIDIANS["ferro"]
SOUTH, NORTH, WEST, EAST = 50.0, 50.25, 20.0, 20.25     # a 15' sheet, Greenwich
# Its corners on the scan, clockwise from north-west: turned and in slight perspective.
CORNERS = [(90, 60), (900, 100), (880, 1430), (50, 1380)]
GRATICULE = [(NORTH, WEST), (NORTH, EAST), (SOUTH, EAST), (SOUTH, WEST)]
MARKS = [(50.125, 20.125), (50.2, 20.05), (50.05, 20.2), (50.22, 20.21), (50.03, 20.04)]
PER_DEGREE = 111_319.49                                  # metres of latitude


def _unit(lat, lon):
    return (lon - WEST) / (EAST - WEST), (lat - SOUTH) / (NORTH - SOUTH)


TRUE = cv2.getPerspectiveTransform(np.float32([_unit(*g) for g in GRATICULE]),
                                   np.float32(CORNERS))


def _pixel(lat, lon):
    return cv2.perspectiveTransform(np.float64([[_unit(lat, lon)]]), TRUE)[0, 0]


def _draw(file: Path, marks=MARKS) -> Path:
    img = np.full((1500, 960, 3), (226, 214, 190), np.uint8)
    for lat, lon in marks:
        x, y = _pixel(lat, lon)
        cv2.circle(img, (round(x * 16), round(y * 16)), 5 * 16, (0, 0, 0), -1, cv2.LINE_AA, 4)
    Image.fromarray(img).save(file)
    return file


def _point(lat, lon):
    x, y = _pixel(lat, lon)
    return float(x), float(y), lat, lon - FERRO


@pytest.fixture
def sheet(tmp_path):
    return MapSheet(id="s1", title="Sheet", file=_draw(tmp_path / "scan.png"),
                    points=[_point(*g) for g in GRATICULE], meridian=FERRO, year="1880")


def _warp(sheet, out: Path):
    return georef.SheetWarper(out).warp(sheet)


def _merc(lat):
    return np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))


def _expected(warped, lat, lon):
    """Column and row of a position in an overlay that a web map stretches to its bounds."""
    south, west, north, east = warped.bounds
    col = (lon - west) / (east - west) * warped.width - 0.5
    row = (_merc(north) - _merc(lat)) / (_merc(north) - _merc(south)) * warped.height - 0.5
    return col, row


def _open(out: Path, warped) -> np.ndarray:
    return np.asarray(Image.open(out / warped.file).convert("RGB")).astype(int)


def _found(image, near, reach=12):
    """Centre of the dark mark closest to where it is looked for."""
    col, row = (round(v) for v in near)
    top, left = max(row - reach, 0), max(col - reach, 0)
    window = image[top:row + reach + 1, left:col + reach + 1]
    ys, xs = np.nonzero(window.sum(axis=2) < 200)
    assert len(xs), f"no mark near {near}"
    return np.array([left + xs.mean(), top + ys.mean()])


@pytest.mark.parametrize("resolution", [None, 40.0])      # as scanned, and shrunk
def test_marks_land_where_the_web_map_puts_them(sheet, tmp_path, resolution):
    w = _warp(replace(sheet, resolution=resolution), tmp_path)
    assert w.bounds == pytest.approx((SOUTH, WEST, NORTH, EAST))
    assert (w.file, w.year, w.residual_m, w.cached) == ("maps/s1.jpg", "1880", 0, False)
    image = _open(tmp_path, w)
    assert image.shape[:2] == (w.height, w.width)
    for lat, lon in MARKS:
        want = _expected(w, lat, lon)
        assert np.linalg.norm(_found(image, want) - want) < 1.0


def test_rows_follow_mercator_not_latitude(sheet, tmp_path):
    # A narrow strip through the middle mark, fine enough to tell 17 m apart.
    strip = replace(sheet, bounds=(SOUTH, 20.12, NORTH, 20.13), resolution=5.0)
    w = _warp(strip, tmp_path)
    want = _expected(w, *MARKS[0])
    assert np.linalg.norm(_found(_open(tmp_path, w), want, 30) - want) < 1.5


def test_shift_moves_the_map_east_and_north(sheet, tmp_path):
    fixed = replace(sheet, bounds=(SOUTH, WEST, NORTH, EAST))
    w0 = _warp(fixed, tmp_path / "a")
    w1 = _warp(replace(fixed, shift=(300.0, 200.0)), tmp_path / "b")
    lat, lon = MARKS[0]
    moved = (lat + 200 / PER_DEGREE, lon + 300 / (PER_DEGREE * np.cos(np.radians(lat))))
    want0, want1 = _expected(w0, lat, lon), _expected(w1, *moved)
    assert want1[0] > want0[0] + 10 and want1[1] < want0[1] - 7        # right and up
    step = _found(_open(tmp_path / "b", w1), want1) - _found(_open(tmp_path / "a", w0), want0)
    assert step == pytest.approx(np.subtract(want1, want0), abs=0.5)


def test_default_bounds_follow_the_shift(sheet, tmp_path):
    w = _warp(replace(sheet, shift=(0.0, 1000.0)), tmp_path)
    assert w.bounds[0] == pytest.approx(SOUTH + 1000 / PER_DEGREE)
    assert w.bounds[3] == pytest.approx(EAST)


def test_residual_shows_a_wrong_point(sheet):
    good = [*sheet.points, _point(*MARKS[1])]
    assert georef.Georeference(good, FERRO).residual_m < 1
    x, y, lat, lon = _point(*MARKS[1])
    bad = [*sheet.points, (x, y, lat + 0.002, lon)]         # 220 m off
    assert 50 < georef.Georeference(bad, FERRO).residual_m < 225


def test_to_pixel_gives_back_the_scan(sheet):
    fit = georef.Georeference(sheet.points, FERRO)
    assert np.array(fit.to_pixel(*MARKS[0])) == pytest.approx(_pixel(*MARKS[0]), abs=0.01)


def test_swapped_points_are_refused(sheet, tmp_path):
    a, b, c, d = sheet.points
    swapped = replace(sheet, points=[(*b[:2], *a[2:]), (*a[:2], *b[2:]), c, d])
    with pytest.raises(LandError, match="map s1: the control points"):
        _warp(swapped, tmp_path)


def test_points_mostly_on_one_line_are_refused(sheet):
    a, b, _, d = sheet.points
    middle = _point(NORTH, (WEST + EAST) / 2)               # on the top edge, with a and b
    with pytest.raises(ValueError, match="control points"):
        georef.Georeference([a, middle, b, d], FERRO)


def test_outside_the_scan_is_white_and_the_size_is_capped(sheet, tmp_path):
    wide = replace(sheet, bounds=(SOUTH - 0.1, WEST - 0.1, NORTH + 0.1, EAST + 0.1),
                   resolution=1.0)
    w = _warp(wide, tmp_path)
    assert max(w.width, w.height) == 6000
    assert _open(tmp_path, w)[5, 5].min() > 250


def test_cache(sheet, tmp_path, monkeypatch):
    first = _warp(sheet, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(georef, "_read", lambda file: pytest.fail("the scan was read again"))
        again = _warp(replace(sheet, title="Renamed"), tmp_path)
    assert again == replace(first, title="Renamed", cached=True)
    changed = replace(sheet, resolution=40.0)
    assert not _warp(changed, tmp_path).cached
    assert _warp(changed, tmp_path).cached
    _draw(sheet.file, MARKS[:2])
    os.utime(sheet.file, ns=(1, 1))             # a new time even on a coarse clock
    assert not _warp(changed, tmp_path).cached
    (tmp_path / first.file).unlink()
    assert not _warp(changed, tmp_path).cached


def test_bounds_off_the_sheet(sheet, tmp_path):
    with pytest.raises(LandError, match="do not touch"):
        _warp(replace(sheet, bounds=(10.0, 10.0, 11.0, 11.0)), tmp_path)
    with pytest.raises(LandError, match="south, west, north, east"):
        _warp(replace(sheet, bounds=(NORTH, WEST, SOUTH, EAST)), tmp_path)


@pytest.mark.parametrize("content", [None, b"not a picture"])
def test_missing_or_broken_scan(sheet, tmp_path, content):
    file = tmp_path / "gone.jpg"
    if content:
        file.write_bytes(content)
    with pytest.raises(LandError, match="gone.jpg"):
        _warp(replace(sheet, file=file), tmp_path)
