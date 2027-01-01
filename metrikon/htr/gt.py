"""Ground-truth line sample and transcription cards with a draft.

Cards come with a draft: a human corrects the machine's guess rather than
typing from scratch. The method has a known flaw — a draft nudges the human
towards its own errors, so the engine that produced the draft looks better in
a comparison than it is. That is why a share of lines (NO_DRAFT_SHARE) goes
without a draft: comparing an engine's errors on lines with and without its
draft shows whether there is a bias.

Groups are by SHEET class, because there is no line class yet. On a printed
form filled in by hand a line may be print or handwriting, so the operator
marks on the card what this particular line is written in. Those labels are
later used to route lines of hybrid sheets too.

Groups and line kinds are by script, not by archive: the same set works for
any collection of parish registers, civil records, forms and receipts. The
engine that drafts each group can be overridden in the config
(``[gt] draft_engines``).
"""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
from pathlib import Path

import cv2

from ..config import cfg
from ..db import DATA
from ..lines import LINES, crop_line, line_box
from . import engines
from .bench import _tess_lang

PER_GROUP = 30
NO_DRAFT_SHARE = 0.2
SEED = 1898
MIN_LINE_PX = 350        # shorter ones are fragments and signatures; comparisons on them are noisy

# Per-group override of the draft engine, e.g. { latin-cursive = "trocr-pl-metrical" }.
_DRAFT = cfg("gt", "draft_engines", {}) or {}

# (group, label, condition on the sheet class, draft engine, Tesseract language, lines per sheet)
GROUPS = [
    # The draft comes from a model fine-tuned on the archive's own lines
    # (finetune.py, or an optional pretrained LoRA adapter) rather than a
    # general model: in our experiments it was clearly closer on held-out
    # lines, and in words even more so. The closer the draft, the faster the
    # operator corrects it — and labelling speed is usually the bottleneck of
    # the whole project. Until an adapter exists the draft falls back to its
    # base model (see DRAFT_FALLBACK).
    ("latin-cursive", "Latin-script handwriting",
     "COALESCE(f.hand_script, f.script) = 'latin-cursive' AND f.production = 'manuscript'",
     _DRAFT.get("latin-cursive", "trocr-pl-ft"), None, 3),
    ("cyrillic-cursive", "Cyrillic handwriting",
     "(f.script = 'cyrillic-cursive' OR f.hand_script = 'cyrillic-cursive')",
     _DRAFT.get("cyrillic-cursive", "trocr-cyrillic"), None, 3),
    # A class with no usable engine yet is best labelled WITHOUT a draft: it
    # gives the most reliable measurement (no draft bias at all), but it is a
    # dead end for fine-tuning if it stays the only source of lines. Once an
    # engine is chosen by measurement, new cards go with its draft and become
    # training material, while the draft-free lines stay an untouched yardstick.
    ("kurrent", "German Kurrent",
     # 15 lines per sheet rather than 3: Kurrent is usually rare in an
     # archive, and spreading over sheets gains nothing when the few sheets
     # are the whole class.
     "(f.script = 'kurrent' OR f.hand_script = 'kurrent')",
     _DRAFT.get("kurrent", "trocr-kurrent"), None, 15),
    ("latin-print", "Latin-script print", "f.script = 'latin-print'",
     _DRAFT.get("latin-print", "tesseract"), "by-lang", 2),
    ("fraktur", "Fraktur (blackletter)", "f.script = 'fraktur'",
     _DRAFT.get("fraktur", "tesseract"), "deu+frk", 4),
    ("cyrillic-print", "Cyrillic print", "f.script = 'cyrillic-print'",
     _DRAFT.get("cyrillic-print", "tesseract"), "ukr+rus", 3),
    # Hybrids: printed forms filled in by hand. They can be a large part of an
    # archive. The sheet script is known but the hand is not
    # (hand_script = 'unknown'), so COALESCE(hand_script, script) matches no
    # routing key and the line takes the fallback path — Tesseract by
    # language. That is right for the printed lines of a form and wrong for
    # the handwritten entries, but which are which is unknown. The condition
    # repeats exactly what makes the router choose the fallback (see run.py:
    # _route), so the ground truth measures the actual path rather than a
    # neighbouring one. The draft is the same Tesseract that runs there.
    ("hybrid", "Printed form filled in by hand",
     "COALESCE(f.hand_script, f.script) NOT IN ('latin-cursive','cyrillic-cursive',"
     "'kurrent','latin-print','fraktur','cyrillic-print')",
     _DRAFT.get("hybrid", "tesseract"), "by-lang", 2),
]
# A sampling group is not the same as a line kind. 'hybrid' describes the
# SHEET (a form filled in by hand), while the operator on the card names what
# the LINE ITSELF is written in, and there is no "hybrid" line: it is either
# printed or handwritten. So this group must not be in the list of choices —
# otherwise it would also get into the route (run.py: _operator_kinds), which
# has no 'hybrid' key.
SHEET_ONLY_GROUPS = {"hybrid"}
LINE_KINDS = [g[0] for g in GROUPS if g[0] not in SHEET_ONLY_GROUPS] + ["mixed", "none"]
LINE_KIND_LABELS = [[g[0], g[1]] for g in GROUPS if g[0] not in SHEET_ONLY_GROUPS] + [
    ["mixed", "print and handwriting in one line"], ["none", "no text / not a line"]]

