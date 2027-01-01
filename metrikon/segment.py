"""Stage 4: sheet orientation and line segmentation (Kraken blla).

Kraken lives in its own environment (``[paths] venv_kraken``): it pulls its
own torch version, which would break everything else in the main
environment. So it is called as a program, in batches: the model loads once
per batch, not once per sheet.

Orientation is determined by Kraken itself, not by a separate tool. A
projection profile is useless here: on booklet spreads the ruling gave a
false "sideways" on half of the candidates. Tesseract OSD as well: on
manuscripts it confidently answered "Japanese" and flipped upright booklets.

The first version of the rule, derived from a handful of sheets, failed on
a full run, and that was measured, not assumed:
- "upside down": Kraken finds lines of almost the same length on inverted
  text, so 0 against 180 is noise; a review of every sheet it flagged found
  not a single inverted scan.
- ink above/below the baseline is noise too: it called almost half of the
  sheets "180" and got the direction wrong on pages in capital letters.
- "sideways" by a share of horizontal lines <= 0.5 caught an upright booklet
  page (0.49) and drawings without text.

So the rule is narrower now:
- 180 is never assigned automatically: inverted scans are rare, and a false
  rotation would spoil the sheet at every later stage. A person can mark an
  inverted sheet.
- "sideways" only when at 0 there are almost no horizontal lines (<0.2) and
  rotated by 90/270 there are at least twice as many;
- direction 90 vs 270 by total line length with a 10% margin; a smaller
  margin becomes a review card with both variants side by side;
- no text (drawings, empty backs): left as is.
"""
from __future__ import annotations

import json
import math
import shutil
import sqlite3
import subprocess
from pathlib import Path

import cv2
import numpy as np

from .config import path as config_path
from .db import DATA
from .decisions import effective
from .sheetrows import SheetRows


def _kraken_exe() -> Path:
    exe = config_path("venv_kraken") / "bin" / "kraken"
    if exe.exists():
        return exe
    found = shutil.which("kraken")
    return Path(found) if found else exe


KRAKEN = _kraken_exe()
ENGINE = "kraken-blla"
SEG = DATA / "seg"              # raw Kraken JSON and rotated images
BATCH = 20
HORIZ_AXIS = 0.5                # below this, try rotations by 90/270
SIDEWAYS_H0 = 0.2               # below this, almost no horizontal lines at 0
SIDEWAYS_GAIN = 2.0             # sideways must have at least twice the horizontal lines
DIRECTION_MARGIN = 1.10         # length margin between 90 and 270 for a certain decision
MIN_TEXT = 300                  # px of horizontal baselines; less means "no text"

_ROT = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
        270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def _slug(sheet_id: str) -> str:
    return sheet_id.replace("/", "__")


def rotated_image(sheet_id: str, image_path: str, deg: int) -> Path:
    """Sheet image rotated by deg (clockwise). 0 is the sheet itself."""
    src = DATA / image_path
    if deg == 0:
        return src
    dst = SEG / "img" / f"{_slug(sheet_id)}_{deg}.png"
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(dst), cv2.rotate(cv2.imread(str(src)), _ROT[deg]))
    return dst


def raw_json(sheet_id: str, deg: int) -> Path:
    return SEG / "json" / f"{_slug(sheet_id)}_{deg}.json"


def drop_raw(sheet_id: str) -> None:
    """Forget the Kraken output and the rotated images of a sheet that gets a new image:
    both are looked up by sheet id, so the new sheet would inherit the lines of the old one."""
    for deg in (0, *_ROT):
        raw_json(sheet_id, deg).unlink(missing_ok=True)
        (SEG / "img" / f"{_slug(sheet_id)}_{deg}.png").unlink(missing_ok=True)


