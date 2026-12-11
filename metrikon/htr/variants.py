"""Line image variants: the same idea as the engine pool, but on the image side.

"Engine pool × image-variant pool": the engines alone are only half of it.
Low-resolution scans with lossy MRC compression are a ceiling everything else
hits, and rescanning is often not an option.

Deliberately only classical interpolation, no neural super-resolution: SR can
invent letters, and an SR pass must never be trusted on its own for dates and
sums. Interpolation cannot add what is not on the sheet — it only gives the
engine bigger letters. For Tesseract this usually matters: it is sensitive to
line height and on small text simply stays silent.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import cv2

from ..db import DATA

CACHE = DATA / "htr" / "variants"

# Name → (scale factor, sharpening). Sharpening is unsharp masking: it
# emphasises stroke edges that MRC compression has blurred.
VARIANTS: dict[str, tuple[float, bool]] = {
    "raw":      (1.0, False),
    "x2":       (2.0, False),
    "x2-sharp": (2.0, True),
    "x3":       (3.0, False),
}


def _sharpen(img):
    blur = cv2.GaussianBlur(img, (0, 0), 1.2)
    return cv2.addWeighted(img, 1.6, blur, -0.6, 0)


def make(src: Path, variant: str) -> Path:
    """Path to the variant. 'raw' returns the original without copying."""
    if variant == "raw":
        return src
    scale, sharp = VARIANTS[variant]
    # Name from a hash of the path: lines live in a flat directory and the
    # names are long.
    key = hashlib.sha1(str(src).encode()).hexdigest()[:16]
    out = CACHE / variant / f"{key}.png"
    if out.exists():
        return out
    img = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(src)
    # INTER_LANCZOS4 is the sharpest of the classical ones; INTER_CUBIC blurs more.
    img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
    if sharp:
        img = _sharpen(img)
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), img)
    return out
