"""Applying operator decisions.

While decisions sit in review_decision, they change nothing. This stage
carries them over into the state of the sheets: what a human called one sheet
is stitched, what they called different stays separate.

An operator decision always takes precedence over automation. If the pipeline
is re-run and detection again says "one sheet" where a human said "different",
the human wins.
"""
from __future__ import annotations

import json
import sqlite3

from .assemble import assemble
from .db import DATA


def _stack(paths) -> "object | None":
    """Stack passes one below the other, without alignment."""
    import cv2
    import numpy as np
    imgs = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
    if any(i is None for i in imgs):
        return None
    w = max(i.shape[1] for i in imgs)
    gap = 16
    h = sum(i.shape[0] for i in imgs) + gap * (len(imgs) - 1)
    out = np.full((h, w, 3), 255, np.uint8)
    y = 0
    for i in imgs:
        out[y:y + i.shape[0], :i.shape[1]] = i
        y += i.shape[0] + gap
    return out


def _decisions(conn: sqlite3.Connection) -> list[dict]:
    """The latest decision for every stitch card."""
    rows = conn.execute("""
        SELECT t.id, t.kind, t.target, d.verdict, d.reviewer, d.unsure, d.note
          FROM review_task t
          JOIN review_decision d ON d.id = (
              SELECT id FROM review_decision
               WHERE task_id = t.id ORDER BY decided_at DESC, uid DESC LIMIT 1)
         WHERE t.kind IN ('stitch', 'stitch-failed') AND d.unsure = 0
    """).fetchall()
    out = []
    for r in rows:
        try:
            verdict = json.loads(r["verdict"])
        except (TypeError, json.JSONDecodeError):
            continue
        if "|" not in r["target"]:
            continue
        a, b = r["target"].split("|", 1)
        out.append({"task": r["id"], "a": a, "b": b, "verdict": verdict,
                    "reviewer": r["reviewer"], "note": r["note"]})
    return out


def apply_decisions(conn: sqlite3.Connection, progress=None) -> dict:
    conn.execute("""CREATE TABLE IF NOT EXISTS human_pair (
        pass_a   TEXT NOT NULL, pass_b TEXT NOT NULL,
        verdict  TEXT NOT NULL,
        reviewer TEXT NOT NULL,
        note     TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (pass_a, pass_b))""")

    decs = _decisions(conn)
    # Group "one sheet" into connected components: three passes of one sheet
    # give three pairs, and they must be stitched together, not two by two.
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    stats = {"same": 0, "different": 0, "sheets_built": 0, "failed": []}
    for d in decs:
        conn.execute(
            "INSERT OR REPLACE INTO human_pair (pass_a, pass_b, verdict,"
            " reviewer, note) VALUES (?,?,?,?,?)",
            (d["a"], d["b"], d["verdict"], d["reviewer"], d["note"]))
        if d["verdict"] in ("same_sheet", "same_manual", "duplicate"):
            ra, rb = find(d["a"]), find(d["b"])
            if ra != rb:
                parent[ra] = rb
            stats["same"] += 1
        else:
            stats["different"] += 1
    conn.commit()

    groups: dict[str, list[str]] = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    groups = {k: sorted(v) for k, v in groups.items() if len(v) > 1}

    out_dir = DATA / "sheets"
    out_dir.mkdir(parents=True, exist_ok=True)
    import cv2

    for i, (_, group) in enumerate(sorted(groups.items(),
                                          key=lambda kv: kv[1][0])):
        rows = conn.execute(
            "SELECT id, document_id, image_path, pdf_page FROM scan_pass"
            f" WHERE id IN ({','.join('?' * len(group))}) ORDER BY pdf_page",
            group).fetchall()
        if len(rows) < 2:
            continue
        doc = rows[0]["document_id"]
        merged = assemble([DATA / r["image_path"] for r in rows])
        state = "manual"
        if merged is None:
            # A human confirmed it is one sheet, but the geometry could not be
            # aligned (the overlap is too narrow or the paper is bent). Leaving
            # the sheet torn into two documents is worse than stacking the
            # passes one below the other without alignment: the text is whole,
            # the reading order is right, and the state shows that the seam
            # was not aligned.
            merged = _stack([DATA / r["image_path"] for r in rows])
            state = "manual-stacked"
            if merged is None:
                stats["failed"].append(group)
                continue
            stats["stacked"] = stats.get("stacked", 0) + 1
        ordinal = rows[0]["pdf_page"]
        sheet_id = f"{doc}/h{ordinal:03d}"
        rel = f"sheets/{sheet_id.replace('/', '__')}.png"
        cv2.imwrite(str(DATA / rel), merged, [cv2.IMWRITE_PNG_COMPRESSION, 6])

        conn.execute(
            f"DELETE FROM sheet WHERE id IN ({','.join('?' * len(group))})",
            group)
        conn.execute(
            "INSERT OR REPLACE INTO sheet (id, document_id, ordinal,"
            " image_path, stitch_state) VALUES (?,?,?,?,?)",
            (sheet_id, doc, ordinal, rel, state))
        for r in rows:
            conn.execute("INSERT OR REPLACE INTO sheet_pass (sheet_id,"
                         " scan_pass_id) VALUES (?,?)", (sheet_id, r["id"]))
        stats["sheets_built"] += 1
        conn.commit()
        if progress:
            progress(i + 1, len(groups), sheet_id)
    return stats


