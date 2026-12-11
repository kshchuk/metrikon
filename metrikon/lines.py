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

import json
import sqlite3
from pathlib import Path

import cv2
import numpy as np

from .db import DATA

LINES = DATA / "lines"
PAD = 6


def line_image_path(line_id: str) -> Path:
    return LINES / (line_id.replace("/", "__") + ".png")


def crop_line(conn: sqlite3.Connection, line_id: str, cache: dict | None = None) -> Path:
    """Cut one line out and return the path to its PNG (cached on disk)."""
    out = line_image_path(line_id)
    if out.exists():
        return out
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
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), crop)
    return out
