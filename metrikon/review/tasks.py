"""Filling the review queue from the results of the pipeline stages.

Rule: only what the machine did not decide confidently goes into the queue.
The queue has to be short and sorted by leverage, otherwise nobody gets
through it.
"""
from __future__ import annotations

import json
import sqlite3

from ..config import cfg
from ..db import DATA
from ..stitch import compare


def leverage_for_stitch(row: sqlite3.Row) -> float:
    """How much a mistake on this pair costs.

    A wrong merge or a wrong split of a sheet spoils ALL facts taken from it,
    so the weight grows with the number of pages of the document and with how
    close the case is to the decision boundary.
    """
    pages = row["n_pdf_pages"] or 1
    # The nastiest case sits exactly in the middle of the uncertainty band.
    ambiguity = 1.0 - abs((row["agreement"] or 0.0) - 0.65) / 0.35
    return round(pages * max(ambiguity, 0.1) * 10, 2)


def build_stitch_tasks(conn: sqlite3.Connection) -> int:
    """Create cards for pairs the pipeline could not decide on its own."""
    rows = conn.execute(
        "SELECT p.*, d.filename, d.folder, d.n_pdf_pages,"
        "       sa.image_path AS img_a, sb.image_path AS img_b"
        "  FROM stitch_pair p"
        "  JOIN document d ON d.id = p.document_id"
        "  JOIN scan_pass sa ON sa.id = p.pass_a"
        "  JOIN scan_pass sb ON sb.id = p.pass_b"
        " WHERE p.verdict = 'uncertain'"
        # Never ask twice about what the operator has already decided.
        "   AND NOT EXISTS (SELECT 1 FROM human_pair h"
        "         WHERE h.pass_a = p.pass_a AND h.pass_b = p.pass_b)"
    ).fetchall()

    created = 0
    for r in rows:
        # Lines between matched features: show the human WHAT matched what,
        # not just the final number.
        viz_rel = f"matches/{r['pass_a'].replace('/', '__')}~{r['pass_b'].rsplit('/', 1)[-1]}.png"
        viz_abs = DATA / viz_rel
        if not viz_abs.exists():
            try:
                compare(DATA / r["img_a"], DATA / r["img_b"], viz_path=viz_abs)
            except Exception:
                viz_rel = None

        payload = {
            "question": "Is this one sheet captured in two scanner passes?",
            "document": r["filename"],
            "folder": r["folder"],
            "match_viz": viz_rel,
            "match_counts": {"inliers": r["n_inliers"],
                             "rejected": (r["n_matches"] or 0) - (r["n_inliers"] or 0)},
            "images": [r["img_a"], r["img_b"]],
            "metrics": {
                "overlap": f"{r['overlap_frac']:.0%}",
                "ink agreement": f"{r['agreement']:.2f}",
                "keypoints": r["n_inliers"],
            },
            "hint": r["reason"],
            "options": [
                {"value": "same_sheet", "label": "One sheet, stitch them"},
                {"value": "different", "label": "Different sheets"},
                {"value": "duplicate", "label": "The same sheet twice, keep the better one"},
            ],
        }
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('stitch', ?, ?, ?)",
            (f"{r['pass_a']}|{r['pass_b']}", json.dumps(payload, ensure_ascii=False),
             leverage_for_stitch(r)),
        )
        created += cur.rowcount
    conn.commit()
    return created


def build_failed_stitch_tasks(conn: sqlite3.Connection) -> int:
    """Groups that detection judged to be one sheet but stitching could not join.

    These must not silently stay two separate sheets: either the operator
    confirms they really are different sheets, or we stitch them by hand.
    """
    rows = conn.execute(
        "SELECT p.document_id, p.pass_a, p.pass_b, p.overlap_frac, p.agreement,"
        "       p.n_inliers, d.filename, d.folder,"
        "       sa.image_path AS img_a, sb.image_path AS img_b"
        "  FROM stitch_pair p"
        "  JOIN document d ON d.id = p.document_id"
        "  JOIN scan_pass sa ON sa.id = p.pass_a"
        "  JOIN scan_pass sb ON sb.id = p.pass_b"
        "  JOIN sheet_pass spa ON spa.scan_pass_id = p.pass_a"
        "  JOIN sheet sha ON sha.id = spa.sheet_id"
        " WHERE p.verdict = 'overlap' AND sha.stitch_state = 'single'"
        # People have said already that these are two sheets, on a card of another kind.
        "   AND NOT EXISTS (SELECT 1 FROM human_pair h WHERE h.verdict = 'different'"
        "        AND h.pass_a IN (p.pass_a, p.pass_b) AND h.pass_b IN (p.pass_a, p.pass_b))"
    ).fetchall()

    created = 0
    for r in rows:
        payload = {
            "question": ("Detection says “one sheet”, but stitching failed. "
                         "What is it really?"),
            "document": r["filename"], "folder": r["folder"],
            "images": [r["img_a"], r["img_b"]],
            "metrics": {"overlap": f"{r['overlap_frac']:.0%}",
                        "ink agreement": f"{r['agreement']:.2f}",
                        "keypoints": r["n_inliers"]},
            "hint": ("At full resolution not enough keypoints matched — the "
                     "overlap may be too narrow or the sheet is bent"),
            "options": [
                {"value": "different", "label": "These are different sheets"},
                {"value": "same_manual", "label": "One sheet — stitch by hand"},
            ],
        }
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('stitch-failed', ?, ?, ?)",
            (f"{r['pass_a']}|{r['pass_b']}",
             json.dumps(payload, ensure_ascii=False), 150.0),
        )
        created += cur.rowcount
    conn.commit()
    return created


