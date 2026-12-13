"""Stage 1b, application: stitching passes into one logical sheet.

Detection (stitch.py) said which passes belong to one sheet. Here they are
actually glued into one image, on which segmentation and HTR then work.

Two subtleties where it is easy to go wrong:

1. The homographies from the detection stage were computed on copies scaled
   down to 900 px. They can be scaled back, but precision is lost exactly
   where it is needed most: at the seams. Multi-pass groups are few, so we
   recompute them at full resolution.

2. Overlapping areas must not be blended by simple averaging: scan edges carry
   the shadow of the glass and the dark frame of the background, and they
   would show through as a stripe along the seam. A pixel's weight is its
   distance to the border of its valid area, so the edge of each pass has
   almost no influence.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from .db import DATA
from .stitch import detect_and_match

MIN_INLIERS_FULL = 20


def _groups(conn: sqlite3.Connection, verdicts=("overlap",)) -> dict[str, list[list[str]]]:
    """Connected components of passes that were recognised as one sheet."""
    qs = ",".join("?" * len(verdicts))
    # The operator's decision overrides automation in both directions: a pair
    # that a human called different sheets is not glued even if detection now
    # says otherwise. Without this check a re-run would silently override
    # human decisions.
    has_human = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='human_pair'"
    ).fetchone() is not None
    extra = ""
    if has_human:
        extra = (" AND NOT EXISTS (SELECT 1 FROM human_pair h"
                 "   WHERE h.pass_a = stitch_pair.pass_a"
                 "     AND h.pass_b = stitch_pair.pass_b"
                 "     AND h.verdict = 'different')")
    rows = conn.execute(
        f"SELECT document_id, pass_a, pass_b FROM stitch_pair"
        f" WHERE verdict IN ({qs}){extra}", verdicts
    ).fetchall()

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    docs: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        union(r["pass_a"], r["pass_b"])
        docs[r["document_id"]].update((r["pass_a"], r["pass_b"]))

    out: dict[str, list[list[str]]] = {}
    for doc, members in docs.items():
        buckets: dict[str, list[str]] = defaultdict(list)
        for m in members:
            buckets[find(m)].append(m)
        out[doc] = [sorted(v) for v in buckets.values() if len(v) > 1]
    return out


def _homography_full(pa: Path, pb: Path) -> tuple[np.ndarray | None, int]:
    """H that maps full-size A into the coordinate system of full-size B."""
    ia = cv2.imread(str(pa), cv2.IMREAD_GRAYSCALE)
    ib = cv2.imread(str(pb), cv2.IMREAD_GRAYSCALE)
    if ia is None or ib is None:
        return None, 0
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    ka, kb, good = detect_and_match(clahe.apply(ia), clahe.apply(ib))
    if len(good) < MIN_INLIERS_FULL:
        return None, len(good)
    src = np.float32([ka[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if H is None or mask is None or int(mask.sum()) < MIN_INLIERS_FULL:
        return None, int(mask.sum()) if mask is not None else 0
    return H, int(mask.sum())


def _weight(valid: np.ndarray) -> np.ndarray:
    """Weight = distance to the border of the valid area, so the seam does not show.

    Outside the valid area the weight must be EXACTLY zero. If even 1e-3 is
    added there "against division by zero", uncovered corners of the canvas
    become "covered" by the black background of warpPerspective, and the sheet
    grows black rectangles. The epsilon is added only inside.
    """
    d = cv2.distanceTransform(valid.astype(np.uint8), cv2.DIST_L2, 3)
    return np.where(valid, d.astype(np.float32) + 1e-3, 0.0).astype(np.float32)


def assemble(paths: list[Path]) -> np.ndarray | None:
    """Stitch passes into one image. The first one is the reference."""
    imgs = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
    if any(i is None for i in imgs):
        return None

    # Homographies of every pass into the frame of the reference (zeroth) one.
    Hs: list[np.ndarray | None] = [np.eye(3, dtype=np.float64)]
    for k in range(1, len(paths)):
        H, _ = _homography_full(paths[k], paths[0])
        Hs.append(H)
    if all(h is None for h in Hs[1:]):
        return None

    corners = []
    for img, H in zip(imgs, Hs):
        if H is None:
            continue
        h, w = img.shape[:2]
        c = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
        corners.append(cv2.perspectiveTransform(c, H).reshape(-1, 2))
    allc = np.vstack(corners)
    x0, y0 = np.floor(allc.min(axis=0)).astype(int)
    x1, y1 = np.ceil(allc.max(axis=0)).astype(int)
    W, Hh = int(x1 - x0), int(y1 - y0)
    if W <= 0 or Hh <= 0 or W * Hh > 80_000_000:
        return None

    shift = np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], dtype=np.float64)
    acc = np.zeros((Hh, W, 3), np.float32)
    wsum = np.zeros((Hh, W), np.float32)

    for img, H in zip(imgs, Hs):
        if H is None:
            continue
        M = shift @ H
        warped = cv2.warpPerspective(img, M, (W, Hh), flags=cv2.INTER_LANCZOS4,
                                     borderValue=(0, 0, 0))
        ones = np.full(img.shape[:2], 255, np.uint8)
        valid = cv2.warpPerspective(ones, M, (W, Hh),
                                    flags=cv2.INTER_NEAREST, borderValue=0) > 0
        wt = _weight(valid)
        acc += warped.astype(np.float32) * wt[..., None]
        wsum += wt

    covered = wsum > 1e-6
    out = np.full((Hh, W, 3), 255, np.uint8)
    blended = np.zeros_like(acc)
    np.divide(acc, wsum[..., None], out=blended, where=covered[..., None])
    out[covered] = np.clip(blended[covered], 0, 255).astype(np.uint8)
    return out


def apply_all(conn: sqlite3.Connection, progress=None) -> dict:
    """Stitch all confident groups and rewrite the sheet table."""
    groups = _groups(conn)
    stats = {"sheets": 0, "passes_merged": 0, "failed": []}
    out_dir = DATA / "sheets"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Sheets assembled by an operator decision are not rebuilt by automation:
    # otherwise a re-run would replace the 'manual' state with 'confirmed'
    # and lose the trace that a human decided it.
    human_passes = {r[0] for r in conn.execute(
        "SELECT p.scan_pass_id FROM sheet_pass p JOIN sheet s ON s.id = p.sheet_id"
        " WHERE s.stitch_state IN ('manual','manual-stacked')")}

    items = [(doc, g) for doc, gs in groups.items() for g in gs
             if not (set(g) & human_passes)]
    stats["skipped_human"] = sum(
        1 for doc, gs in groups.items() for g in gs if set(g) & human_passes)
    stats["unchanged"] = 0
    for k, (doc, group) in enumerate(items):
        rows = conn.execute(
            "SELECT id, image_path, pdf_page FROM scan_pass WHERE id IN "
            f"({','.join('?' * len(group))}) ORDER BY pdf_page", group
        ).fetchall()
        # Already assembled from exactly these passes: leave it alone. Rebuilding
        # it would REPLACE the sheet row, and ON DELETE CASCADE would wipe its
        # segmentation, transcriptions and facts on every re-run.
        existing = f"{doc}/s{rows[0]['pdf_page']:03d}" if rows else None
        if existing:
            have = {r[0] for r in conn.execute(
                "SELECT scan_pass_id FROM sheet_pass WHERE sheet_id = ?", (existing,))}
            img = conn.execute("SELECT image_path FROM sheet WHERE id = ?",
                               (existing,)).fetchone()
            if have == set(group) and img and img[0] and (DATA / img[0]).exists():
                stats["unchanged"] += 1
                continue
        paths = [DATA / r["image_path"] for r in rows]
        merged = assemble(paths)
        if merged is None:
            stats["failed"].append(group)
            continue

        ordinal = rows[0]["pdf_page"]
        sheet_id = f"{doc}/s{ordinal:03d}"
        rel = f"sheets/{sheet_id.replace('/', '__')}.png"
        cv2.imwrite(str(DATA / rel), merged,
                    [cv2.IMWRITE_PNG_COMPRESSION, 6])

        # The old single sheets of these passes are no longer needed; a stitched
        # sheet with a different set of passes (the stitching changed) is
        # rebuilt from scratch: what was read on the old image does not apply.
        conn.execute(
            f"DELETE FROM sheet WHERE id IN ({','.join('?' * len(group))})", group
        )
        conn.execute("DELETE FROM sheet WHERE id = ?", (sheet_id,))
        conn.execute(
            "INSERT INTO sheet (id, document_id, ordinal, image_path,"
            " stitch_state) VALUES (?,?,?,?,'confirmed')",
            (sheet_id, doc, ordinal, rel),
        )
        for r in rows:
            conn.execute(
                "INSERT OR REPLACE INTO sheet_pass (sheet_id, scan_pass_id)"
                " VALUES (?,?)", (sheet_id, r["id"])
            )
        stats["sheets"] += 1
        stats["passes_merged"] += len(rows)
        conn.commit()
        if progress:
            progress(k + 1, len(items), sheet_id)
    return stats