def run_kraken(jobs: list[tuple[Path, Path]], progress=None) -> list[Path]:
    """Segment in batches. Returns the inputs Kraken failed on."""
    todo = [(i, o) for i, o in jobs if not o.exists()]
    failed: list[Path] = []
    if todo and not KRAKEN.exists():
        # Kraken is not installed here (typically the hub): segmentation is
        # a job for a worker (`metrikon job add segment`).
        return [i for i, _ in todo]
    for n in range(0, len(todo), BATCH):
        chunk = todo[n:n + BATCH]
        for _, o in chunk:
            o.parent.mkdir(parents=True, exist_ok=True)
        args = [str(KRAKEN)]
        for i, o in chunk:
            args += ["-i", str(i), str(o)]
        subprocess.run(args + ["segment", "-bl"], capture_output=True, text=True)
        # One broken file fails the whole batch; then catch up one by one.
        for i, o in chunk:
            if not o.exists():
                subprocess.run([str(KRAKEN), "-i", str(i), str(o), "segment", "-bl"],
                               capture_output=True, text=True)
                if not o.exists():
                    failed.append(i)
        if progress:
            progress(min(n + BATCH, len(todo)), len(todo))
    return failed


def metrics(json_path: Path, image: Path) -> dict:
    """Orientation features from the Kraken result for one rotation."""
    d = json.loads(json_path.read_text())
    gray = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    total = horiz = 0.0
    ink_ratios = []
    for ln in d["lines"]:
        b = np.array(ln["baseline"], float)
        dx, dy = b[-1, 0] - b[0, 0], b[-1, 1] - b[0, 1]
        length = math.hypot(dx, dy)
        total += length
        if abs(dx) <= abs(dy) or dx <= 0:
            continue
        horiz += length
        # Ink above and below the baseline within the line boundary: in
        # upright writing the x-height and ascenders are above the line,
        # only descenders below it.
        poly = np.array(ln["boundary"], np.int32)
        x0, y0, w, h = cv2.boundingRect(poly)
        if w < 4 or h < 4:
            continue
        mask = np.zeros((h, w), np.uint8)
        cv2.fillPoly(mask, [poly - [x0, y0]], 255)
        crop = gray[y0:y0 + h, x0:x0 + w]
        ys, xs = np.nonzero((crop < 140) & (mask > 0))
        if len(ys) < 50:
            continue
        yb = np.interp(xs + x0, b[:, 0], b[:, 1]) - y0
        ink_ratios.append(((ys < yb).sum() + 1) / ((ys >= yb).sum() + 1))
    return {"lines": len(d["lines"]), "length": round(total),
            "horiz": round(horiz / total, 3) if total else 0.0,
            "ink": round(float(np.median(ink_ratios)), 3) if ink_ratios else None}


def decide(m: dict[int, dict]) -> tuple[int, bool, str]:
    """Rotation, whether it is certain, and why, from per-rotation features (see docstring)."""
    def hlen(d):
        return m[d]["length"] * m[d]["horiz"] if d in m else 0.0

    side = {d: hlen(d) for d in (90, 270) if d in m}
    best = max(side, key=side.get) if side else None
    if max([hlen(0), *side.values()]) < MIN_TEXT:
        return 0, True, "no text"
    if (best is None or m[0]["horiz"] >= SIDEWAYS_H0
            or side[best] < SIDEWAYS_GAIN * max(hlen(0), 1.0)):
        return 0, True, "upright"
    other = 270 if best == 90 else 90
    if side[best] >= DIRECTION_MARGIN * max(side.get(other, 0.0), 1.0):
        return best, True, "sideways, direction certain"
    return best, False, "sideways, direction uncertain"


def _store_orientation(conn, sheet_id, image_path, m, human_rot=None):
    if human_rot is not None:
        rot, confident, source, why = human_rot, True, "human", "operator decision"
    else:
        (rot, confident, why), source = decide(m), "auto"
    # Lines are coordinates in the upright image: turned another way, the sheet has none until
    # store_lines() brings those of the new rotation.
    if conn.execute("SELECT 1 FROM sheet_orientation WHERE sheet_id = ? AND rotate_cw <> ?",
                    (sheet_id, rot)).fetchone():
        for table in ("seg_line", "seg_region"):
            SheetRows(conn, table).replace([], [sheet_id])
    img = rotated_image(sheet_id, image_path, rot)
    payload = {str(k): v for k, v in m.items()}
    payload["decision"] = why
    conn.execute(
        "INSERT OR REPLACE INTO sheet_orientation"
        " (sheet_id, rotate_cw, source, confident, metrics, image_path)"
        " VALUES (?,?,?,?,?,?)",
        (sheet_id, rot, source, int(confident), json.dumps(payload),
         str(img.relative_to(DATA))))
    return rot, confident, source


