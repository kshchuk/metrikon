"""Applying operator decisions.

While decisions sit in review_decision, they change nothing. This stage
carries them over into the state of the sheets: what a human called one sheet
is stitched, what they called different stays separate.

An operator decision always takes precedence over automation. If the pipeline
is re-run and detection again says "one sheet" where a human said "different",
the human wins.
"""
from __future__ import annotations

import sqlite3

from .assemble import StitchedSheets, assemble
from .db import DATA
from .decisions import effective
from .segment import waiting_orientation_decisions

# Verdicts that make one sheet of two passes. A "duplicate" is not glued: dedup keeps the
# sharper scan and folds the other one into it.
ONE_SHEET = ("same_sheet", "same_manual")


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


def _glue(sheets: StitchedSheets, passes: list[sqlite3.Row]) -> tuple[str, str] | None:
    """Make one sheet of passes that a person called one sheet: (sheet id, state)."""
    paths = [DATA / r["image_path"] for r in passes if not r["duplicate"]]
    merged, state = assemble(paths), "manual"
    if merged is None:
        # A human confirmed it is one sheet, but the geometry could not be
        # aligned (the overlap is too narrow or the paper is bent). Leaving
        # the sheet torn into two documents is worse than stacking the
        # passes one below the other without alignment: the text is whole,
        # the reading order is right, and the state shows that the seam
        # was not aligned.
        merged, state = _stack(paths), "manual-stacked"
    if merged is None:
        return None
    return sheets.write(passes, merged, "h", state), state


def _decisions(conn: sqlite3.Connection) -> list[dict]:
    """The latest decision for every pair of passes this copy of the archive has."""
    known = {r[0] for r in conn.execute("SELECT id FROM scan_pass")}
    out = {}
    for d in effective(conn, "stitch", "stitch-failed", "duplicate"):
        a, _, b = d.target.partition("|")
        if a in known and b in known:
            out[a, b] = {"a": a, "b": b, "verdict": d.verdict, "reviewer": d.reviewer,
                         "note": d.note}
    return list(out.values())


def _one_sheet_groups(decisions: list[dict]) -> list[list[str]]:
    """Connected components of "one sheet": three passes of one sheet give three pairs, and
    they must be stitched together, not two by two."""
    parent: dict[str, str] = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for d in decisions:
        if d["verdict"] in ONE_SHEET:
            ra, rb = find(d["a"]), find(d["b"])
            if ra != rb:
                parent[ra] = rb
    groups: dict[str, list[str]] = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    return sorted(sorted(g) for g in groups.values() if len(g) > 1)


def waiting(conn: sqlite3.Connection) -> int:
    """Decisions `metrikon apply` has not carried over yet. It compares them with the state of
    the sheets, so it does not matter how or when they were applied."""
    decisions = _decisions(conn)
    recorded = {(r["pass_a"], r["pass_b"]): r["verdict"] for r in conn.execute(
        "SELECT pass_a, pass_b, verdict FROM human_pair")}
    sheets = StitchedSheets(conn)
    apart = {p for g in _one_sheet_groups(decisions) if not sheets.holding(g) for p in g}
    pairs = sum(recorded.get((d["a"], d["b"])) != d["verdict"]
                or (d["verdict"] in ONE_SHEET and d["a"] in apart) for d in decisions)
    now = {r["sheet_id"]: dict(r) for r in conn.execute("SELECT * FROM sheet_class_final")}
    classes = sum(now.get(sheet, {}).get("origin") != "human"
                  or any(now[sheet].get(k) != v for k, v in fields.items())
                  for sheet, fields, _ in _class_decisions(conn))
    return pairs + classes + waiting_orientation_decisions(conn)


