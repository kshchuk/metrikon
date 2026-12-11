"""Stage 1: image restoration. For now: skew estimation and correction.

Skew is not cosmetic here. Detecting the printed grid of a form looks for long
straight lines; on a scan skewed by just 2°, a horizontal line 800 px long
drifts vertically by ~28 px and gets broken by any morphology with a short
kernel. Without deskewing the grid is not found at all.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def ink_mask(img: np.ndarray) -> np.ndarray:
    """Binary ink mask: darker than the local background."""
    bg = cv2.morphologyEx(img, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    ink = cv2.subtract(bg, img)
    return cv2.threshold(ink, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]


def skew_angle(ink: np.ndarray, limit: float = 6.0, step: float = 0.25) -> float:
    """Skew angle in degrees via the maximum variance of the projection profile.

    When text lines and ruling lines are horizontal, row sums give sharp peaks
    and troughs, i.e. maximum variance. The method is more robust than Hough on
    manuscripts, which may have no straight lines at all.
    """
    h, w = ink.shape
    small = cv2.resize(ink, (min(w, 700), min(h, 700) * h // h),
                       interpolation=cv2.INTER_AREA) if w > 700 else ink
    best_angle, best_score = 0.0, -1.0
    cy, cx = small.shape[0] / 2, small.shape[1] / 2
    angles = np.arange(-limit, limit + step, step)
    for a in angles:
        M = cv2.getRotationMatrix2D((cx, cy), float(a), 1.0)
        rot = cv2.warpAffine(small, M, (small.shape[1], small.shape[0]),
                             flags=cv2.INTER_NEAREST, borderValue=0)
        prof = rot.sum(axis=1, dtype=np.float64)
        score = float(np.var(np.diff(prof)))
        if score > best_score:
            best_score, best_angle = score, float(a)
    return best_angle


def deskew(img: np.ndarray, angle: float | None = None) -> tuple[np.ndarray, float]:
    """Return (deskewed image, applied angle)."""
    if angle is None:
        angle = skew_angle(ink_mask(img))
    if abs(angle) < 0.15:
        return img, 0.0
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    border = 255 if img.ndim == 2 else (255, 255, 255)
    out = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LANCZOS4,
                         borderMode=cv2.BORDER_CONSTANT, borderValue=border)
    return out, angle


def load_deskewed(path: Path, work_w: int = 800) -> tuple[np.ndarray, float] | None:
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    if img.shape[1] != work_w:
        s = work_w / img.shape[1]
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return deskew(img)