SCRIPT_CHOICES = [
    ("latin-print", "Latin print"), ("latin-cursive", "Latin cursive"),
    ("kurrent", "German Kurrent"), ("fraktur", "Fraktur"),
    ("cyrillic-print", "Cyrillic print"), ("cyrillic-cursive", "Cyrillic cursive"),
    ("mixed", "mixed"), ("unknown", "can't tell"),
]
# Handwriting is separate from print: in a typical family archive most printed
# forms are filled in by hand, and most disputed cards are about the
# handwriting (Kurrent on a printed form, Cyrillic cursive read as Latin).
HAND_CHOICES = [
    ("latin-cursive", "Latin cursive"), ("kurrent", "Kurrent"),
    ("cyrillic-cursive", "Cyrillic cursive"), ("none", "no handwriting"),
    ("unknown", "can't tell"),
]
LANG_CHOICES = [
    ("pl", "Polish"), ("de", "German"), ("uk", "Ukrainian"),
    ("ru", "Russian"), ("uk-latin", "Ukrainian in Latin script"),
    ("la", "Latin"), ("mixed", "several languages"), ("unknown", "don't know"),
]
# Languages named in the archive configuration but missing above must still
# be selectable by a human (labelled by their code).
LANG_CHOICES = (LANG_CHOICES[:-2]
                + [(c, c) for c in cfg("archive", "languages", [])
                   if c not in {v for v, _ in LANG_CHOICES}]
                + LANG_CHOICES[-2:])
PROD_CHOICES = [
    ("manuscript", "manuscript"), ("typed", "typescript"),
    ("printed-form", "printed form"),
    ("hybrid", "form filled in by hand"), ("unknown", "don't know"),
]
TYPE_CHOICES = [
    ("receipt", "receipt"), ("contract", "contract"), ("decree", "decree"),
    ("court", "court"), ("notice", "notice"), ("summons", "summons"),
    ("tax-book", "tax booklet"), ("letter", "letter"),
    ("certificate", "certificate"), ("metrical-extract", "metrical extract"),
    ("land-register", "land register extract"), ("map-sketch", "map / sketch"),
    ("insurance", "insurance"), ("military", "military"),
    ("inheritance", "inheritance"), ("prayer", "prayer"), ("song", "song"),
    ("photo", "photo"), ("other", "other"), ("unknown", "don't know"),
]


def leverage_for_class(row) -> float:
    """Weight of a classification card.

    The class decides which HTR engine gets the page, so a mistake here spoils
    the transcription of a whole sheet. The weight grows with uncertainty
    (where the machine struggles most) and when the layers disagree.
    """
    conf = row["confidence"] or 0.0
    lev = (1.0 - conf) * 10
    if row["conflict"]:
        lev += 8
    return round(lev, 2)


def build_class_tasks(conn: sqlite3.Connection, threshold: float = 0.6,
                      limit: int | None = None) -> int:
    """Cards for sheets whose class was not established confidently."""
    rows = conn.execute(
        CLASS_SELECT +
        " WHERE (f.confidence < ? OR f.conflict IS NOT NULL)"
        "   AND f.origin <> 'human'"
        "   AND NOT EXISTS (SELECT 1 FROM review_task t"
        "        WHERE t.kind = 'classify' AND t.target = f.sheet_id)"
        " ORDER BY f.conflict IS NOT NULL DESC, f.confidence ASC"
        + (f" LIMIT {int(limit)}" if limit else ""), (threshold,)
    ).fetchall()

    created = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('classify', ?, ?, ?)",
            (r["sheet_id"], json.dumps(class_payload(r), ensure_ascii=False),
             leverage_for_class(r)))
        created += cur.rowcount
    conn.commit()
    return created


