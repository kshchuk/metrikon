"""Lay a scanned map sheet straight, so a web map can show it as an image overlay.

``Georeference`` is the fit between the sheet and the ground, ``MercatorGrid``
the pixels of the result, ``SheetWarper`` reads the scan and writes the image.

The grid is even in longitude and in Web Mercator y: web maps stretch an
overlay evenly between its corners in that projection, and a grid even in
latitude would be about 20 m off in the middle of a sheet 15' high.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .export import WarpedMap
from .model import LandError, MapSheet

Bounds = tuple[float, float, float, float]      # south, west, north, east

_RADIUS = 6378137.0                         # metres; the sphere of Web Mercator
_DEGREE = _RADIUS * np.pi / 180             # metres per degree of latitude
_MAX_SIDE = 6000                            # pixels; larger images stall a browser
_STRIP = 512                                # rows resampled at a time, to save memory
_QUALITY = 82
_PAPER = (255, 255, 255)                    # where the output leaves the scan


class Georeference:
    """Where on the scan a position on the ground is, fitted to control points.

    A homography (rotation, scale, shear, perspective) through all points by
    least squares, none rejected. ``residual_m`` is the largest distance on the
    ground between a point and where the fit puts it. Four points are always
    fitted exactly (residual 0), so they cannot reveal a mistake; five or more can.
    """

    def __init__(self, points: list[tuple[float, float, float, float]],
                 meridian: float = 0.0, shift: tuple[float, float] = (0.0, 0.0)):
        table = np.array(points, dtype=float)
        pixels, lat, lon = table[:, :2], table[:, 2], table[:, 3] + meridian
        self._lat0, self._lon0 = lat.mean(), lon.mean()
        self._east_degree = _DEGREE * np.cos(np.radians(self._lat0))
        self._east, self._north = shift
        ground = np.column_stack(self._metres(lat, lon))
        # Coordinates near 1 keep the fit well conditioned.
        self._scale = np.abs(ground).max() or 1.0
        self._matrix = _homography(ground / self._scale, pixels)
        back = cv2.perspectiveTransform(pixels[None], np.linalg.inv(self._matrix))[0]
        self.residual_m = float(np.linalg.norm(back * self._scale - ground, axis=1).max())
        # The box around the points, moved like everything else: what to cut by default.
        self.box: Bounds = (float(lat.min() + self._north / _DEGREE),
                            float(lon.min() + self._east / self._east_degree),
                            float(lat.max() + self._north / _DEGREE),
                            float(lon.max() + self._east / self._east_degree))

    def _metres(self, lats, lons):
        """East and north of the middle of the points, on the ground."""
        return (lons - self._lon0) * self._east_degree, (lats - self._lat0) * _DEGREE

    def to_pixel(self, lats, lons) -> tuple[np.ndarray, np.ndarray]:
        """Scan x, y of modern positions; NaN beyond the horizon of the perspective."""
        east, north = self._metres(lats, lons)
        u, v = (east - self._east) / self._scale, (north - self._north) / self._scale
        x, y, w = (row[0] * u + row[1] * v + row[2] for row in self._matrix)
        w = np.where(w > 0, w, np.nan)
        return x / w, y / w

    @property
    def metres_per_pixel(self) -> float:
        """Ground resolution of the scan in the middle of the points."""
        (a, b, c), (d, e, f), (g, h, i) = self._matrix
        det = (a * i - c * g) * (e * i - f * h) - (b * i - c * h) * (d * i - f * g)
        return float(self._scale * i * i / np.sqrt(abs(det)))

    def touches(self, bounds: Bounds, width: int, height: int) -> bool:
        """Does any of these bounds fall on a scan of this size?"""
        south, west, north, east = bounds
        x, y = self.to_pixel(np.array([north, north, south, south]),
                             np.array([west, east, east, west]))
        quad = np.column_stack([x, y]).astype(np.float32)
        frame = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32) - 0.5
        return bool(np.isfinite(quad).all()) and cv2.intersectConvexConvex(quad, frame)[0] > 0


def _spread(points: np.ndarray) -> bool:
    """Are there four points with no three on a line? With less, many fits are equally good."""
    def triangle(a, b, c):
        return abs(np.linalg.det([b - a, c - a])) > 1e-3
    return any(all(triangle(*three) for three in combinations(four, 3))
               for four in combinations(points, 4))


def _homography(ground: np.ndarray, pixels: np.ndarray) -> np.ndarray:
    matrix, _ = cv2.findHomography(ground, pixels, 0)
    # Points on both sides of the horizon mean that some of them are swapped.
    if (_spread(ground) and matrix is not None and abs(np.linalg.det(matrix)) > 1e-9
            and (ground @ matrix[2, :2] + matrix[2, 2] > 0).all()):
        return matrix
    raise ValueError("the control points do not fit one sheet; they must not lie on one line,"
                     " and each pixel must go with its own latitude and longitude")


def _mercator(lat):
    return np.arctanh(np.sin(np.radians(lat)))


def _metres_per_radian(bounds: Bounds) -> float:
    """Ground metres per radian of Web Mercator, in the middle of the bounds."""
    south, _, north, _ = bounds
    return float(_RADIUS * np.cos(np.radians((south + north) / 2)))


@dataclass(frozen=True)
class MercatorGrid:
    """The pixels of an overlay: even in longitude and in Web Mercator y."""
    bounds: Bounds
    cols: int
    rows: int

    @classmethod
    def cover(cls, bounds: Bounds, resolution: float) -> MercatorGrid:
        """About `resolution` metres per pixel, the longer side at most 6000 px."""
        south, west, north, east = bounds
        metres = _metres_per_radian(bounds)
        wide = np.radians(east - west) * metres
        high = (_mercator(north) - _mercator(south)) * metres
        step = max(resolution, max(wide, high) / _MAX_SIDE)
        return cls(bounds, max(1, round(wide / step)), max(1, round(high / step)))

    @property
    def metres_per_pixel(self) -> float:
        south, _, north, _ = self.bounds
        span = _mercator(north) - _mercator(south)
        return float(span / self.rows * _metres_per_radian(self.bounds))

    def longitudes(self) -> np.ndarray:
        """Of the pixel centres of the columns."""
        _, west, _, east = self.bounds
        return west + (np.arange(self.cols) + 0.5) / self.cols * (east - west)

    def latitudes(self, first: int, count: int) -> np.ndarray:
        """Of the pixel centres of rows `first` to `first + count`, north first."""
        south, _, north, _ = self.bounds
        top, bottom = _mercator(north), _mercator(south)
        y = top - (np.arange(first, first + count) + 0.5) / self.rows * (top - bottom)
        return np.degrees(np.arctan(np.sinh(y)))


def _resample(image: np.ndarray, fit: Georeference, grid: MercatorGrid) -> np.ndarray:
    """The scan seen through the fit, pixel by pixel of the grid."""
    height, width = image.shape[:2]
    shrink = grid.metres_per_pixel / fit.metres_per_pixel
    if shrink > 1:
        # Shrinking by sampling alone would break up thin lines: average them first.
        size = (max(1, round(width / shrink)), max(1, round(height / shrink)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    fx, fy = image.shape[1] / width, image.shape[0] / height
    result = np.empty((grid.rows, grid.cols, 3), np.uint8)
    lons = grid.longitudes()[None, :]
    for first in range(0, grid.rows, _STRIP):
        part = result[first:first + _STRIP]
        x, y = fit.to_pixel(grid.latitudes(first, len(part))[:, None], lons)
        map_x = ((x + 0.5) * fx - 0.5).astype(np.float32)
        map_y = ((y + 0.5) * fy - 0.5).astype(np.float32)
        part[:] = cv2.remap(image, map_x, map_y, cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_CONSTANT, borderValue=_PAPER)
    return result


def _read(file: Path) -> np.ndarray:
    limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None           # the user's own scan, however large
    try:
        with Image.open(file) as img:
            # Points are picked in viewers, which turn a photo the way its EXIF says.
            return np.asarray(ImageOps.exif_transpose(img).convert("RGB"))
    finally:
        Image.MAX_IMAGE_PIXELS = limit


class RenderRecord:
    """``<id>.json`` beside an image: what it was made from and what came out."""

    def __init__(self, image: Path):
        self._image = image
        self._file = image.with_suffix(".json")

    def recall(self, settings: dict) -> dict | None:
        """The earlier result, if the image is still there and was made from these settings."""
        try:
            old = json.loads(self._file.read_text(encoding="utf-8"))
            same = old["settings"] == settings and self._image.is_file()
            return old["result"] if same else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def forget(self) -> None:
        self._file.unlink(missing_ok=True)

    def keep(self, settings: dict, result: dict) -> None:
        self._file.write_text(json.dumps({"settings": settings, "result": result}),
                              encoding="utf-8")


class SheetWarper:
    """Writes the wanted part of each sheet, laid straight, to ``<out>/maps/<id>.jpg``."""

    def __init__(self, out: Path):
        self._out = Path(out)

    def warp(self, sheet: MapSheet) -> WarpedMap:
        """Nothing is redone while the settings and the scan are unchanged.

        `sheet.bounds` default to the box around the control points,
        `sheet.resolution` (metres per pixel) to that of the scan; the longer
        side never exceeds 6000 px.
        """
        name = f"maps/{sheet.id}.jpg"
        image = self._out / name
        try:
            stat = sheet.file.stat()
        except OSError as exc:
            raise LandError(f"map {sheet.id}: cannot read {sheet.file}: {exc}") from None
        # Through JSON, so that it compares equal to what is read back (tuples -> lists).
        settings = json.loads(json.dumps({
            "points": sheet.points, "meridian": sheet.meridian, "shift": sheet.shift,
            "bounds": sheet.bounds, "resolution": sheet.resolution,
            "scan": [sheet.file.name, stat.st_size, stat.st_mtime_ns]}))
        record = RenderRecord(image)
        result = record.recall(settings)
        cached = result is not None
        if not cached:
            image.parent.mkdir(parents=True, exist_ok=True)
            record.forget()                 # never vouch for a half-written image
            result = self._render(sheet, image)
            record.keep(settings, result)
        return WarpedMap(id=sheet.id, title=sheet.title, year=sheet.year, source=sheet.source,
                         note=sheet.note, file=name, bounds=tuple(result["bounds"]),
                         width=result["width"], height=result["height"],
                         residual_m=result["residual_m"], cached=cached)

    def _render(self, sheet: MapSheet, out: Path) -> dict:
        try:
            fit = Georeference(sheet.points, sheet.meridian, sheet.shift)
        except ValueError as exc:
            raise LandError(f"map {sheet.id}: {exc}") from None
        bounds = sheet.bounds or fit.box
        south, west, north, east = bounds
        if not (south < north and west < east):
            raise LandError(f"map {sheet.id}: bounds must be south, west, north, east")
        try:
            scan = _read(sheet.file)
        except (OSError, ValueError, SyntaxError) as exc:
            raise LandError(f"map {sheet.id}: cannot read {sheet.file}: {exc}") from None
        if not fit.touches(bounds, scan.shape[1], scan.shape[0]):
            raise LandError(f"map {sheet.id}: bounds {south:.5f}, {west:.5f}, {north:.5f},"
                            f" {east:.5f} do not touch the sheet")
        grid = MercatorGrid.cover(bounds, sheet.resolution or fit.metres_per_pixel)
        Image.fromarray(_resample(scan, fit, grid)).save(out, "JPEG", quality=_QUALITY)
        return {"bounds": list(bounds), "width": grid.cols, "height": grid.rows,
                "residual_m": round(fit.residual_m, 1)}
