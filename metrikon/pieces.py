"""Several documents on one scan: carving a document out into a sheet of its own.

The archive keeps one orientation per sheet (sheet_orientation), but scans of
small papers such as receipts often hold several documents side by side, and
not always in the same position. Typical cases:
- the left receipt lies sideways (90°), and Kraken yields only vertical
  fragments from it;
- a receipt is tilted by ~8° and has a quarter of the lines of its neighbour.

The document is cut out of the sheet's upright image into a sheet of its own
within the same document, with its own orientation and segmentation (the
orientation stage on the worker picks up sheets without an orientation by
itself). A tilt of up to ±45° is corrected here, while cutting: Kraken detects
a 90° rotation on its own, but not an 8° one.

The area is remembered on the old sheet (sheet_flag 'carved'), and
segment.store_lines no longer puts lines there; otherwise the same text would
be read twice.
"""
from __future__ import annotations

import json
import sqlite3

import cv2
import numpy as np

from .db import DATA


def _carved(conn: sqlite3.Connection, sheet_id: str) -> list[dict]:
    r = conn.execute("SELECT value FROM sheet_flag WHERE sheet_id = ? AND kind = 'carved'",
                     (sheet_id,)).fetchone()
    return json.loads(r[0]) if r and r[0] else []


def carved_boxes(conn: sqlite3.Connection, sheet_id: str) -> list[list[int]]:
    """Areas [x, y, w, h] carved out of the sheet into separate sheets."""
    return [b["box"] for b in _carved(conn, sheet_id) if not b.get("copy")]


def in_boxes(baseline: list, boxes: list[list[int]]) -> bool:
    """Whether a line (by the midpoint of its baseline) lies in a carved area."""
    if not boxes:
        return False
    pts = np.array(baseline, float)
    x, y = pts.mean(0)
    return any(bx <= x < bx + bw and by <= y < by + bh for bx, by, bw, bh in boxes)


def _background(img: np.ndarray) -> np.ndarray:
    border = np.concatenate([img[:15].reshape(-1, 3), img[-15:].reshape(-1, 3),
                             img[:, :15].reshape(-1, 3), img[:, -15:].reshape(-1, 3)])
    return np.median(border, 0)


def skew(crop: np.ndarray, bg: np.ndarray) -> float:
    """Tilt of the paper in the area, degrees (−45…45), from the minimum-area rectangle."""
    m = (np.abs(crop.astype(int) - bg).sum(2) > 45).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    if n < 2:
        return 0.0
    k = 1 + int(np.argmax(st[1:, 4]))
    ys, xs = np.where(lab == k)
    (_, _), (w, h), ang = cv2.minAreaRect(np.column_stack([xs, ys]).astype(np.float32))
    if w < h:
        ang -= 90
    return float(((ang + 45) % 90) - 45)


def split_sheet(conn: sqlite3.Connection, sheet_id: str, box: list[int],
                deskew: bool = True, rotate: int = 0, keep: bool = False) -> dict:
    """Carve the area [x, y, w, h] of the sheet's upright image into a new sheet.

    `rotate` rotates the cut-out clockwise (90/180/270): stage 4 never assigns
    180° automatically. `keep` copies instead of cutting: for areas where two
    texts in different positions lie on top of each other (e.g. an upside-down
    printed form with an upright handwritten note written over it). The old
    sheet then stays as it was.
    """
    src = conn.execute(
        "SELECT s.document_id, s.ordinal, o.image_path FROM sheet s"
        "  JOIN sheet_orientation o ON o.sheet_id = s.id WHERE s.id = ?",
        (sheet_id,)).fetchone()
    if src is None:
        raise KeyError(f"{sheet_id}: no such sheet or it has no orientation")
    img = cv2.imread(str(DATA / src["image_path"]))
    bg = _background(img)
    x, y, w, h = box
    crop = img[max(0, y):y + h, max(0, x):x + w].copy()
    angle = skew(crop, bg) if deskew else 0.0
    if abs(angle) >= 2:
        # Rotate onto an enlarged canvas so the corners of the document are not cut off.
        ch, cw = crop.shape[:2]
        M = cv2.getRotationMatrix2D((cw / 2, ch / 2), angle, 1.0)
        c, s = abs(M[0, 0]), abs(M[0, 1])
        nw, nh = int(ch * s + cw * c), int(ch * c + cw * s)
        M[0, 2] += nw / 2 - cw / 2
        M[1, 2] += nh / 2 - ch / 2
        crop = cv2.warpAffine(crop, M, (nw, nh), borderValue=tuple(int(v) for v in bg))
    else:
        angle = 0.0
    if rotate:
        crop = cv2.rotate(crop, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                                 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[rotate])

    prior = _carved(conn, sheet_id)
    k = len(prior) + 1
    new_id = f"{sheet_id}-d{k}"
    rel = f"pages/{src['document_id']}/{sheet_id.split('/')[-1]}-d{k}.png"
    (DATA / rel).parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(DATA / rel), crop)
    ordinal = conn.execute("SELECT MAX(ordinal) FROM sheet WHERE document_id = ?",
                           (src["document_id"],)).fetchone()[0] + 1

    # Lines of the old sheet inside the area. If a human has already
    # transcribed any of them, do not delete: their text outweighs a new
    # segmentation.
    human = set()
    for tgt, payload in conn.execute(
            "SELECT target, payload FROM review_task WHERE kind = 'transcribe'"):
        human.add(tgt)
        for ln in (json.loads(payload).get("lines") or []):
            human.add(ln["line_id"])
    inside = [] if keep else [r["id"] for r in conn.execute(
        "SELECT id, baseline FROM seg_line WHERE sheet_id = ?", (sheet_id,))
        if in_boxes(json.loads(r["baseline"]), [box])]
    kept = [i for i in inside if i in human]
    if kept:
        raise RuntimeError(f"{sheet_id}: the area contains {len(kept)} lines with human"
                           f" transcriptions ({kept[:3]}…); refusing to carve")

    conn.execute("INSERT INTO sheet (id, document_id, ordinal, image_path, stitch_state)"
                 " VALUES (?, ?, ?, ?, 'single')",
                 (new_id, src["document_id"], ordinal, rel))
    # A copy (keep) is recorded too, so we know where the sheet came from,
    # but marked: store_lines only excludes real cut-outs.
    boxes = prior + [{"box": box, "sheet": new_id, "deskew": round(angle, 1),
                      "rotate": rotate, "copy": keep}]
    conn.execute(
        "INSERT OR REPLACE INTO sheet_flag (sheet_id, kind, value, source, note)"
        " VALUES (?, 'carved', ?, 'human', ?)",
        (sheet_id, json.dumps(boxes), "document carved into a separate sheet (metrikon split-sheet)"))
    # The cascade also removes the text of these lines: it was read sideways or askew.
    conn.executemany("DELETE FROM seg_line WHERE id = ?", [(i,) for i in inside])
    conn.commit()
    return {"sheet": new_id, "image": rel, "deskew": round(angle, 1),
            "removed_lines": len(inside)}
