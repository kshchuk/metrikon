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
from collections.abc import Collection
from pathlib import Path

import cv2
import numpy as np

from .db import DATA
from .segment import drop_raw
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


def _marks(values: Collection) -> str:
    return ",".join("?" * len(values))


class StitchedSheets:
    """The sheets glued from several passes.

    Everything read on a sheet hangs on its row with ON DELETE CASCADE, so a sheet is written
    only when its passes changed. Callers ask :meth:`holding` first.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def holding(self, passes: Collection[str], exactly: bool = False) -> sqlite3.Row | None:
        """The stitched sheet these passes are on already, if its image is still there.
        ``exactly``: no other passes on it, apart from duplicates folded into it."""
        for r in self.conn.execute(
                "SELECT s.id, s.image_path, s.stitch_state,"
                f"      SUM(p.scan_pass_id IN ({_marks(passes)})) AS n_here,"
                f"      SUM(p.scan_pass_id NOT IN ({_marks(passes)}) AND d.pass_id IS NULL)"
                "         AS n_other"
                "  FROM sheet s JOIN sheet_pass p ON p.sheet_id = s.id"
                "  LEFT JOIN duplicate_pass d ON d.pass_id = p.scan_pass_id"
                " WHERE s.stitch_state <> 'single' GROUP BY s.id", (*passes, *passes)):
            if (r["n_here"] == len(passes) and not (exactly and r["n_other"])
                    and r["image_path"] and (DATA / r["image_path"]).exists()):
                return r
        return None

    def whole(self, passes: Collection[str]) -> list[sqlite3.Row]:
        """These passes and all others that share a sheet with them, in reading order. Without
        the others a pass would end up on two sheets or on none."""
        return self.conn.execute(
            "SELECT sp.id, sp.document_id, sp.pdf_page, sp.image_path,"
            "       d.pass_id IS NOT NULL AS duplicate"
            "  FROM scan_pass sp LEFT JOIN duplicate_pass d ON d.pass_id = sp.id"
            f" WHERE sp.id IN ({_marks(passes)}) OR sp.id IN ("
            "    SELECT b.scan_pass_id FROM sheet_pass a JOIN sheet_pass b USING (sheet_id)"
            f"    WHERE a.scan_pass_id IN ({_marks(passes)}))"
            " ORDER BY sp.document_id, sp.pdf_page", (*passes, *passes)).fetchall()

    def write(self, passes: list[sqlite3.Row], image: np.ndarray, prefix: str,
              state: str) -> str:
        """Store the glued image of these passes as one sheet in the place of the first one.
        What was read on the sheets it replaces goes with them: it belongs to other images."""
        doc, page = passes[0]["document_id"], passes[0]["pdf_page"]
        sheet_id = f"{doc}/{prefix}{page:03d}"
        rel = f"sheets/{sheet_id.replace('/', '__')}.png"
        (DATA / rel).parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(DATA / rel), image, [cv2.IMWRITE_PNG_COMPRESSION, 6]):
            raise OSError(f"could not write {rel}")
        drop_raw(sheet_id)

        ids = [r["id"] for r in passes]
        self.conn.execute(
            "DELETE FROM sheet WHERE id = ? OR ("
            f"   id IN (SELECT sheet_id FROM sheet_pass WHERE scan_pass_id IN ({_marks(ids)}))"
            "    AND (stitch_state = 'single' OR NOT EXISTS ("
            "       SELECT 1 FROM sheet_pass p WHERE p.sheet_id = sheet.id"
            f"         AND p.scan_pass_id NOT IN ({_marks(ids)}))))", (sheet_id, *ids, *ids))
        self.conn.execute(
            "INSERT INTO sheet (id, document_id, ordinal, image_path, stitch_state)"
            " VALUES (?,?,?,?,?)", (sheet_id, doc, page, rel, state))
        self.conn.executemany("INSERT INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?,?)",
                              [(sheet_id, i) for i in ids])
        return sheet_id


def apply_all(conn: sqlite3.Connection, progress=None) -> dict:
    """Stitch all confident groups and rewrite the sheet table."""
    groups = _groups(conn)
    sheets = StitchedSheets(conn)
    stats = {"sheets": 0, "passes_merged": 0, "failed": []}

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
    for k, (_, group) in enumerate(items):
        if sheets.holding(group, exactly=True):
            stats["unchanged"] += 1
            continue
        rows = conn.execute(
            "SELECT id, document_id, image_path, pdf_page FROM scan_pass WHERE id IN "
            f"({_marks(group)}) ORDER BY pdf_page", group
        ).fetchall()
        merged = assemble([DATA / r["image_path"] for r in rows])
        if merged is None:
            stats["failed"].append(group)
            continue
        sheet_id = sheets.write(rows, merged, "s", "confirmed")
        stats["sheets"] += 1
        stats["passes_merged"] += len(rows)
        conn.commit()
        if progress:
            progress(k + 1, len(items), sheet_id)
    return stats
