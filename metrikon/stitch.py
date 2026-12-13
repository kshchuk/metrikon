"""Stage 1b: detecting multi-pass scans of one sheet.

Sheets larger than the scanner glass were captured in several overlapping
passes. A typical case: a register page whose page 0 (top) and page 1
(bottom) overlap in the middle rows of the table.

Without this stage the overlap is transcribed twice, entities are doubled, and
the bottom of the sheet enters the database as a separate document.

A danger typical of archival forms: paper with regular ruling and printed form
frames gives FALSE matches, because repeating lines lie on top of each other
equally well at any offset. So counting inliers is not enough: we also check
that the homography looks like a shift (not a squeeze or a rotation) and that
the overlap is partial rather than complete.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .db import DATA

WORK_WIDTH = 900          # working width for feature detection
MIN_INLIERS = 25
MIN_INLIER_RATIO = 0.30
# Share of the area above which an overlap is considered meaningful.
OVERLAP_MIN = 0.08
# Boundary between "continuation of the sheet" and "the same frame twice".
# There used to be TWO thresholds (0.85 and 0.90) with an uncovered gap
# between them, and pairs overlapping by 86-89% fell into "out of range" →
# distinct. Genuine overlaps backed by thousands of inliers were lost that
# way. Now there is a single threshold and no gaps.
DUPLICATE_OVERLAP = 0.90
# Agreement inside the overlap zone. Distinguishes the same sheet from another
# copy of the same printed form: the print matches in both cases, the
# handwritten fill-in only in the first one.
# Calibrated on cases checked by eye:
#   same sheet, 2 passes of a large register        → 0.81
#   same sheet (a printed summons)                  → 0.93
#   different spreads of one printed booklet form   → 0.66
# Three points are too few for a confident threshold, so between them there
# is an uncertainty band that goes to a human instead of being guessed.
AGREE_CONFIDENT = 0.75
AGREE_UNCERTAIN = 0.55


@dataclass
class PairResult:
    a: str
    b: str
    verdict: str              # overlap | duplicate | distinct | degenerate
    n_matches: int
    n_inliers: int
    inlier_ratio: float
    overlap_frac: float
    scale: float
    shear: float
    reason: str
    agreement: float = 0.0
    homography: list | None = None


def _load(path: Path) -> tuple[np.ndarray, float]:
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise FileNotFoundError(path)
    scale = WORK_WIDTH / img.shape[1]
    if scale < 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    else:
        scale = 1.0
    # Equalise contrast: the ink is faint, the paper yellow and uneven.
    img = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(img)
    return img, scale


def detect_and_match(ia: np.ndarray, ib: np.ndarray):
    """Keypoints and unambiguous matches. Separate so that they can be drawn."""
    sift = cv2.SIFT_create(nfeatures=4000)
    ka, da = sift.detectAndCompute(ia, None)
    kb, db = sift.detectAndCompute(ib, None)
    if da is None or db is None or len(ka) < 10 or len(kb) < 10:
        return ka or [], kb or [], []
    raw = cv2.BFMatcher().knnMatch(da, db, k=2)
    # Lowe's ratio test: filters out ambiguous matches, of which ruled paper
    # produces plenty.
    good = [m for m, n in (p for p in raw if len(p) == 2)
            if m.distance < 0.72 * n.distance]
    return ka, kb, good


def compare(path_a: Path, path_b: Path, viz_path: Path | None = None) -> PairResult:
    ia, _ = _load(path_a)
    ib, _ = _load(path_b)

    base = PairResult("", "", "distinct", 0, 0, 0.0, 0.0, 1.0, 0.0, "", 0.0)
    ka, kb, good = detect_and_match(ia, ib)
    if not good:
        base.reason = "too few features"
        if viz_path:
            draw_matches(ia, ib, ka, kb, [], None, viz_path)
        return base
    base.n_matches = len(good)
    if len(good) < MIN_INLIERS:
        base.reason = f"too few unambiguous matches ({len(good)})"
        if viz_path:
            draw_matches(ia, ib, ka, kb, good, None, viz_path)
        return base

    src = np.float32([ka[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None:
        base.reason = "no homography found"
        if viz_path:
            draw_matches(ia, ib, ka, kb, good, None, viz_path)
        return base

    if viz_path:
        draw_matches(ia, ib, ka, kb, good, mask, viz_path)

    n_in = int(mask.sum())
    ratio = n_in / len(good)
    base.n_inliers, base.inlier_ratio = n_in, round(ratio, 3)
    base.homography = H.tolist()

    # How close the transform is to a rigid shift.
    A = H[:2, :2]
    sx = float(np.linalg.norm(A[:, 0]))
    sy = float(np.linalg.norm(A[:, 1]))
    scale = (sx + sy) / 2
    shear = abs(float(np.dot(A[:, 0], A[:, 1]) / (sx * sy + 1e-9)))
    base.scale, base.shear = round(scale, 3), round(shear, 3)

    # Which share of B is covered by the projection of A.
    h, w = ia.shape
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    proj = cv2.perspectiveTransform(corners, H)
    hb, wb = ib.shape
    inter, _ = cv2.intersectConvexConvex(
        proj.reshape(-1, 2),
        np.float32([[0, 0], [wb, 0], [wb, hb], [0, hb]]),
    )
    overlap = float(inter) / float(wb * hb)
    base.overlap_frac = round(overlap, 3)

    if n_in < MIN_INLIERS or ratio < MIN_INLIER_RATIO:
        # The homography is not trusted, so neither is the overlap computed
        # from it. Otherwise the database fills with meaningless "102% coverage
        # from 8 inliers" that look like a finding but are an artefact.
        base.overlap_frac = 0.0
        base.homography = None
        base.reason = f"weak support (inliers={n_in}, ratio={ratio:.2f})"
        return base
    if not (0.80 < scale < 1.25) or shear > 0.25:
        base.verdict = "degenerate"
        base.reason = f"transform does not look like a shift (scale={scale:.2f}, shear={shear:.2f})"
        return base

    agree = _agreement(ia, ib, H)
    base.agreement = round(agree, 3)

    if overlap >= DUPLICATE_OVERLAP:
        kind, other = "duplicate", "the same sheet twice"
    elif overlap >= OVERLAP_MIN:
        kind, other = "overlap", "continuation of the same sheet"
    else:
        base.reason = f"overlap out of range ({overlap:.0%})"
        return base

    if agree >= AGREE_CONFIDENT:
        base.verdict = kind
        base.reason = f"coverage {overlap:.0%}, agreement {agree:.2f}: {other}"
    elif agree >= AGREE_UNCERTAIN:
        base.verdict = "uncertain"
        base.reason = (f"coverage {overlap:.0%}, agreement {agree:.2f}: between a form "
                       f"and the same sheet, a human decides")
    else:
        base.verdict = "same-template"
        base.reason = (f"coverage {overlap:.0%}, agreement only {agree:.2f}: "
                       f"the printed form matched, not the content")
    return base


def _agreement(ia: np.ndarray, ib: np.ndarray, H: np.ndarray) -> float:
    """How well the INK in the overlap zone matches after alignment.

    The printed frame of a form aligns in any case, so we look at the
    normalised correlation of dark pixels: the handwritten fill-in of two
    different copies of one form will not correlate.
    """
    hb, wb = ib.shape
    warped = cv2.warpPerspective(ia, H, (wb, hb), flags=cv2.INTER_LINEAR,
                                 borderValue=255)
    valid = cv2.warpPerspective(np.full(ia.shape, 255, np.uint8), H, (wb, hb),
                                flags=cv2.INTER_NEAREST, borderValue=0) > 0
    if valid.sum() < 0.02 * wb * hb:
        return 0.0

    a = warped[valid].astype(np.float32)
    b = ib[valid].astype(np.float32)
    # Ink = darker than the local background. We work with "amount of darkness".
    a = np.clip(np.percentile(a, 92) - a, 0, None)
    b = np.clip(np.percentile(b, 92) - b, 0, None)
    if a.std() < 1e-3 or b.std() < 1e-3:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def analyze_document(conn: sqlite3.Connection, doc_id: str) -> list[PairResult]:
    rows = conn.execute(
        "SELECT id, image_path FROM scan_pass WHERE document_id=? ORDER BY pdf_page",
        (doc_id,),
    ).fetchall()
    out: list[PairResult] = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            res = compare(DATA / rows[i]["image_path"], DATA / rows[j]["image_path"])
            res.a, res.b = rows[i]["id"], rows[j]["id"]
            out.append(res)
    return out


def pending_documents(conn: sqlite3.Connection) -> list:
    """Multi-page documents that have never been compared."""
    return conn.execute(
        "SELECT id, filename FROM document d WHERE n_pdf_pages > 1"
        " AND NOT EXISTS (SELECT 1 FROM stitch_pair p WHERE p.document_id = d.id)"
        " ORDER BY id").fetchall()


def scan_all(conn: sqlite3.Connection, progress=None, only_new: bool = False) -> dict:
    """Run every multi-page document (or, with ``only_new``, only those never
    compared before) and store the verdicts."""
    docs = pending_documents(conn) if only_new else conn.execute(
        "SELECT id, filename FROM document WHERE n_pdf_pages > 1 ORDER BY id"
    ).fetchall()
    counts: dict[str, int] = {}
    for k, doc in enumerate(docs):
        for res in analyze_document(conn, doc["id"]):
            conn.execute(
                "INSERT OR REPLACE INTO stitch_pair (document_id, pass_a, pass_b,"
                " verdict, n_matches, n_inliers, inlier_ratio, overlap_frac,"
                " agreement, scale, shear, homography, reason)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc["id"], res.a, res.b, res.verdict, res.n_matches, res.n_inliers,
                 res.inlier_ratio, res.overlap_frac, res.agreement, res.scale,
                 res.shear, json.dumps(res.homography) if res.homography else None,
                 res.reason),
            )
            counts[res.verdict] = counts.get(res.verdict, 0) + 1
        conn.commit()
        if progress:
            progress(k + 1, len(docs), doc["filename"])
    return counts


def draw_matches(ia: np.ndarray, ib: np.ndarray, ka, kb, good, mask,
                 out_path: Path) -> Path:
    """Draw the links between features: two scans side by side, lines between points.

    Green are inliers, i.e. matches that supported one common geometry. Red
    were rejected by RANSAC. For a person in the review queue this is far more
    informative than a number: a bundle of parallel green lines spread across
    the ruling of a form is obvious at a glance, and it is immediately clear
    that the form matched, not the content.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ha, wa = ia.shape
    hb, wb = ib.shape
    h = max(ha, hb)
    gap = 24
    canvas = np.full((h, wa + gap + wb, 3), 245, np.uint8)
    canvas[:ha, :wa] = cv2.cvtColor(ia, cv2.COLOR_GRAY2BGR)
    canvas[:hb, wa + gap:] = cv2.cvtColor(ib, cv2.COLOR_GRAY2BGR)
    # Dim the scans so that the lines read on top of the text.
    canvas = cv2.addWeighted(canvas, 0.55, np.full_like(canvas, 255), 0.45, 0)

    flags = (mask.ravel().astype(bool) if mask is not None
             else np.zeros(len(good), bool))
    order = sorted(range(len(good)), key=lambda i: flags[i])  # inliers on top
    for i in order:
        m = good[i]
        xa, ya = ka[m.queryIdx].pt
        xb, yb = kb[m.trainIdx].pt
        pa = (int(round(xa)), int(round(ya)))
        pb = (int(round(xb)) + wa + gap, int(round(yb)))
        if flags[i]:
            colour, thick = (60, 150, 60), 1
        else:
            colour, thick = (140, 140, 225), 1
        cv2.line(canvas, pa, pb, colour, thick, cv2.LINE_AA)
        cv2.circle(canvas, pa, 2, colour, -1, cv2.LINE_AA)
        cv2.circle(canvas, pb, 2, colour, -1, cv2.LINE_AA)

    # Numbers are not burnt into the pixels: OpenCV fonts cannot render
    # non-Latin scripts, and the captions belong in the HTML card where they work.
    cv2.imwrite(str(out_path), canvas)
    return out_path