def redecide(conn: sqlite3.Connection) -> dict:
    """Recompute automatic decisions from already stored features, without Kraken."""
    human = {r["sheet_id"]: int(r["value"]) for r in conn.execute(
        "SELECT sheet_id, value FROM sheet_flag WHERE kind='rotate_cw' AND source='human'")}
    rows = conn.execute(
        "SELECT o.sheet_id, o.metrics, s.image_path FROM sheet_orientation o"
        " JOIN sheet s ON s.id = o.sheet_id").fetchall()
    stats = {"sheets": len(rows), "rotated": 0, "uncertain": 0, "human": 0}
    for r in rows:
        m = {int(k): v for k, v in json.loads(r["metrics"] or "{}").items() if k.isdigit()}
        if 0 not in m and r["sheet_id"] not in human:
            continue
        rot, confident, source = _store_orientation(conn, r["sheet_id"], r["image_path"],
                                                    m, human.get(r["sheet_id"]))
        stats["rotated"] += rot != 0
        stats["uncertain"] += not confident
        stats["human"] += source == "human"
    conn.commit()
    return stats


def _orientation_decisions(conn: sqlite3.Connection) -> list[tuple[str, int, str]]:
    """(sheet, rotation, reviewer) from the cards of sheets that still exist: a sheet may have
    been stitched into another one since."""
    sheets = {r[0] for r in conn.execute("SELECT id FROM sheet")}
    out = []
    for d in effective(conn, "orientation"):
        try:
            rot = int(d.verdict)
        except (TypeError, ValueError):
            continue
        if rot in (0, *_ROT) and d.target in sheets:
            out.append((d.target, rot, d.reviewer))
    return out


def waiting_orientation_decisions(conn: sqlite3.Connection) -> int:
    """Decisions the stored orientation does not follow yet."""
    now = {r["sheet_id"]: (r["rotate_cw"], r["source"]) for r in conn.execute(
        "SELECT sheet_id, rotate_cw, source FROM sheet_orientation")}
    return sum(sheet in now and now[sheet] != (rot, "human")
               for sheet, rot, _ in _orientation_decisions(conn))


def apply_orientation_decisions(conn: sqlite3.Connection, flags_only: bool = False) -> int:
    """Operator decisions from orientation cards -> sheet flag and orientation.

    `flags_only`: only the flag (sheet_flag), without recomputation. The hub
    usually has no Kraken, so the web UI records the flag and a worker
    re-cuts the lines (segment-redecide). Without at least the flag, card
    decisions would lie in the database without effect until the next sync.
    """
    decisions = _orientation_decisions(conn)
    for sheet_id, rot, reviewer in decisions:
        conn.execute(
            "INSERT OR REPLACE INTO sheet_flag (sheet_id, kind, value, source, note)"
            " VALUES (?, 'rotate_cw', ?, 'human', ?)",
            (sheet_id, str(rot), f"orientation card, decided by {reviewer}"))
    conn.commit()
    if decisions and not flags_only:
        redecide(conn)
        store_lines(conn)
    return len(decisions)