def pair_sheets(conn: sqlite3.Connection, sheet_ids: list[str],
                reviewer: str, note: str | None = None) -> dict:
    """The operator manually indicated that these sheets are one. Stitch them.

    Needed because detection produces false negatives: a sheet it did not
    recognise as multi-pass stays single and never reaches the queue. A person
    looking at the gallery notices this at once, and there has to be a way to
    say so.
    """
    import cv2

    if len(sheet_ids) < 2:
        return {"ok": False, "error": "at least two sheets are required"}

    rows = conn.execute(
        "SELECT s.id, s.document_id, s.ordinal, sp.id AS pass_id,"
        "       sp.image_path, sp.pdf_page"
        "  FROM sheet s"
        "  JOIN sheet_pass p ON p.sheet_id = s.id"
        "  JOIN scan_pass sp ON sp.id = p.scan_pass_id"
        f" WHERE s.id IN ({','.join('?' * len(sheet_ids))})"
        " ORDER BY sp.document_id, sp.pdf_page", sheet_ids).fetchall()
    if len(rows) < 2:
        return {"ok": False, "error": "sheets not found"}

    passes = [r["pass_id"] for r in rows]
    conn.execute("""CREATE TABLE IF NOT EXISTS human_pair (
        pass_a TEXT NOT NULL, pass_b TEXT NOT NULL, verdict TEXT NOT NULL,
        reviewer TEXT NOT NULL, note TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (pass_a, pass_b))""")
    for i in range(len(passes)):
        for j in range(i + 1, len(passes)):
            a, b = sorted((passes[i], passes[j]))
            conn.execute(
                "INSERT OR REPLACE INTO human_pair (pass_a, pass_b, verdict,"
                " reviewer, note) VALUES (?,?,'same_sheet',?,?)",
                (a, b, reviewer, note))

    merged = assemble([DATA / r["image_path"] for r in rows])
    state = "manual"
    if merged is None:
        merged = _stack([DATA / r["image_path"] for r in rows])
        state = "manual-stacked"
        if merged is None:
            conn.commit()
            return {"ok": False, "error": "could not compose the image"}

    doc = rows[0]["document_id"]
    ordinal = min(r["pdf_page"] for r in rows)
    sheet_id = f"{doc}/h{ordinal:03d}"
    rel = f"sheets/{sheet_id.replace('/', '__')}.png"
    (DATA / rel).parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(DATA / rel), merged, [cv2.IMWRITE_PNG_COMPRESSION, 6]):
        return {"ok": False, "error": f"could not write {rel}"}

    conn.execute(f"DELETE FROM sheet WHERE id IN ({','.join('?' * len(sheet_ids))})",
                 sheet_ids)
    conn.execute(
        "INSERT OR REPLACE INTO sheet (id, document_id, ordinal, image_path,"
        " stitch_state) VALUES (?,?,?,?,?)", (sheet_id, doc, ordinal, rel, state))
    for r in rows:
        conn.execute("INSERT OR REPLACE INTO sheet_pass (sheet_id, scan_pass_id)"
                     " VALUES (?,?)", (sheet_id, r["pass_id"]))
    conn.commit()
    return {"ok": True, "sheet_id": sheet_id, "state": state,
            "passes": len(rows), "image_path": rel}


def apply_class_decisions(conn: sqlite3.Connection,
                          sheet_id: str | None = None) -> dict:
    """Carry operator-confirmed classes over into the final table.

    A human label becomes source 'human' and is never recomputed by any layer
    again: neither the cheap one nor the vision one.
    """
    rows = conn.execute("""
        SELECT t.target AS sheet_id, d.verdict, d.reviewer
          FROM review_task t
          JOIN review_decision d ON d.id = (
              SELECT id FROM review_decision WHERE task_id = t.id
               ORDER BY decided_at DESC, uid DESC LIMIT 1)
         WHERE t.kind = 'classify' AND d.unsure = 0
           AND (? IS NULL OR t.target = ?)
    """, (sheet_id, sheet_id)).fetchall()

    applied = 0
    for r in rows:
        try:
            v = json.loads(r["verdict"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(v, dict):
            continue
        hand = v.get("hand_script")
        if hand == "none":
            hand = None
        cols = {x[1] for x in conn.execute("PRAGMA table_info(sheet_class_final)")}
        if "hand_script" not in cols:
            conn.execute("ALTER TABLE sheet_class_final ADD COLUMN hand_script TEXT")
        if "note" not in cols:
            conn.execute("ALTER TABLE sheet_class_final ADD COLUMN note TEXT")
        conn.execute(
            "INSERT OR REPLACE INTO sheet_class_final (sheet_id, script, hand_script,"
            " language, production, doc_type, confidence, origin, conflict, note)"
            " VALUES (?,?,?,?,?,?,1.0,'human',NULL,?)",
            (r["sheet_id"], v.get("script"), hand, v.get("language"),
             v.get("production"), v.get("doc_type"),
             f"confirmed by {r['reviewer']}"))
        conn.execute(
            "UPDATE sheet_class SET source='human' WHERE sheet_id=?",
            (r["sheet_id"],))
        applied += 1
    conn.commit()
    return {"applied": applied}