# A fine-tuned adapter exists only after `finetune` (or after downloading one
# of the optional pretrained adapters). Until then the draft comes from the
# base model the adapter sits on, instead of failing the whole card build.
DRAFT_FALLBACK = {
    "trocr-pl-ft": "trocr-pl-metrical",
    "trocr-pl-ft-pseudo": "trocr-pl-metrical",
    "trocr-kurrent-ft": "trocr-kurrent",
    "trocr-ukr-ft": "trocr-ukr-rukopys",
}


def _draft_engine(engine: str | None) -> str | None:
    """The engine that will actually draft: the configured one, or its base."""
    if not engine or engine == "tesseract":
        return engine
    try:
        if engines.available(engine):
            return engine
    except KeyError:
        pass
    fb = DRAFT_FALLBACK.get(engine)
    return fb if fb and engines.available(fb) else engine


def _length(baseline: str) -> float:
    b = json.loads(baseline)
    return ((b[-1][0] - b[0][0]) ** 2 + (b[-1][1] - b[0][1]) ** 2) ** 0.5


def sample(conn: sqlite3.Connection, per_group: int = PER_GROUP,
           groups: list[str] | None = None) -> dict[str, list[dict]]:
    """Lines for ground truth: different sheets, long enough, not yet queued.

    `groups` narrows the selection to the named groups. Needed for top-ups:
    after the first round the line kind comes from the operator's answer, not
    from the sampling group, and a group may fall short of its class — then we
    top up just that group without touching the rest.
    """
    taken = {r[0] for r in conn.execute(
        "SELECT target FROM review_task WHERE kind = 'transcribe'")}
    used: set[str] = set()
    out: dict[str, list[dict]] = {}
    rng = random.Random(SEED)
    for group, _label, cond, _eng, _lang, per_sheet in GROUPS:
        if groups and group not in groups:
            continue
        rows = conn.execute(
            "SELECT l.id, l.sheet_id, l.baseline, f.language, f.script FROM seg_line l"
            "  JOIN sheet_class_final f ON f.sheet_id = l.sheet_id"
            f" WHERE {cond} ORDER BY l.id").fetchall()
        by_sheet: dict[str, list] = {}
        for r in rows:
            if r["id"] in taken or r["id"] in used or _length(r["baseline"]) < MIN_LINE_PX:
                continue
            by_sheet.setdefault(r["sheet_id"], []).append(r)
        sheets = sorted(by_sheet)
        rng.shuffle(sheets)
        picked: list[dict] = []
        # Round-robin: first one line from every sheet, then a second — so the
        # sample covers as many documents as possible rather than a few long ones.
        for rnd in range(per_sheet):
            for s in sheets:
                if len(picked) >= per_group:
                    break
                cand = by_sheet[s]
                rng.shuffle(cand) if rnd == 0 else None
                if rnd < len(cand):
                    r = cand[rnd]
                    # What to pre-fill in the "what is this line written in"
                    # field. For groups named after a line kind the answer is
                    # the group itself. Hybrids have no line kind, so we offer
                    # the sheet script: on a form most lines are printed, and
                    # the operator corrects the handwritten ones. Without this
                    # the front end would silently pre-fill the first option
                    # of the list — and skew the whole sample.
                    guess = group if group in LINE_KINDS else r["script"]
                    if guess not in LINE_KINDS:
                        guess = "latin-print"   # on forms, print usually dominates
                    picked.append({"line_id": r["id"], "sheet_id": r["sheet_id"],
                                   "language": r["language"], "guess": guess})
        used.update(p["line_id"] for p in picked)
        out[group] = picked
    return out