def apply_decisions(conn: sqlite3.Connection, progress=None) -> dict:
    conn.execute("""CREATE TABLE IF NOT EXISTS human_pair (
        pass_a   TEXT NOT NULL, pass_b TEXT NOT NULL,
        verdict  TEXT NOT NULL,
        reviewer TEXT NOT NULL,
        note     TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (pass_a, pass_b))""")

    decs = _decisions(conn)
    stats = {"same": 0, "different": 0, "sheets_built": 0, "failed": []}
    for d in decs:
        conn.execute(
            "INSERT OR REPLACE INTO human_pair (pass_a, pass_b, verdict,"
            " reviewer, note) VALUES (?,?,?,?,?)",
            (d["a"], d["b"], d["verdict"], d["reviewer"], d["note"]))
        stats["different" if d["verdict"] == "different" else "same"] += 1
    conn.commit()

    sheets = StitchedSheets(conn)
    groups = _one_sheet_groups(decs)
    for i, group in enumerate(groups):
        if sheets.holding(group):
            continue
        glued = _glue(sheets, sheets.whole(group))
        if glued is None:
            stats["failed"].append(group)
            continue
        sheet_id, state = glued
        if state == "manual-stacked":
            stats["stacked"] = stats.get("stacked", 0) + 1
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
    if len(sheet_ids) < 2:
        return {"ok": False, "error": "at least two sheets are required"}

    sheets = StitchedSheets(conn)
    rows = sheets.whole([r[0] for r in conn.execute(
        f"SELECT scan_pass_id FROM sheet_pass WHERE sheet_id IN ({','.join('?' * len(sheet_ids))})",
        sheet_ids)])
    passes = [r["id"] for r in rows if not r["duplicate"]]
    if len(passes) < 2:
        return {"ok": False, "error": "sheets not found"}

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

    sheet = sheets.holding(passes)
    if sheet is None:
        try:
            glued = _glue(sheets, rows)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        if glued is None:
            conn.commit()
            return {"ok": False, "error": "could not compose the image"}
        sheet = conn.execute("SELECT id, stitch_state, image_path FROM sheet WHERE id = ?",
                             (glued[0],)).fetchone()
    conn.commit()
    return {"ok": True, "sheet_id": sheet["id"], "state": sheet["stitch_state"],
            "passes": len(rows), "image_path": sheet["image_path"]}


def _class_decisions(conn: sqlite3.Connection) -> list[tuple[str, dict, str]]:
    """(sheet, class, reviewer) from the cards of sheets that still exist: a sheet may have
    been stitched into another one since."""
    sheets = {r[0] for r in conn.execute("SELECT id FROM sheet")}
    out = []
    for d in effective(conn, "classify"):
        if not isinstance(d.verdict, dict) or d.target not in sheets:
            continue
        fields = {k: d.verdict.get(k) for k in
                  ("script", "hand_script", "language", "production", "doc_type")}
        if fields["hand_script"] == "none":
            fields["hand_script"] = None
        out.append((d.target, fields, d.reviewer))
    return out


def apply_class_decisions(conn: sqlite3.Connection,
                          sheet_id: str | None = None) -> dict:
    """Carry operator-confirmed classes over into the final table.

    A human label becomes source 'human' and is never recomputed by any layer
    again: neither the cheap one nor the vision one.
    """
    cols = {x[1] for x in conn.execute("PRAGMA table_info(sheet_class_final)")}
    for col in ("hand_script", "note"):
        if col not in cols:
            conn.execute(f"ALTER TABLE sheet_class_final ADD COLUMN {col} TEXT")
    applied = 0
    for sheet, fields, reviewer in _class_decisions(conn):
        if sheet_id not in (None, sheet):
            continue
        conn.execute(
            "INSERT OR REPLACE INTO sheet_class_final (sheet_id, script, hand_script,"
            " language, production, doc_type, confidence, origin, conflict, note)"
            " VALUES (?,?,?,?,?,?,1.0,'human',NULL,?)",
            (sheet, *fields.values(), f"confirmed by {reviewer}"))
        conn.execute(
            "UPDATE sheet_class SET source='human' WHERE sheet_id=?", (sheet,))
        applied += 1
    conn.commit()
    return {"applied": applied}
