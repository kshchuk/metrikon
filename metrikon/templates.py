"""Stage 3: clustering printed forms by their grid.

The task: an archive may hold hundreds of receipts in separate PDFs, yet only
a dozen or so distinct printed forms among them. If a form is recognised once
and only the handwritten fields are taken from each copy, the receipts become
a clean table instead of OCR mush.

Why not compare all pairs directly: N pages give N²/2 pairs, and SIFT +
agreement costs ~140 ms per pair, so a few hundred thousand pairs take about
half a day. A faster detector does not save it either. So first a cheap global
descriptor to select candidates, and only then the expensive confirmation on
the selected ones.

The descriptor describes THE GRID ONLY: the long straight lines of the frame
and ruling. Handwritten fill-in produces no long straight lines, so two copies
of one form with different data have close descriptors, which is exactly what
we want. Pages without a grid (letters, free-form manuscripts) have no form at
all and are marked separately; otherwise they would be "similar" to each other
through their zeros.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import cv2
import numpy as np

from .db import DATA
from .restore import ink_mask, load_deskewed

WORK_W = 800
BINS = 96
MIN_RULE_PIXELS = 400      # below this we assume there is no grid


def _rules(ink: np.ndarray) -> tuple[list[float], list[float], int]:
    """Positions of long ruling lines, normalised to [0,1].

    Returns (centres of horizontals, centres of verticals, how many pixels of
    line structure were found).
    """
    h, w = ink.shape
    hor = cv2.morphologyEx(ink, cv2.MORPH_OPEN,
                           cv2.getStructuringElement(cv2.MORPH_RECT,
                                                     (max(w // 10, 30), 1)))
    ver = cv2.morphologyEx(ink, cv2.MORPH_OPEN,
                           cv2.getStructuringElement(cv2.MORPH_RECT,
                                                     (1, max(h // 10, 30))))
    total = int(hor.sum() // 255 + ver.sum() // 255)

    def centres(mask: np.ndarray, axis: int, span: int) -> list[float]:
        # Each line is a separate component; we take its centre, not its
        # strength, because different copies of a form have lines IN THE SAME
        # places, but with different stroke width and different fill-in.
        n, lab, st, cent = cv2.connectedComponentsWithStats(mask, 8)
        out = []
        for i in range(1, n):
            length = st[i, cv2.CC_STAT_WIDTH if axis == 0 else cv2.CC_STAT_HEIGHT]
            if length < span * 0.5:
                continue
            out.append(float(cent[i][1 - axis]) / (mask.shape[1 - axis] - 1))
        return out

    return (centres(hor, 0, max(w // 10, 30)),
            centres(ver, 1, max(h // 10, 30)),
            total)


def _ink(path: Path) -> np.ndarray | None:
    res = load_deskewed(path, WORK_W)
    if res is None:
        return None
    img, _ = res
    return ink_mask(img)


def descriptor(path: Path) -> tuple[np.ndarray, bool]:
    """(grid descriptor, whether there is a grid at all)."""
    ink = _ink(path)
    if ink is None:
        return np.zeros(2 * BINS + 1, np.float32), False

    rows, cols, total = _rules(ink)
    has_grid = total >= MIN_RULE_PIXELS and (len(rows) + len(cols)) >= 4

    def hist(pos: list[float]) -> np.ndarray:
        v = np.zeros(BINS, np.float32)
        if not pos:
            return v
        # Smear each line onto neighbouring bins: the same form scanned twice
        # shifts by 1-2 bins.
        for x in pos:
            b = min(int(x * BINS), BINS - 1)
            for d, wt in ((0, 1.0), (1, 0.5), (-1, 0.5)):
                j = b + d
                if 0 <= j < BINS:
                    v[j] += wt
        n = np.linalg.norm(v)
        return v / n if n > 1e-6 else v

    aspect = np.float32([min(ink.shape[0] / ink.shape[1],
                             ink.shape[1] / ink.shape[0])])
    d = np.concatenate([hist(rows), hist(cols), aspect])
    n = np.linalg.norm(d)
    return (d / n if n > 1e-6 else d), bool(has_grid)


def build(conn: sqlite3.Connection, progress=None) -> dict:
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_template_desc (
        sheet_id TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        has_grid INTEGER NOT NULL,
        vec      BLOB NOT NULL)""")
    rows = conn.execute("SELECT id, image_path FROM sheet ORDER BY id").fetchall()
    n_grid = 0
    for k, r in enumerate(rows):
        d, has = descriptor(DATA / r["image_path"])
        conn.execute(
            "INSERT OR REPLACE INTO sheet_template_desc (sheet_id, has_grid, vec)"
            " VALUES (?,?,?)", (r["id"], int(has), d.astype(np.float32).tobytes())
        )
        n_grid += int(has)
        if progress and (k + 1) % 100 == 0:
            progress(k + 1, len(rows))
    conn.commit()
    return {"sheets": len(rows), "with_grid": n_grid}


