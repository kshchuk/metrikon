"""Stage 2: sheet classification.

Two layers by construction:

  cheap layer: from what is already in the database: fingerprints of the
  scanner's OCR text layer, presence of a printed grid, the form cluster,
  the year and the folder from the file name. Free, covers printed pages.

  visual layer: a VLM, only where the cheap layer abstained. And it abstains
  exactly on the hardest material: manuscripts, Kurrent and Cyrillic read as
  Latin look-alikes. That is why it must abstain rather than guess: a
  confident error here costs more than admitted ignorance.

A label confirmed by the operator is never overwritten.
"""
from __future__ import annotations

import json
import sqlite3

from .config import cfg
from .fingerprint import features, guess_language, guess_script

# Below this level a label is uncertain and waits for the visual layer.
CONF_OK = 0.55


def _production(f: dict, has_grid: bool, script: str,
                manuscript_hint: bool) -> tuple[str, float]:
    """Manuscript / typescript / form / hybrid."""
    if has_grid and f["len"] >= 200:
        # Printed grid plus printed text: a form. Whether something was
        # written into it by hand cannot be seen from the text layer; vision
        # decides that.
        return "printed-form", 0.6
    if has_grid:
        return "hybrid-form", 0.45
    if script == "handwritten-or-illegible":
        return "manuscript", 0.7 if manuscript_hint else 0.5
    if f["len"] >= 300 and f["latin_words"] >= 0.7:
        return "typed-or-printed", 0.6
    return "unknown", 0.3


# Document type from where the scan lives. Both tables are archive-specific
# and come from [classify] in metrikon.toml:
#   folder_types   exact folder name -> type
#   filename_types case-insensitive substring of the file (or folder) name
#                  -> type; the first match wins
FOLDER_TYPE: dict[str, str] = dict(cfg("classify", "folder_types", {}) or {})
FILENAME_TYPE: list[tuple[str, str]] = [
    (str(k).lower(), str(v)) for k, v in (cfg("classify", "filename_types", {}) or {}).items()]


def _doc_type(folder: str, filename: str) -> tuple[str, float]:
    low = (filename or "").lower()
    for key, t in FILENAME_TYPE:
        if key in low:
            return t, 0.7
    if folder in FOLDER_TYPE:
        return FOLDER_TYPE[folder], 0.5
    flow = (folder or "").lower()
    for key, t in FILENAME_TYPE:
        if key in flow:
            return t, 0.5
    return "unknown", 0.2