def _drawing_path(conn: sqlite3.Connection, folder: str, line_ids: list[str]) -> Path:
    """Where a page with frames around these lines is cached. The name depends on where the
    lines lie: after a sheet is segmented anew an id can belong to another line, and the cards
    made before keep the picture they were made with."""
    places = [tuple(r) for r in conn.execute(
        "SELECT l.id, l.boundary, o.image_path FROM seg_line l"
        "  JOIN sheet_orientation o ON o.sheet_id = l.sheet_id"
        f" WHERE l.id IN ({','.join('?' * len(line_ids))}) ORDER BY l.id", line_ids)]
    key = hashlib.sha256(json.dumps(places).encode()).hexdigest()[:12]
    return LINES / folder / f"{line_ids[0].replace('/', '__')}__{len(line_ids)}__{key}.jpg"


def _add_card(conn: sqlite3.Connection, target: str, payload: dict, leverage: float) -> int:
    """Put a transcription card into the queue (0 if the line has one). Every line on it is
    stored with its place on the sheet: that is how the answer finds its line again when the
    numbers have changed (human.py)."""
    shown = payload["lines"] if payload.get("block") else [payload]
    for line in shown:
        row = conn.execute("SELECT boundary FROM seg_line WHERE id = ?",
                           (line.get("line_id", target),)).fetchone()
        line["box"] = line_box(row["boundary"])
    return conn.execute(
        "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
        " VALUES ('transcribe', ?, ?, ?)",
        (target, json.dumps(payload, ensure_ascii=False), leverage)).rowcount


def context_image(conn: sqlite3.Connection, line_id: str) -> Path:
    """A piece of the page around the line, with a frame — to read it in context."""
    out = _drawing_path(conn, "ctx", [line_id])
    if out.exists():
        return out
    row = conn.execute(
        "SELECT l.boundary, o.image_path FROM seg_line l JOIN sheet_orientation o"
        " ON o.sheet_id = l.sheet_id WHERE l.id = ?", (line_id,)).fetchone()
    img = cv2.imread(str(DATA / row["image_path"]))
    import numpy as np
    poly = np.array(json.loads(row["boundary"]), np.int32)
    x, y, w, h = cv2.boundingRect(poly)
    y0, y1 = max(0, y - 2 * h - 10), min(img.shape[0], y + 3 * h + 10)
    x0, x1 = max(0, x - 40), min(img.shape[1], x + w + 40)
    crop = img[y0:y1, x0:x1].copy()
    cv2.rectangle(crop, (x - x0 - 4, y - y0 - 4), (x - x0 + w + 4, y - y0 + h + 4),
                  (40, 90, 220), 2)
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), crop, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return out


def build_cards(conn: sqlite3.Connection, per_group: int = PER_GROUP,
                progress=None, groups: list[str] | None = None,
                no_draft_share: float = NO_DRAFT_SHARE) -> dict:
    """`no_draft_share` is the share of lines deliberately left without a draft.

    These lines are the only yardstick shared by all candidates: the drafting
    engine measured on its own lines measures a human agreeing with the
    machine, not reading. At 0.2 there were only a handful of them per class,
    too few to tell an engine from chance — raise it when that happens.
    """
    picks = sample(conn, per_group, groups)
    rng = random.Random(SEED + 1)
    line_kinds = LINE_KIND_LABELS
    cache: dict = {}
    stats = {g: 0 for g in picks}
    for group, _label, _cond, engine, lang, _ps in GROUPS:
        items = picks.get(group, [])
        if not items:
            continue
        engine = _draft_engine(engine)
        for it in items:
            it["crop"] = crop_line(conn, it["line_id"], cache)
            it["ctx"] = context_image(conn, it["line_id"])
            it["draft_engine"] = engine if (engine and rng.random() >= no_draft_share) else None
        drafted = [it for it in items if it["draft_engine"]]
        texts: dict[str, str] = {}
        if engine == "tesseract":
            by_lang: dict[str, list] = {}
            for it in drafted:
                # A group without a Tesseract language (a configured override)
                # reads by the sheet language, like "by-lang".
                lg = _tess_lang(it["language"]) if lang in ("by-lang", None) else lang
                by_lang.setdefault(lg, []).append(it["crop"])
            for lg, paths in by_lang.items():
                texts.update(engines.run("tesseract", paths, lang=lg))
        elif engine and drafted:
            texts = engines.run(engine, [it["crop"] for it in drafted])
        if progress:
            progress(group, len(items))

        for rank, it in enumerate(items):
            sheet = conn.execute(
                "SELECT d.filename, d.folder FROM sheet s JOIN document d"
                " ON d.id = s.document_id WHERE s.id = ?", (it["sheet_id"],)).fetchone()
            payload = {
                "transcribe": True,
                "question": "Transcribe the highlighted line exactly as written",
                "document": sheet["filename"], "folder": sheet["folder"],
                "images": [str(Path(it["crop"]).relative_to(DATA))],
                "context": str(Path(it["ctx"]).relative_to(DATA)),
                "draft": texts.get(str(it["crop"]), "") if it["draft_engine"] else "",
                "draft_engine": it["draft_engine"],
                "group": group,
                "line_kind": it.get("guess", group),
                "line_kinds": line_kinds,
                "hint": " ".join(filter(None, [
                    ("The draft was produced by a machine — correct all of it."
                     if it["draft_engine"]
                     else "There is no draft: type the line yourself."),
                    ("This is a printed form filled in by hand: the line may be "
                     "printed or handwritten. Check the \"written in\" field — it "
                     "decides which engine will read lines like this from now on."
                     if group == "hybrid" else ""),
                ])),
            }
            stats[group] += _add_card(conn, it["line_id"], payload, 40.0 - rank)
        conn.commit()
    return stats