def build_orientation_tasks(conn: sqlite3.Connection) -> int:
    """Cards for sheets lying on their side when the direction is uncertain.

    The human sees both rotations side by side: picking the one where the text
    reads upright takes a second, while the machine cannot guess it reliably
    (see segment.py).
    """
    from ..segment import rotated_image
    rows = conn.execute(
        "SELECT o.sheet_id, o.rotate_cw, s.image_path, d.filename, d.folder"
        "  FROM sheet_orientation o JOIN sheet s ON s.id = o.sheet_id"
        "  JOIN document d ON d.id = s.document_id"
        " WHERE o.confident = 0 AND o.source = 'auto' AND o.rotate_cw IN (90, 270)"
        "   AND NOT EXISTS (SELECT 1 FROM review_task t"
        "        WHERE t.kind = 'orientation' AND t.target = o.sheet_id)").fetchall()
    created = 0
    for r in rows:
        imgs = [str(rotated_image(r["sheet_id"], r["image_path"], d).relative_to(DATA))
                for d in (90, 270)]
        payload = {
            "question": "In which of the two versions does the text read upright?",
            "document": r["filename"], "folder": r["folder"],
            "images": imgs,
            "captions": ["option 1", "option 2"],
            "metrics": {"machine leans to": "option 1" if r["rotate_cw"] == 90
                        else "option 2"},
            "hint": ("The sheet was scanned sideways. If neither version is upright, "
                     "choose “already upright as it is” or “Don't know”."),
            "options": [
                {"value": "90", "label": "Option 1 reads upright"},
                {"value": "270", "label": "Option 2 reads upright"},
                {"value": "0", "label": "Neither — the sheet is already upright as it is"},
            ],
        }
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('orientation', ?, ?, ?)",
            (r["sheet_id"], json.dumps(payload, ensure_ascii=False), 90.0))
        created += cur.rowcount
    conn.commit()
    return created


CLASS_SELECT = (
    "SELECT f.*, s.image_path, d.filename, d.folder, d.year_hint,"
    "       v.note AS vlm_note, v.legible AS vlm_legible,"
    "       c.script AS cheap_script, c.language AS cheap_language"
    "  FROM sheet_class_final f"
    "  JOIN sheet s ON s.id = f.sheet_id"
    "  JOIN document d ON d.id = s.document_id"
    "  LEFT JOIN sheet_class_vlm v ON v.sheet_id = f.sheet_id"
    "  LEFT JOIN sheet_class c ON c.sheet_id = f.sheet_id")


def class_payload(r) -> dict:
    """Classification card of one sheet — for the queue and for browsing."""
    # "both layers" next to a disagreement reads as "they agreed, all fine",
    # although the card exists precisely because of a contradiction. So when
    # there is a disagreement, the label says so instead of claiming a match.
    if r["conflict"]:
        source = "layers disagree"
    else:
        source = {"cheap": "text layer only",
                  "vlm": "model only",
                  "both": "both layers agree",
                  "human": "human"}.get(r["origin"], r["origin"])
    metrics = {"confidence": f"{r['confidence']:.2f}", "source": source}
    if r["year_hint"]:
        metrics["year from file name"] = r["year_hint"]
    if r["vlm_legible"] is not None:
        metrics["legibility"] = f"{r['vlm_legible']}/3"

    hint = "; ".join(x for x in (r["conflict"], r["note"]) if x) or (r["vlm_note"] or "")
    return {
        "question": "What kind of document is this?",
        "document": r["filename"], "folder": r["folder"],
        "images": [r["image_path"]],
        "metrics": metrics,
        "hint": hint or None,
        "fields": [
            {"name": "script", "label": "Print or main script",
             "value": r["script"], "choices": SCRIPT_CHOICES},
            {"name": "hand_script", "label": "Handwriting",
             "value": (r["hand_script"] or "none"), "choices": HAND_CHOICES},
            {"name": "language", "label": "Language",
             "value": r["language"], "choices": LANG_CHOICES},
            {"name": "production", "label": "How it was produced",
             "value": r["production"], "choices": PROD_CHOICES},
            {"name": "doc_type", "label": "Type",
             "value": r["doc_type"], "choices": TYPE_CHOICES},
        ],
        "submit": "Confirm",
    }