def classify_cheap(conn: sqlite3.Connection) -> dict:
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class (
        sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script     TEXT, script_conf REAL,
        language   TEXT, language_conf REAL,
        production TEXT, production_conf REAL,
        doc_type   TEXT, doc_type_conf REAL,
        source     TEXT NOT NULL DEFAULT 'cheap',
        needs_vlm  INTEGER NOT NULL DEFAULT 0,
        raw        TEXT)""")

    rows = conn.execute("""
        SELECT s.id, s.image_path, d.folder, d.filename, d.year_hint,
               d.is_manuscript_hint,
               COALESCE(td.has_grid, 0) AS has_grid,
               (SELECT group_concat(sp.legacy_text, ' ')
                  FROM sheet_pass p JOIN scan_pass sp ON sp.id = p.scan_pass_id
                 WHERE p.sheet_id = s.id) AS text
          FROM sheet s
          JOIN document d ON d.id = s.document_id
          LEFT JOIN sheet_template_desc td ON td.sheet_id = s.id
    """).fetchall()

    stats = {"total": 0, "needs_vlm": 0}
    for r in rows:
        # A label confirmed by the operator is not touched.
        cur = conn.execute("SELECT source FROM sheet_class WHERE sheet_id=?",
                           (r["id"],)).fetchone()
        if cur and cur["source"] == "human":
            continue

        f = features(r["text"])
        grid = bool(r["has_grid"])
        script, sc = guess_script(f, grid)
        lang, lc = guess_language(f, script, r["year_hint"], r["text"])
        prod, pc = _production(f, grid, script, bool(r["is_manuscript_hint"]))
        dtype, dc = _doc_type(r["folder"], r["filename"])

        needs = int(min(sc, lc, pc) < CONF_OK)
        conn.execute(
            "INSERT OR REPLACE INTO sheet_class (sheet_id, script, script_conf,"
            " language, language_conf, production, production_conf, doc_type,"
            " doc_type_conf, source, needs_vlm, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,'cheap',?,?)",
            (r["id"], script, sc, lang, lc, prod, pc, dtype, dc, needs,
             json.dumps(f, ensure_ascii=False)))
        stats["total"] += 1
        stats["needs_vlm"] += needs
    conn.commit()
    return stats


def classify_vlm(conn: sqlite3.Connection, limit: int | None = None,
                 progress=None, all_sheets: bool = False,
                 rotated: bool = False) -> dict:
    """Visual layer.

    By default only sheets where the cheap layer abstained. With all_sheets,
    every sheet, and for archives of filled-in forms that is the right mode:
    in our experiments a check of "confident" printed forms found a wrong
    script on about a third of them and missed bilingualism on more, and the
    handwritten fill-in, present on almost all of them, is invisible to the
    cheap layer by construction. They must not bypass vision.
    """
    from .db import DATA
    from .vlm import MODEL, PROMPT_VARIANT, available, classify_image

    if not available():
        return {"error": f"model {MODEL} is not available in ollama"}

    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class_vlm (
        sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script     TEXT, language TEXT, production TEXT,
        has_handwriting INTEGER, legible INTEGER,
        note       TEXT, model TEXT NOT NULL, raw TEXT,
        seconds    REAL, prompt TEXT)""")
    # An older table may lack the prompt column; add it.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sheet_class_vlm)")}
    if "prompt" not in cols:
        conn.execute("ALTER TABLE sheet_class_vlm ADD COLUMN prompt TEXT")
    # Under which rotation the model saw the sheet. A notice with Cyrillic
    # handwriting shown sideways was called Kurrent by the model, and the
    # cheap layer did not contradict it: a silent error with no review card.
    # So an answer obtained on a non-upright image is unusable for resuming.
    if "rotate_cw" not in cols:
        conn.execute("ALTER TABLE sheet_class_vlm ADD COLUMN rotate_cw INTEGER")
    has_orient = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sheet_orientation'"
    ).fetchone() is not None
    orient_join = (" LEFT JOIN sheet_orientation o ON o.sheet_id = s.id" if has_orient
                   else " LEFT JOIN (SELECT NULL AS sheet_id, NULL AS image_path,"
                        " NULL AS rotate_cw) o ON 0")

    rows = conn.execute(
        "SELECT s.id, COALESCE(o.image_path, s.image_path) AS image_path,"
        "       COALESCE(o.rotate_cw, 0) AS rotate_cw FROM sheet s"
        "  JOIN sheet_class c ON c.sheet_id = s.id" + orient_join +
        " WHERE (c.needs_vlm = 1 OR ?) AND c.source <> 'human'"
        "   AND (? = 0 OR COALESCE(o.rotate_cw, 0) <> 0)"
        # Resuming after an interruption skips only answers of THE SAME model,
        # THE SAME prompt and THE SAME rotation. Otherwise, after a trial run
        # on v1, a full run on v3 would silently reuse the old answers as done.
        "   AND s.id NOT IN (SELECT v.sheet_id FROM sheet_class_vlm v"
        "                     WHERE v.model = ? AND COALESCE(v.prompt, 'v1') = ?"
        "                       AND COALESCE(v.rotate_cw, 0) = COALESCE(o.rotate_cw, 0))"
        " ORDER BY s.id" + (f" LIMIT {int(limit)}" if limit else ""),
        (1 if (all_sheets or rotated) else 0, 1 if rotated else 0,
         MODEL, PROMPT_VARIANT)
    ).fetchall()

    import time
    stats = {"done": 0, "rejected": 0, "total": len(rows)}
    for k, r in enumerate(rows):
        t0 = time.perf_counter()
        res = classify_image(DATA / r["image_path"])
        dt = time.perf_counter() - t0
        if res is None:
            stats["rejected"] += 1
        else:
            conn.execute(
                "INSERT OR REPLACE INTO sheet_class_vlm (sheet_id, script,"
                " language, production, has_handwriting, legible, note, model,"
                " raw, seconds, prompt, rotate_cw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], res["script"], res["language"], res["production"],
                 int(res["has_handwriting"]), res["legible"], res["note"],
                 MODEL, res["raw"], round(dt, 2), PROMPT_VARIANT, r["rotate_cw"]))
            stats["done"] += 1
        if (k + 1) % 10 == 0:
            conn.commit()
        if progress and (k + 1) % 10 == 0:
            progress(k + 1, len(rows), dt)
    conn.commit()
    return stats


# Hybrid merge of the layers.
#
# On an archive of filled-in forms nearly every sheet carries handwriting.
# The first version of the merge compared ONE field, script, and disagreed
# on about 40% of sheets, mostly "cheap latin-print / model latin-cursive".
# A reviewed sample confirmed: these are printed forms with a handwritten
# fill-in, and both layers are right: the cheap one sees the print, the
# model sees the hand. One field cannot hold a hybrid sheet, and HTR routing
# needs both scripts.
HAND = {"latin-cursive", "kurrent", "cyrillic-cursive"}
PRINT = {"latin-print", "fraktur", "cyrillic-print", "mixed"}
CHEAP_PRINT = {"latin-print", "fraktur", "latin-degraded"}


def _cyrillic_langs() -> set[str]:
    from .vlm import CYRILLIC_LANGS
    return CYRILLIC_LANGS