# ── One card per block of lines ──────────────────────────────────────────────
#
# Labelling line by line is too slow: every card needs its own reading into
# the context — where this is on the page, what the document is about — while
# the correction itself takes a few seconds. The overhead is larger than the
# work, and labelling speed becomes the bottleneck of the whole project.
#
# A block gives the same context once per dozen lines. But the line ↔ text
# correspondence must be kept: without it fine-tuning has nothing to learn
# from. So a single field for the whole sheet will not do — under the shared
# image there is a list of lines, each with its own crop, field and kind.

BLOCK_LINES = 12


def block_image(conn: sqlite3.Connection, line_ids: list[str], force: bool = False) -> Path:
    """The sheet area from the first line of the block to the last, with frames.

    Other lines of the sheet that fall into the area get a thin grey frame
    without a number: on tabular sheets the block's lines are scattered, and
    without it the text of neighbouring cards looked "unrecognised".
    """
    import numpy as np
    out = _drawing_path(conn, "blk", line_ids)
    if out.exists() and not force:
        return out
    rows = conn.execute(
        "SELECT l.id, l.boundary, o.image_path FROM seg_line l"
        "  JOIN sheet_orientation o ON o.sheet_id = l.sheet_id"
        f" WHERE l.id IN ({','.join('?' * len(line_ids))})", line_ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    img = cv2.imread(str(DATA / rows[0]["image_path"]))
    boxes = [cv2.boundingRect(np.array(json.loads(by_id[i]["boundary"]), np.int32))
             for i in line_ids if i in by_id]
    x0 = max(0, min(b[0] for b in boxes) - 40)
    x1 = min(img.shape[1], max(b[0] + b[2] for b in boxes) + 40)
    y0 = max(0, min(b[1] for b in boxes) - 20)
    y1 = min(img.shape[0], max(b[1] + b[3] for b in boxes) + 20)
    crop = img[y0:y1, x0:x1].copy()
    sheet = conn.execute("SELECT sheet_id FROM seg_line WHERE id = ?", (line_ids[0],)).fetchone()[0]
    for (b,) in conn.execute("SELECT boundary FROM seg_line WHERE sheet_id = ? AND id NOT IN"
                             f" ({','.join('?' * len(line_ids))})", (sheet, *line_ids)):
        x, y, w, h = cv2.boundingRect(np.array(json.loads(b), np.int32))
        if x + w < x0 or x > x1 or y + h < y0 or y > y1:
            continue
        cv2.rectangle(crop, (x - x0 - 2, y - y0 - 2), (x - x0 + w + 2, y - y0 + h + 2),
                      (150, 150, 150), 1)
    for k, (x, y, w, h) in enumerate(boxes, 1):
        cv2.rectangle(crop, (x - x0 - 3, y - y0 - 3), (x - x0 + w + 3, y - y0 + h + 3),
                      (40, 90, 220), 2)
        cv2.putText(crop, str(k), (max(0, x - x0 - 34), y - y0 + h),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (40, 90, 220), 2)
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), crop, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return out


