"""Images of single lines: the common input for every recognition engine.

A line is cut from the UPRIGHT sheet image (sheet_orientation.image_path)
along its Kraken boundary. Everything outside the boundary is filled with the
colour of the paper, not with white: on yellowed paper a white rectangle
around the line becomes a "stroke" of its own for models that react to sharp
changes in brightness.

Only lines that are actually needed (a ground-truth sample, an engine run on
one class) are cached. We do not write every line of the archive to disk.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import cv2
import numpy as np

from .db import DATA

LINES = DATA / "lines"
PAD = 6
SHADE = 16              # of 255: below this two pixels count as the same


def line_image_path(line_id: str) -> Path:
    return LINES / (line_id.replace("/", "__") + ".png")


def line_box(boundary: str) -> list[int] | None:
    """Where a line lies on the upright sheet image: [x, y, width, height]. None for a line
    whose outline Kraken could not draw."""
    outline = json.loads(boundary)
    return [int(v) for v in cv2.boundingRect(np.array(outline, np.int32))] if outline else None


def same_picture(a: np.ndarray | None, b: np.ndarray | None) -> bool:
    """Whether two cut-outs show the same line. Another computer may decode a JPEG page a shade
    differently; another line differs by its ink."""
    return (a is not None and b is not None and a.shape == b.shape
            and int(cv2.absdiff(a, b).max()) <= SHADE)


def cut_line(conn: sqlite3.Connection, line_id: str, cache: dict | None = None) -> np.ndarray:
    """Cut one line out of its sheet, as it lies there now."""
    row = conn.execute(
        "SELECT l.sheet_id, l.boundary, o.image_path FROM seg_line l"
        "  JOIN sheet_orientation o ON o.sheet_id = l.sheet_id WHERE l.id = ?",
        (line_id,)).fetchone()
    if row is None:
        raise KeyError(line_id)
    key = row["image_path"]
    img = cache.get(key) if cache is not None else None
    if img is None:
        img = cv2.imread(str(DATA / key), cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(DATA / key)
        if cache is not None:
            cache.clear()               # keep only one sheet in memory
            cache[key] = img
    poly = np.array(json.loads(row["boundary"]), np.int32)
    x, y, w, h = cv2.boundingRect(poly)
    x0, y0 = max(0, x - PAD), max(0, y - PAD)
    x1, y1 = min(img.shape[1], x + w + PAD), min(img.shape[0], y + h + PAD)
    crop = img[y0:y1, x0:x1].copy()
    mask = np.zeros(crop.shape[:2], np.uint8)
    cv2.fillPoly(mask, [poly - [x0, y0]], 255)
    mask = cv2.dilate(mask, np.ones((PAD, PAD), np.uint8))
    # Background = median paper colour inside the line itself.
    paper = np.median(crop[mask > 0].reshape(-1, 3), axis=0) if (mask > 0).any() \
        else np.array([255, 255, 255])
    crop[mask == 0] = paper.astype(np.uint8)
    return crop


def crop_line(conn: sqlite3.Connection, line_id: str, cache: dict | None = None) -> Path:
    """Path to the PNG of a line (cached on disk).

    After a sheet is segmented anew an id can belong to another line. Then the line gets a file
    of its own, and the old one stays: cards show it, ground truth is trained on it, and engines
    keep what they read under its name.
    """
    crop = cut_line(conn, line_id, cache)
    out = line_image_path(line_id)
    if out.exists() and not same_picture(cv2.imread(str(out), cv2.IMREAD_COLOR), crop):
        out = out.with_name(f"{out.stem}__{hashlib.sha256(crop.tobytes()).hexdigest()[:12]}.png")
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), crop)
    return out