def _merge_row(r) -> dict:
    """One pair (cheap layer, vision) -> final labels, conflicts, notes."""
    conflicts: list[str] = []
    notes: list[str] = []
    cs, vs, vl = r["script"], r["vs"], r["vl"]
    hw = bool(r["vhw"])
    prod = r["vp"] if r["vp"] not in (None, "unknown") else r["production"]
    hand = None

    if vs in HAND:
        hand = vs
        # Polish was not written in Kurrent: in a reviewed sample every
        # "kurrent + pl" turned out to be Polish Latin cursive.
        if hand == "kurrent" and vl == "pl":
            hand = "latin-cursive"
            notes.append("kurrent+pl corrected to latin-cursive: Polish is not written in Kurrent")
        if cs in CHEAP_PRINT:
            script = "fraktur" if cs == "fraktur" else "latin-print"
            prod = "hybrid"
            if hand == "kurrent":
                conflicts.append("Kurrent hand on a printed form: a rare class, check")
        elif cs == "cyrillic-as-latin":
            script = "cyrillic-print"
            prod = "hybrid"
            if hand == "latin-cursive":
                conflicts.append("Cyrillic print with a Latin hand: check")
        else:
            script = hand
        if hand == "latin-cursive" and vl in _cyrillic_langs():
            conflicts.append(f"Latin cursive with language {vl}: probably Cyrillic cursive")
    elif vs in PRINT:
        # Print against print: trust the model; the cheap layer demonstrably
        # does not see bilingualism or later Cyrillic print.
        script = vs
        # The exception is Fraktur. In our experiments most "model fraktur /
        # cheap latin-print" disagreements were model errors: Antiqua and
        # grotesque type on forms (German official documents moved from
        # Fraktur to Antiqua in 1941), with only a few partial hits
        # (bilingual booklets with Fraktur headings). Real Fraktur leaves
        # characteristic garbage in the scanner's OCR, so without that
        # fingerprint we accept Antiqua. The cost of an error is low: the
        # printed part of a form is a template; the value of the sheet is in
        # the handwritten fill-in.
        fr = (r["cheap_fraktur"] or 0.0)
        if vs == "fraktur" and cs == "latin-print" and fr < 0.3:
            script = "latin-print"
            notes.append(f"model saw Fraktur, OCR reads clean Latin "
                         f"(Fraktur fingerprint {fr:.2f}): accepted Antiqua")
        hand = "unknown" if hw else None
        if hw and prod not in ("hybrid",):
            prod = "hybrid"
        if cs == "handwritten-or-illegible":
            conflicts.append("text layer is empty but the model sees print: check")
    else:
        script = cs

    cl = r["language"]
    lang = vl if vl not in (None, "unknown") else cl
    # "<code>" and "<code>-latin" (the same language in Latin letters) agree.
    compatible = (str(cl).removesuffix("-latin") == str(vl).removesuffix("-latin"))
    if (cl not in ("unknown", "de-or-pl", "pl-or-de") and not str(cl).startswith("mixed")
            and vl not in (None, "unknown", "mixed") and vl != cl and not compatible):
        conflicts.append(f"language: cheap {cl} / vision {vl}")

    conf = 0.4 if conflicts else 0.75
    return {"script": script, "hand_script": hand, "language": lang,
            "production": prod, "confidence": conf,
            "origin": "vlm" if conflicts else "both",
            "conflict": "; ".join(conflicts) or None,
            "note": "; ".join(notes) or None}


def merge_layers(conn: sqlite3.Connection) -> dict:
    """Merge the cheap and visual layers into the final label. Human decisions are left alone."""
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class_final (
        sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script     TEXT, language TEXT, production TEXT, doc_type TEXT,
        confidence REAL NOT NULL,
        origin     TEXT NOT NULL,
        conflict   TEXT)""")
    cols = {x[1] for x in conn.execute("PRAGMA table_info(sheet_class_final)")}
    for col in ("hand_script", "note"):
        if col not in cols:
            conn.execute(f"ALTER TABLE sheet_class_final ADD COLUMN {col} TEXT")

    human = {x[0] for x in conn.execute(
        "SELECT sheet_id FROM sheet_class_final WHERE origin = 'human'")}
    rows = conn.execute("""
        SELECT c.*, v.script vs, v.language vl, v.production vp,
               v.has_handwriting vhw,
               CAST(json_extract(c.raw, '$.fraktur') AS REAL) AS cheap_fraktur
          FROM sheet_class c
          LEFT JOIN sheet_class_vlm v ON v.sheet_id = c.sheet_id
    """).fetchall()

    stats = {"both": 0, "cheap": 0, "vlm": 0, "conflict": 0, "hybrid": 0}
    for r in rows:
        if r["source"] == "human" or r["sheet_id"] in human:
            continue
        if r["vs"] is None:
            m = {"script": r["script"], "hand_script": None, "language": r["language"],
                 "production": r["production"],
                 "confidence": min(r["script_conf"] or 0, r["language_conf"] or 0),
                 "origin": "cheap", "conflict": None, "note": None}
            stats["cheap"] += 1
        else:
            m = _merge_row(r)
            stats["conflict" if m["conflict"] else "both"] += 1
            stats["hybrid"] += m["production"] == "hybrid"
        conn.execute(
            "INSERT OR REPLACE INTO sheet_class_final (sheet_id, script, hand_script,"
            " language, production, doc_type, confidence, origin, conflict, note)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (r["sheet_id"], m["script"], m["hand_script"], m["language"], m["production"],
             r["doc_type"], round(m["confidence"], 2), m["origin"], m["conflict"], m["note"]))
    conn.commit()
    return stats