def page_image(conn: sqlite3.Connection, line_ids: list[str], force: bool = False) -> Path:
    """The whole page with numbered line frames — to see the neighbours.

    A card that shows only the line itself is not enough when the value the
    operator needs sits on a neighbouring line: the block_image area is too
    narrow for that.
    """
    import numpy as np
    out = _drawing_path(conn, "page", line_ids)
    if out.exists() and not force:
        return out
    rows = conn.execute(
        "SELECT l.id, l.boundary, o.image_path FROM seg_line l"
        "  JOIN sheet_orientation o ON o.sheet_id = l.sheet_id"
        f" WHERE l.id IN ({','.join('?' * len(line_ids))})", line_ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    img = cv2.imread(str(DATA / rows[0]["image_path"]))
    th = max(3, img.shape[1] // 400)
    for k, i in enumerate(line_ids, 1):
        if i not in by_id:
            continue
        x, y, w, h = cv2.boundingRect(np.array(json.loads(by_id[i]["boundary"]), np.int32))
        cv2.rectangle(img, (x - 4, y - 4), (x + w + 4, y + h + 4), (40, 90, 220), th)
        cv2.putText(img, str(k), (max(0, x - 18 * th), y + h), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6 * th, (40, 90, 220), th)
    k = 2000 / max(img.shape[:2])
    if k < 1:
        img = cv2.resize(img, (int(img.shape[1] * k), int(img.shape[0] * k)))
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return out


def blocked_lines(conn: sqlite3.Connection) -> set[str]:
    """Lines already handed out on cards — both single and inside blocks."""
    taken = set()
    for target, payload in conn.execute(
            "SELECT target, payload FROM review_task WHERE kind = 'transcribe'"):
        taken.add(target)
        try:
            p = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            continue
        for ln in p.get("lines") or []:
            taken.add(ln["line_id"])
    # Lines with model labels (pseudo_label) are handed out too: their cards
    # were removed from the queue because those labels are trusted without
    # correction.
    try:
        taken |= {r[0] for r in conn.execute("SELECT line_id FROM pseudo_label")}
    except sqlite3.OperationalError:
        pass
    return taken


def build_blocks(conn: sqlite3.Connection, group: str, n_blocks: int = 5,
                 per_block: int = BLOCK_LINES, progress=None,
                 draft: str | None = None) -> int:
    """Block cards for one group. Lines are taken ADJACENT, in reading order:
    adjacency is what gives the context the block exists for.

    `draft="cloud-block"` takes the draft from the cloud VLM reading the whole
    block at once (cloud.transcribe_block) instead of the group's engine.
    """
    spec = {g[0]: g for g in GROUPS}[group]
    _g, _label, cond, engine, lang, _ps = spec
    engine = _draft_engine(engine)
    taken = blocked_lines(conn)
    rows = conn.execute(
        "SELECT l.id, l.sheet_id, l.ordinal, l.baseline, f.language, f.script"
        "  FROM seg_line l JOIN sheet_class_final f ON f.sheet_id = l.sheet_id"
        f" WHERE {cond} ORDER BY l.sheet_id, l.ordinal").fetchall()
    by_sheet: dict[str, list] = {}
    for r in rows:
        if r["id"] in taken or _length(r["baseline"]) < MIN_LINE_PX:
            continue
        by_sheet.setdefault(r["sheet_id"], []).append(r)

    # The longest adjacent runs — from the richest sheets: that way a block
    # really is a piece of a page rather than a set of fragments.
    runs: list[list] = []
    for sheet, items in by_sheet.items():
        run: list = []
        for r in items:
            if run and r["ordinal"] != run[-1]["ordinal"] + 1:
                if len(run) >= 4:
                    runs.append(run)
                run = []
            run.append(r)
            if len(run) >= per_block:
                runs.append(run)
                run = []
        if len(run) >= 4:
            runs.append(run)
    # Taking the longest runs means simply taking the richest sheets. Once the
    # disagreement of two engines has been computed (run.run_second), there is
    # a better criterion: take where the engines DISAGREED. In our experiments
    # on ground truth, lines with high agreement had a true CER several times
    # lower than lines with low agreement. So disagreement points exactly at
    # the hard lines, and labelling them pays off more — on the easy ones the
    # model is right anyway, and it learns from its mistakes.
    #
    # Disagreement is AVERAGED over the block and capped: a VLM on short lines
    # sometimes writes whole paragraphs (disagreement far above the meaningful
    # limit of 1), and without a cap the selection would drift to the lines
    # where it went off the rails rather than to the hard ones.
    agr = {r[0]: min(r[1], 1.5) for r in conn.execute(
        "SELECT line_id, agreement FROM line_text WHERE agreement IS NOT NULL")}
    if agr:
        def hardness(run):
            v = [agr[r["id"]] for r in run if r["id"] in agr]
            return (sum(v) / len(v)) if v else 0.0
        # Length is NOT a second sort key but a threshold. Sorting by the pair
        # (disagreement, length) produced four-line blocks: a short hard run
        # beats a long average one, and the block is left in name only. So
        # first drop the too-short ones, then take the hardest of the full ones.
        long_enough = [r for r in runs if len(r) >= max(6, int(per_block * 0.6))]
        short = [r for r in runs if r not in long_enough]
        long_enough.sort(key=hardness, reverse=True)
        short.sort(key=hardness, reverse=True)
        # There may be fewer long runs than requested — then top up with
        # shorter ones rather than silently returning fewer.
        runs = long_enough + short
    else:
        runs.sort(key=len, reverse=True)
    runs = runs[:n_blocks]

    cache: dict = {}
    created = 0
    for run in runs:
        ids = [r["id"] for r in run]
        crops = [crop_line(conn, i, cache) for i in ids]
        texts: dict[str, str] = {}
        draft_engine = engine
        if draft == "cloud-block":
            # Draft from the cloud VLM reading the whole block
            # (cloud.transcribe_block): in our experiments on Latin cursive
            # the operator had to fix about a third of the words instead of
            # half. On a refusal or a line shift the draft becomes the text
            # already in the database.
            from .. import cloud
            ctx = block_image(conn, ids)
            out = cloud.transcribe_block(ctx, len(ids))
            if out is not None:
                texts = {str(cp): t for cp, t in zip(crops, out)}
                draft_engine = f"cloud:{cloud.model()}"
            else:
                texts = {str(cp): (conn.execute("SELECT text FROM line_text WHERE line_id = ?",
                                                (i,)).fetchone() or [""])[0]
                         for i, cp in zip(ids, crops)}
                draft_engine = "line_text"
        elif engine:
            if engine == "tesseract":
                by_lang: dict[str, list] = {}
                for r, cp in zip(run, crops):
                    lg = _tess_lang(r["language"]) if lang in ("by-lang", None) else lang
                    by_lang.setdefault(lg, []).append(cp)
                for lg, paths in by_lang.items():
                    texts.update(engines.run("tesseract", paths, lang=lg))
            else:
                texts = engines.run(engine, crops)
        guess = group if group in LINE_KINDS else (run[0]["script"] or "latin-print")
        if guess not in LINE_KINDS:
            guess = "latin-print"
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d"
            " ON d.id = s.document_id WHERE s.id = ?", (run[0]["sheet_id"],)).fetchone()
        payload = {
            "block": True,
            "question": f"Transcribe {len(ids)} lines of this page",
            "document": sheet["filename"], "folder": sheet["folder"],
            "context": str(block_image(conn, ids).relative_to(DATA)),
            "group": group,
            "line_kinds": LINE_KIND_LABELS,
            "lines": [{
                "line_id": r["id"],
                "crop": str(Path(cp).relative_to(DATA)),
                "draft": texts.get(str(cp), ""),
                "draft_engine": draft_engine,
                "line_kind": guess,
            } for r, cp in zip(run, crops)],
            "hint": ("Correct only what the machine misread. "
                     "An empty field = the line stays as it is."),
        }
        created += _add_card(conn, ids[0], payload, 60.0)
        # Commit after EVERY block: with a cloud draft, seconds of network
        # waiting pass between inserts, and an open transaction would keep
        # the database locked — a parallel cloud run would then fail with
        # "database is locked".
        conn.commit()
        if progress:
            progress(f"{group}: block of {len(ids)} lines from {run[0]['sheet_id']}")
    conn.commit()
    return created


def build_kind_blocks(conn: sqlite3.Connection, kind: str, per_block: int = BLOCK_LINES,
                      progress=None) -> int:
    """ALL not yet labelled lines of a class — into block cards, for manual reading.

    Unlike build_blocks this is not a sample but full coverage: for a small
    class that no model reads well enough (Kurrent is a typical case), it can
    be cheaper to transcribe every line by hand than to keep correcting the
    machine.

    The class comes from the LINE (line_text.kind), not the sheet: lines of
    one kind also occur on sheets of another script. The draft is the text
    already in the database, so nothing has to be computed and the cards can
    be created right on the hub.
    """
    from .bench import ground_truth
    skip = set(blocked_lines(conn)) | {g["line_id"] for g in ground_truth(conn)}
    skip |= {r[0] for r in conn.execute(
        "SELECT target FROM review_task WHERE kind = 'transcribe'")}
    rows = [r for r in conn.execute(
        "SELECT l.id, l.sheet_id, l.ordinal, t.text, t.engine FROM line_text t"
        "  JOIN seg_line l ON l.id = t.line_id WHERE t.kind = ?"
        " ORDER BY l.sheet_id, l.ordinal", (kind,)).fetchall() if r["id"] not in skip]
    runs: list[list] = []
    run: list = []
    for r in rows:
        if run and (r["sheet_id"] != run[-1]["sheet_id"]
                    or r["ordinal"] != run[-1]["ordinal"] + 1
                    or len(run) >= per_block):
            runs.append(run)
            run = []
        run.append(r)
    if run:
        runs.append(run)
    cache: dict = {}
    created = 0
    for run in runs:
        ids = [r["id"] for r in run]
        crops = [crop_line(conn, i, cache) for i in ids]
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d"
            " ON d.id = s.document_id WHERE s.id = ?", (run[0]["sheet_id"],)).fetchone()
        payload = {
            "block": True,
            "question": f"Transcribe {len(ids)} lines of this page",
            "document": sheet["filename"], "folder": sheet["folder"],
            "context": str(block_image(conn, ids).relative_to(DATA)),
            "group": kind,
            "line_kinds": LINE_KIND_LABELS,
            "lines": [{"line_id": r["id"], "crop": str(Path(cp).relative_to(DATA)),
                       "draft": r["text"] or "", "draft_engine": r["engine"],
                       "line_kind": kind} for r, cp in zip(run, crops)],
            "hint": ("Correct only what the machine misread. "
                     "An empty field = the line stays as it is."),
        }
        created += _add_card(conn, ids[0], payload, 60.0)
        if progress:
            progress(f"{kind}: block of {len(ids)} lines from {run[0]['sheet_id']}")
    conn.commit()
    return created