def orient_all(conn: sqlite3.Connection, progress=None, limit: int | None = None,
               only: list[str] | None = None) -> dict:
    """Determine the orientation of every sheet that does not have one yet."""
    rows = conn.execute(
        "SELECT s.id, s.image_path FROM sheet s"
        " WHERE NOT EXISTS (SELECT 1 FROM sheet_orientation o WHERE o.sheet_id = s.id)"
        + (f" AND s.id IN ({','.join('?' * len(only))})" if only else "")
        + " ORDER BY s.id" + (f" LIMIT {int(limit)}" if limit else ""),
        tuple(only or ())).fetchall()
    human = {r["sheet_id"]: int(r["value"]) for r in conn.execute(
        "SELECT sheet_id, value FROM sheet_flag WHERE kind='rotate_cw' AND source='human'")}
    for r in rows:
        # A sheet glued anew keeps its id. The hub forgets the old lines then (drop_raw), but a
        # worker only gets the new image: what it has from before the image came is not about it.
        raw, image = raw_json(r["id"], 0), DATA / r["image_path"]
        if raw.exists() and image.exists() and raw.stat().st_mtime < image.stat().st_ctime:
            drop_raw(r["id"])

    # Pass 1: everything as scanned; gives the axis.
    first = [(rotated_image(r["id"], r["image_path"], 0), raw_json(r["id"], 0)) for r in rows]
    failed = set(run_kraken(first, lambda i, n: progress and progress("0°", i, n)))

    # Pass 2: the rival on the same axis, to choose the direction.
    second, m_all = [], {}
    for r in rows:
        src = rotated_image(r["id"], r["image_path"], 0)
        if src in failed:
            continue
        m0 = metrics(raw_json(r["id"], 0), src)
        m_all[r["id"]] = {0: m0}
        # 180 is not tried: on a full run it produced only false rotations.
        degs = (90, 270) if m0["horiz"] < HORIZ_AXIS else ()
        for deg in degs:
            second.append((rotated_image(r["id"], r["image_path"], deg), raw_json(r["id"], deg)))
    run_kraken(second, lambda i, n: progress and progress("direction", i, n))

    stats = {"sheets": len(rows), "failed": len(failed), "rotated": 0,
             "uncertain": 0, "human": 0}
    for r in rows:
        if r["id"] not in m_all:
            continue
        m = m_all[r["id"]]
        for deg in (90, 180, 270):
            j = raw_json(r["id"], deg)
            if j.exists():
                m[deg] = metrics(j, rotated_image(r["id"], r["image_path"], deg))
        rot, confident, source = _store_orientation(conn, r["id"], r["image_path"],
                                                    m, human.get(r["id"]))
        stats["human"] += source == "human"
        stats["rotated"] += rot != 0
        stats["uncertain"] += not confident
        conn.commit()
    return stats


def not_segmented(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Sheets without lines and without Kraken output for their rotation, e.g. turned by a
    person to an angle the automatic pass did not try.

    A sheet that has lines is not listed even if its raw output was cleaned away: Kraken run
    again moves boundaries by a pixel, and every moved line loses its text.
    """
    rows = conn.execute(
        "SELECT o.sheet_id, o.rotate_cw, s.image_path FROM sheet_orientation o"
        "  JOIN sheet s ON s.id = o.sheet_id"
        " WHERE NOT EXISTS (SELECT 1 FROM seg_line l WHERE l.sheet_id = o.sheet_id)").fetchall()
    return [r for r in rows if not raw_json(r["sheet_id"], r["rotate_cw"]).exists()]


def store_lines(conn: sqlite3.Connection) -> dict:
    """Bring the lines in the database in step with the JSON of the chosen rotation.

    Kraken catches up on sheets that were never segmented in that rotation.
    Lines that did not change keep their rows and the text on them.
    """
    run_kraken([(rotated_image(r["sheet_id"], r["image_path"], r["rotate_cw"]),
                 raw_json(r["sheet_id"], r["rotate_cw"])) for r in not_segmented(conn)])

    from .pieces import carved_boxes, in_boxes
    sheets = conn.execute("SELECT sheet_id, rotate_cw FROM sheet_orientation").fetchall()
    n_lines = 0
    for sid, deg in sheets:
        j = raw_json(sid, deg)
        if not j.exists():
            continue
        d = json.loads(j.read_text())
        region_ids, regions = {}, []
        for rtype, regs in (d.get("regions") or {}).items():
            for reg in regs:
                rid = f"{sid}/r{len(region_ids):03d}"
                region_ids[reg.get("id")] = rid
                regions.append({"id": rid, "sheet_id": sid, "type": rtype,
                                "boundary": json.dumps(reg["boundary"])})
        carved = carved_boxes(conn, sid)
        lines = []
        for k, ln in enumerate(d["lines"]):
            # A document carved out into its own sheet (`metrikon split-sheet`)
            # is read there. The number k is not shifted: the ids of the
            # remaining lines depend on it.
            if in_boxes(ln["baseline"], carved):
                continue
            regs = ln.get("regions") or []
            lines.append({"id": f"{sid}/l{k:03d}", "sheet_id": sid,
                          "region_id": region_ids.get(regs[0]) if regs else None, "ordinal": k,
                          "baseline": json.dumps(ln["baseline"]),
                          "boundary": json.dumps(ln["boundary"]), "engine": ENGINE})
        SheetRows(conn, "seg_region").replace(regions, [sid])
        SheetRows(conn, "seg_line").replace(lines, [sid])
        n_lines += len(lines)
        conn.commit()
    return {"sheets": len(sheets), "lines": n_lines}