def candidates(conn: sqlite3.Connection, threshold: float = 0.90,
               top_k: int = 12) -> list[tuple[str, str, float]]:
    """Candidate pairs for one form. Only pages with a grid are compared."""
    rows = conn.execute(
        "SELECT sheet_id, vec FROM sheet_template_desc WHERE has_grid=1 ORDER BY sheet_id"
    ).fetchall()
    if len(rows) < 2:
        return []
    ids = [r["sheet_id"] for r in rows]
    M = np.stack([np.frombuffer(r["vec"], np.float32) for r in rows])
    S = M @ M.T
    np.fill_diagonal(S, -1.0)

    out: list[tuple[str, str, float]] = []
    for i in range(len(ids)):
        order = np.argsort(-S[i])[:top_k]
        for j in order:
            if j <= i or S[i, j] < threshold:
                continue
            out.append((ids[i], ids[int(j)], float(S[i, int(j)])))
    return sorted(out, key=lambda x: -x[2])


def verify(conn: sqlite3.Connection, threshold: float = 0.55,
           progress=None) -> dict:
    """Confirm candidates with the expensive check and build form clusters.

    The check is the same as for stitching: two copies of one form give many
    inliers (the print matches) and LOW ink agreement (the fill-in does not).
    This is exactly the combination that stitch.compare() calls
    'same-template'.
    """
    from .stitch import compare

    conn.execute("""CREATE TABLE IF NOT EXISTS template_pair (
        sheet_a TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
        sheet_b TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
        cos       REAL NOT NULL,
        verdict   TEXT NOT NULL,
        n_inliers INTEGER, agreement REAL, overlap_frac REAL,
        PRIMARY KEY (sheet_a, sheet_b))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_template (
        sheet_id    TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        template_id TEXT NOT NULL)""")

    cands = candidates(conn, threshold=threshold, top_k=15)
    paths = {r["id"]: r["image_path"] for r in
             conn.execute("SELECT id, image_path FROM sheet")}

    accepted: list[tuple[str, str]] = []
    counts: dict[str, int] = {}
    for k, (a, b, cos) in enumerate(cands):
        try:
            res = compare(DATA / paths[a], DATA / paths[b])
        except Exception:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO template_pair (sheet_a, sheet_b, cos,"
            " verdict, n_inliers, agreement, overlap_frac) VALUES (?,?,?,?,?,?,?)",
            (a, b, cos, res.verdict, res.n_inliers, res.agreement,
             res.overlap_frac))
        counts[res.verdict] = counts.get(res.verdict, 0) + 1
        # 'duplicate'/'overlap' between DIFFERENT documents also means a shared
        # form: the sheets are physically different, so high agreement is the
        # print matching.
        if res.verdict in ("same-template", "uncertain", "duplicate", "overlap"):
            accepted.append((a, b))
        # Commit often: a long transaction holds the single WAL writer slot,
        # and meanwhile the web queue cannot even lock a card.
        if (k + 1) % 20 == 0:
            conn.commit()
        if progress and (k + 1) % 250 == 0:
            progress(k + 1, len(cands))
    conn.commit()

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in accepted:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    groups: dict[str, list[str]] = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    groups = {k: v for k, v in groups.items() if len(v) > 1}

    conn.execute("DELETE FROM sheet_template")
    for i, (_, members) in enumerate(sorted(groups.items(),
                                            key=lambda kv: -len(kv[1]))):
        tid = f"T{i:03d}"
        for m in members:
            conn.execute("INSERT OR REPLACE INTO sheet_template"
                         " (sheet_id, template_id) VALUES (?,?)", (m, tid))
    conn.commit()
    return {"candidates": len(cands), "accepted": len(accepted),
            "clusters": len(groups),
            "sheets_clustered": sum(len(v) for v in groups.values()),
            "verdicts": counts}