# Marker of the set the class engine is chosen on. Lines of this set have NO
# draft and never go into training — neither themselves nor their documents
# (finetune.dataset drops training lines from the same documents).
EVAL_UNSEEN = "unseen"


def doc_of(line_id: str) -> str:
    """The line's document: 'folder/name' — the first two parts of line_id."""
    return "/".join(line_id.split("/")[:2])


def build_eval_blocks(conn: sqlite3.Connection, kind: str, n_blocks: int = 10,
                      per_block: int = BLOCK_LINES, seed: int = 20261012,
                      progress=None, doc_like: str | None = None) -> int:
    """Evaluation set: blocks WITHOUT a draft from documents where nothing is labelled yet.

    Why: draft-free lines are an honest yardstick only if their documents were
    never seen in training — otherwise the model already knows the hand. Also,
    labelled lines tend to cluster in a few document types (contracts, long
    manuscript entries), while the archive may be dominated by others (ledgers,
    receipts, forms). A CER measured on the former describes those types, not
    the archive.

    The selection is proportional to the archive: a random line of the class
    from unlabelled documents → the adjacent run around it, at most one block
    per document. `doc_like` picks a block from a specific kind of document
    when chance has missed a large kind. There is deliberately no draft: any
    draft pulls the human towards its own reading, and the engine that gave
    it would look better. Only a human is the reference here — a strong cloud
    VLM can invent plausible surnames on cursive, so its text cannot serve as
    ground truth.
    """
    touched = set(blocked_lines(conn))
    used_docs = {doc_of(i) for i in touched if "/" in i and not i.startswith("lines/")}
    used_docs |= {"/".join(i[6:].split("__")[:2]) for i in touched if i.startswith("lines/")}
    rows = conn.execute(
        "SELECT l.id, l.sheet_id, l.ordinal, l.baseline FROM line_text t"
        "  JOIN seg_line l ON l.id = t.line_id WHERE t.kind = ?"
        " ORDER BY l.sheet_id, l.ordinal", (kind,)).fetchall()
    # No MIN_LINE_PX threshold here on purpose: with it, ledgers and receipts
    # never get picked — their lines are table cells, often well under 100 px.
    # Yet such documents can be most of an archive. Only crumbs are dropped.
    rows = [r for r in rows if doc_of(r["id"]) not in used_docs
            and _length(r["baseline"]) >= 40
            and (doc_like is None or doc_like in doc_of(r["id"]))]
    by_sheet: dict[str, list] = {}
    for r in rows:
        by_sheet.setdefault(r["sheet_id"], []).append(r)

    def run_around(r) -> list:
        items = by_sheet[r["sheet_id"]]
        i = next(k for k, x in enumerate(items) if x["id"] == r["id"])
        lo = i
        while lo > 0 and items[lo - 1]["ordinal"] == items[lo]["ordinal"] - 1 \
                and i - lo + 1 < per_block:
            lo -= 1
        run = [items[lo]]
        for x in items[lo + 1:]:
            if x["ordinal"] != run[-1]["ordinal"] + 1 or len(run) >= per_block:
                break
            run.append(x)
        return run

    rng = random.Random(seed)
    order = rows[:]
    rng.shuffle(order)
    runs, docs = [], set()
    for r in order:
        if len(runs) >= n_blocks:
            break
        d = doc_of(r["id"])
        if d in docs:
            continue
        run = run_around(r)
        if len(run) < 4:
            continue
        runs.append(run)
        docs.add(d)

    cache: dict = {}
    created = 0
    for run in runs:
        ids = [r["id"] for r in run]
        crops = [crop_line(conn, i, cache) for i in ids]
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d"
            " ON d.id = s.document_id WHERE s.id = ?", (run[0]["sheet_id"],)).fetchone()
        payload = {
            "block": True,
            "eval_set": EVAL_UNSEEN,
            "question": f"Transcribe {len(ids)} lines of this page",
            "document": sheet["filename"], "folder": sheet["folder"],
            "context": str(block_image(conn, ids).relative_to(DATA)),
            "group": kind,
            "line_kinds": LINE_KIND_LABELS,
            "lines": [{"line_id": i, "crop": str(Path(cp).relative_to(DATA)),
                       "draft": "", "draft_engine": None, "line_kind": kind}
                      for i, cp in zip(ids, crops)],
            "hint": ("Evaluation block: there is no draft on purpose. Transcribe "
                     "every line from the sheet; mark anything illegible as [?]."),
        }
        created += _add_card(conn, ids[0], payload, 70.0)
        conn.commit()
        if progress:
            progress(f"{kind}: evaluation block of {len(ids)} lines from {run[0]['sheet_id']}")
    return created


