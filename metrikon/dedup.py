"""Applying duplicates: the same sheet scanned twice.

Detection (stitch.py) produces the verdict 'duplicate', but assemble groups
only 'overlap'. Without this stage duplicates would stay as two separate
sheets and be transcribed twice, doubling entities in the knowledge base.

A duplicate is not deleted. Its pass stays in the database and is attached to
the sheet we keep, and duplicate_pass records whose duplicate it is and why.
Only the repeated transcription is lost, not the scan.

What people answer on duplicate and stitching cards gets here through
human_pair (`metrikon apply`) and wins over the numbers.

The threshold for automatic application is higher than for overlaps (0.90 vs
0.75): identical printed forms with different fill-in (e.g. payment booklets)
have reached an agreement of 0.66–0.78, and the disputed pairs lie exactly on
the 0.75–0.78 boundary.
"""
from __future__ import annotations

import json
import sqlite3

import cv2

from .db import DATA

AUTO_AGREE = 0.90
REVIEW_AGREE = 0.75


def _sharpness(path) -> float:
    g = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    return float(cv2.Laplacian(g, cv2.CV_64F).var()) if g is not None else 0.0


def pending(conn: sqlite3.Connection) -> list[dict]:
    """Duplicates that still lie as two different sheets. Cheap: no image is opened."""
    rows = conn.execute("""
        SELECT p.document_id, p.pass_a, p.pass_b, p.agreement, p.overlap_frac,
               d.filename, d.folder,
               sha.id AS sheet_a, sha.stitch_state AS st_a,
               shb.id AS sheet_b, shb.stitch_state AS st_b,
               sa.image_path AS img_a, sb.image_path AS img_b,
               (SELECT verdict FROM human_pair h
                 WHERE h.pass_a = p.pass_a AND h.pass_b = p.pass_b) AS human
          FROM stitch_pair p
          JOIN document d ON d.id = p.document_id
          JOIN scan_pass sa ON sa.id = p.pass_a
          JOIN scan_pass sb ON sb.id = p.pass_b
          JOIN sheet_pass spa ON spa.scan_pass_id = p.pass_a
          JOIN sheet sha ON sha.id = spa.sheet_id
          JOIN sheet_pass spb ON spb.scan_pass_id = p.pass_b
          JOIN sheet shb ON shb.id = spb.sheet_id
         WHERE sha.id <> shb.id
           -- Nor do two pages called different meet on one sheet through a third scan.
           AND NOT EXISTS (
               SELECT 1 FROM human_pair h
                 JOIN sheet_pass x ON x.scan_pass_id = h.pass_a
                 JOIN sheet_pass y ON y.scan_pass_id = h.pass_b
                WHERE h.verdict = 'different'
                  AND (x.sheet_id = sha.id AND y.sheet_id = shb.id
                       OR x.sheet_id = shb.id AND y.sheet_id = sha.id))
           AND (human = 'duplicate' AND 'single' IN (sha.stitch_state, shb.stitch_state)
                OR p.verdict IN ('duplicate', 'uncertain') AND p.overlap_frac >= 0.90
                   AND sha.stitch_state = 'single' AND shb.stitch_state = 'single')
    """).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d["human"] == "duplicate" or (d["agreement"] or 0) >= AUTO_AGREE:
            d["action"] = "auto"
        elif (d["agreement"] or 0) >= REVIEW_AGREE:
            d["action"] = "review"
        else:
            continue
        out.append(d)
    return out


def apply(conn: sqlite3.Connection, dry_run: bool = False) -> dict:
    conn.execute("""CREATE TABLE IF NOT EXISTS duplicate_pass (
        pass_id    TEXT PRIMARY KEY REFERENCES scan_pass(id) ON DELETE CASCADE,
        of_pass    TEXT NOT NULL REFERENCES scan_pass(id) ON DELETE CASCADE,
        agreement  REAL, reason TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))""")
    items = pending(conn)
    stats = {"auto": 0, "review": 0, "items": []}
    folded: set[str] = set()
    for d in items:
        if {d["sheet_a"], d["sheet_b"]} & folded:
            continue                  # three scans of one sheet: its other pair did it
        if d["st_a"] == d["st_b"]:
            keep_a = _sharpness(DATA / d["img_a"]) >= _sharpness(DATA / d["img_b"])
        else:
            keep_a = d["st_b"] == "single"      # the other one is stitched and holds more
        keep_sheet, drop_sheet = (d["sheet_a"], d["sheet_b"]) if keep_a else (d["sheet_b"], d["sheet_a"])
        keep_pass, drop_pass = (d["pass_a"], d["pass_b"]) if keep_a else (d["pass_b"], d["pass_a"])
        d.update(keep_sheet=keep_sheet, drop_sheet=drop_sheet,
                 keep_pass=keep_pass, drop_pass=drop_pass)
        stats["items"].append(d)
        if d["action"] != "auto":
            stats["review"] += 1
            continue
        stats["auto"] += 1
        folded.add(drop_sheet)
        if dry_run:
            continue
        # Together with duplicates folded into it earlier.
        conn.execute("UPDATE OR IGNORE sheet_pass SET sheet_id = ? WHERE sheet_id = ?",
                     (keep_sheet, drop_sheet))
        conn.execute("DELETE FROM sheet WHERE id = ?", (drop_sheet,))
        conn.execute(
            "INSERT OR REPLACE INTO duplicate_pass (pass_id, of_pass, agreement, reason)"
            " VALUES (?,?,?,?)",
            (drop_pass, keep_pass, d["agreement"],
             "reviewer" if d["human"] == "duplicate" else
             f"agreement {d['agreement']:.2f} >= {AUTO_AGREE}; kept the sharper pass"))
    if not dry_run:
        conn.commit()
    return stats


def build_tasks(conn: sqlite3.Connection) -> int:
    """Cards for borderline duplicates: the same sheet or an identical form?"""
    created = 0
    for d in pending(conn):
        if d["action"] != "review":
            continue
        payload = {
            "question": "Is this the same sheet scanned twice?",
            "document": d["filename"], "folder": d["folder"],
            "images": [d["img_a"], d["img_b"]],
            "metrics": {"overlap": f"{d['overlap_frac']:.0%}",
                        "ink agreement": f"{d['agreement']:.2f}"},
            "hint": ("Coverage is almost complete, but the agreement is borderline. "
                     "If the handwritten entries differ, these are different pages "
                     "of an identical form."),
            "options": [
                {"value": "duplicate", "label": "The same sheet twice: keep one"},
                {"value": "different", "label": "Different pages, identical form"},
            ],
        }
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('duplicate', ?, ?, ?)",
            (f"{d['pass_a']}|{d['pass_b']}", json.dumps(payload, ensure_ascii=False), 120.0))
        created += cur.rowcount
    conn.commit()
    return created