def build_doubtful_short(conn: sqlite3.Connection, kind: str, engine: str,
                         min_disagree: float = 0.7, max_lines: int = 3,
                         progress=None) -> int:
    """Cards for people: short doubtful fragments that a second cloud pass skips.

    Doubtful blocks (disagreement of two readings > 0.7) are split: full
    blocks are re-read by the stronger cloud model with the page as context,
    while fragments of 1–3 lines (mostly cells of ledgers and receipts) go to
    people on the web: without context the model is weak on them, and a human
    does such a card in seconds. The limit is the same as in cloud.run_blocks
    (min_lines=4), so no line goes to both.

    The draft is the text currently in the database: correcting is faster
    than typing.
    """
    taken = blocked_lines(conn)
    rows = conn.execute(
        "SELECT t.line_id, t.text, t.engine, t.agreement, l.sheet_id, l.ordinal"
        "  FROM line_text t JOIN seg_line l ON l.id = t.line_id"
        " WHERE t.kind = ? AND t.engine = ? ORDER BY l.sheet_id, l.ordinal",
        (kind, engine)).fetchall()
    runs: list[list] = []
    run: list = []
    for r in rows:
        if run and (r["sheet_id"] != run[-1]["sheet_id"]
                    or r["ordinal"] != run[-1]["ordinal"] + 1 or len(run) >= BLOCK_LINES):
            runs.append(run)
            run = []
        run.append(r)
    if run:
        runs.append(run)

    def mean_dis(b):
        v = [min(r["agreement"], 1.5) for r in b if r["agreement"] is not None]
        return sum(v) / len(v) if v else 0.0

    runs = [b for b in runs if len(b) <= max_lines and mean_dis(b) > min_disagree
            and not any(r["line_id"] in taken for r in b)]
    cache: dict = {}
    created = 0
    for run in runs:
        ids = [r["line_id"] for r in run]
        crops = [crop_line(conn, i, cache) for i in ids]
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d"
            " ON d.id = s.document_id WHERE s.id = ?", (run[0]["sheet_id"],)).fetchone()
        payload = {
            "block": True,
            "question": "Transcribe the marked lines of this page",
            "document": sheet["filename"], "folder": sheet["folder"],
            "context": str(block_image(conn, ids).relative_to(DATA)),
            "group": kind,
            "line_kinds": LINE_KIND_LABELS,
            "lines": [{"line_id": r["line_id"], "crop": str(Path(cp).relative_to(DATA)),
                       "draft": r["text"] or "", "draft_engine": r["engine"],
                       "line_kind": kind} for r, cp in zip(run, crops)],
            "hint": ("Correct only what the machine misread. "
                     "Mark anything illegible as [?]."),
        }
        created += _add_card(conn, ids[0], payload, 60.0)
        if progress and created % 20 == 0:
            progress(f"{kind}: {created} cards")
    conn.commit()
    return created
