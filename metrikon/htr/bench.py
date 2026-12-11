"""Engine comparison on ground truth: CER/WER per line kind → a routing proposal.

The line kind comes from the operator's answer ("what is this line written
in"), not from the sampling group: on a printed form filled in by hand, the
"Latin print" group also contains handwritten lines, and measuring a print
engine on them would be unfair.

Two measures for every pair:
- diplomatic: case and punctuation matter;
- soft: lower case, no punctuation, long s = s. This is the one that matters
  for search and name extraction; the diplomatic one is for text editions.

Draft bias. The engine that produced the draft is measured separately on
lines with and without its draft. If it looks noticeably "better" on the
drafted lines, that is not the engine's quality but a human agreeing with
the machine.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path

from ..db import DATA
from . import engines, variants

HTR = DATA / "htr"

# Candidates per line kind. Each is (engine, Tesseract language or None).
CANDIDATES = {
    # trocr-tridis was trained on Latin "cursiva" of the 11th-16th centuries.
    # The period is wrong, but it is the only candidate trained on documentary
    # handwriting rather than modern handwriting or print — worth measuring on
    # the hardest class.
    # kraken-mccatmus is a CTC-type candidate, trained on handwriting of the
    # 16th-21st centuries rather than medieval or modern hands. It has no
    # language model on top, so it should err differently from churro — and
    # in our experiments it was exactly the diversity of errors that paid off
    # in a combination: two engines together read noticeably more words
    # verbatim than either of them alone.
    "latin-cursive": [("churro", None), ("lighton-pl", None), ("trocr-pl-metrical", None),
                      ("tesseract", "pol"), ("trocr-tridis", None),
                      ("kraken-mccatmus", None)],
    "cyrillic-cursive": [("trocr-ukr-rukopys", None), ("trocr-cyrillic", None),
                         ("trocr-kansallis", None), ("churro", None)],
    "kurrent": [("trocr-kurrent", None), ("trocr-kurrent-early", None),
                ("trocr-de-hand", None), ("kraken-kurrent", None), ("churro", None),
                ("trocr-tridis", None)],
    "latin-print": [("tesseract", "by-lang"), ("churro", None)],
    # deu_latf is the tessdata_best model for 19th-century blackletter print;
    # frk is the old legacy one. kraken-kurrent stays on purpose as a control:
    # it is a HANDWRITTEN Kurrent model and must lose on print — if it does
    # not, something is wrong with the sheet classification.
    "fraktur": [("tesseract", "deu_latf"), ("tesseract", "deu+frk"),
                ("churro", None), ("kraken-kurrent", None)],
    "cyrillic-print": [("tesseract", "ukr+rus"), ("churro", None), ("trocr-kansallis", None)],
    # A line where print and handwriting meet: the printed caption of a form
    # and the handwritten entry on the same line. On forms this is a sizeable
    # share of lines. No narrow engine can read it by definition: half of the
    # line is not its kind. So the candidates here are not "the engine for the
    # class" but three different bets: Tesseract as the baseline, a VLM that
    # reads whatever it sees, and a handwriting TrOCR as a lower control.
    "mixed": [("tesseract", "by-lang"), ("churro", None), ("trocr-pl-metrical", None),
              ("qwen3-vl", None)],
}
# The local VLM (qwen3-vl via ollama) is there for classification and is
# measured as a reading engine only on two classes where it could add
# something: the hardest one (latin-cursive) and the one no narrow engine
# can read by definition (mixed). On print there is no need: churro is
# already near-perfect there, and the question is not accuracy but the risk
# of invented text.
CANDIDATES["latin-cursive"].append(("qwen3-vl", None))
# GOT-OCR2.0 and Florence-2 are ~0.7B each and natively supported by
# transformers. Neither has seen historical European handwriting, so
# expectations are modest; they are here mainly as SMALL bases for
# fine-tuning: a 3B model is hard to fine-tune on a 24 GB laptop, while
# these two fit. The measurement tells where fine-tuning starts from, not
# which off-the-shelf model wins.
for _k in ("latin-cursive", "mixed"):
    CANDIDATES[_k] += [("got-ocr2", None), ("florence2", None)]
# Fine-tuned on the archive's own lines (finetune.py), or one of the optional
# pretrained LoRA adapters. Placed next to the base trocr-pl-metrical on
# purpose: the only meaningful question is whether it got better than before
# fine-tuning, and the answer must be readable from one table row.
CANDIDATES["latin-cursive"].append(("trocr-pl-ft", None))
CANDIDATES["latin-cursive"].append(("trocr-pl-ft-pseudo", None))
CANDIDATES["latin-cursive"].append(("churro-ft", None))
CANDIDATES["latin-cursive"].append(("churro-ft-soft", None))
# The fine-tuned Kurrent model sits next to its base trocr-kurrent for the
# same reason: the only question is whether it beats the base.
CANDIDATES["kurrent"].append(("trocr-kurrent-ft", None))
CANDIDATES["cyrillic-cursive"].append(("trocr-ukr-ft", None))
# The cloud VLM is deliberately absent: a full bench is every ground-truth
# line × every image variant, i.e. thousands of paid requests. It is measured
# by a separate small run: `metrikon cloud --bench` (metrikon/cloud.py).


def _norm(s: str, soft: bool) -> str:
    s = unicodedata.normalize("NFC", s or "").replace("ſ", "s")
    s = s.replace("[?]", "")
    s = " ".join(s.split())
    if soft:
        s = re.sub(r"[^\w\s]", "", s.lower())
        s = " ".join(s.split())
    return s


def _lev(a, b) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def error_rates(hyp: str, ref: str, soft: bool = False) -> tuple[float, float]:
    h, r = _norm(hyp, soft), _norm(ref, soft)
    cer = _lev(h, r) / max(len(r), 1)
    wer = _lev(h.split(), r.split()) / max(len(r.split()), 1)
    return cer, wer


def _tess_lang(language: str | None) -> str:
    """Tesseract language for a sheet language ('by-lang' resolution).

    An unknown or unmapped language falls back to the table's 'unknown' entry,
    which follows the archive's languages.
    """
    return (engines.TESS_LANG.get(language or "unknown")
            or engines.TESS_LANG.get("unknown") or "eng")


def ground_truth(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("""
        SELECT t.target AS line_id, t.payload, d.verdict FROM review_task t
          JOIN review_decision d ON d.id = (SELECT id FROM review_decision
               WHERE task_id = t.id ORDER BY decided_at DESC, uid DESC LIMIT 1)
         WHERE t.kind = 'transcribe' AND d.unsure = 0""").fetchall()
    out = []
    for r in rows:
        v = json.loads(r["verdict"])
        p_ = json.loads(r["payload"])
        # A block card carries a dozen lines, and each of them is a separate
        # ground-truth example. Without this expansion blocks would never get
        # into the bench or into fine-tuning: both read t.target as line_id,
        # and for a block the target is only the FIRST line.
        if p_.get("block"):
            drafts = {ln["line_id"]: ln for ln in p_.get("lines") or []}
            for item in (v.get("lines") if isinstance(v, dict) else None) or []:
                lid, text = item.get("line_id"), (item.get("text") or "").strip()
                kind = item.get("line_kind")
                if not lid or not text or kind in (None, "none"):
                    continue
                src = drafts.get(lid) or {}
                crop = src.get("crop")
                if not crop:
                    continue
                lang = conn.execute(
                    "SELECT f.language FROM seg_line l"
                    "  JOIN sheet_class_final f ON f.sheet_id = l.sheet_id"
                    " WHERE l.id = ?", (lid,)).fetchone()
                out.append({"line_id": lid, "text": text, "kind": kind,
                            "crop": str(DATA / crop),
                            "draft_engine": src.get("draft_engine"),
                            "eval_set": p_.get("eval_set"),
                            "language": lang[0] if lang else None})
            continue
        # 'none' means there is no text and nothing to measure. 'mixed' used
        # to be dropped too, which left the hardest subgroup unmeasured: a line
        # where print and handwriting meet. The router does not route it (there
        # is no such key in router.toml), but the question "how badly does what
        # runs now read it" is perfectly meaningful — without an answer these
        # lines stay a blind spot.
        if not isinstance(v, dict) or v.get("line_kind") in (None, "none"):
            continue
        if not (v.get("text") or "").strip():
            continue
        p = p_
        lang = conn.execute(
            "SELECT f.language FROM seg_line l JOIN sheet_class_final f ON f.sheet_id = l.sheet_id"
            " WHERE l.id = ?", (r["line_id"],)).fetchone()
        out.append({"line_id": r["line_id"], "text": v["text"], "kind": v["line_kind"],
                    "crop": str(DATA / p["images"][0]), "draft_engine": p.get("draft_engine"),
                    "language": lang[0] if lang else None})
    return out


# Ground truth shorter than this is excluded from the measurement.
#
# CER is divided by the reference length, so on seven characters one error
# gives 0.14 and three give almost half. That measures chance, not reading.
# Most such lines are blanks of printed forms: "resident (a) since ......
# in ........." leaves a few dozen characters after normalisation, and a
# single filled-in word from a long form line leaves only a handful. In our
# experiments a few such lines out of several hundred visibly shifted the
# overall score.
#
# They are NOT removed from TRAINING: as examples they are perfectly valid,
# only the score measured on them is unreliable.
MIN_REF_CHARS = 8


def _score(items, hyp, vpath, engine, lang, variant) -> dict:
    """One table row: the engine's errors on one image variant."""
    rows = []
    skipped_short = 0
    # The evaluation set is scored differently: total errors over total
    # characters, and short lines are NOT dropped. In ledgers and receipts many
    # lines are table cells (an amount, a year), and it is exactly sums and
    # dates that matter for genealogy. A mean of ratios is noisy on them, a sum
    # is not: a short line weighs exactly as many characters as it has.
    u_err = u_chars = 0
    for g in items:
        if g.get("eval_set") == "unseen":
            h = hyp.get(vpath[g["line_id"]], "")
            ref = _norm(g["text"], soft=True)
            u_err += _lev(_norm(h, soft=True), ref)
            u_chars += len(ref)
        if len(_norm(g["text"], soft=True)) < MIN_REF_CHARS:
            skipped_short += 1
            continue
        h = hyp.get(vpath[g["line_id"]], "")
        cer, wer = error_rates(h, g["text"])
        scer, swer = error_rates(h, g["text"], soft=True)
        rows.append({"cer": cer, "wer": wer, "scer": scer, "swer": swer,
                     "drafted": g["draft_engine"] == engine,
                     # A line no drafter has seen: the yardstick shared by
                     # all candidates (the same NO_DRAFT_SHARE lines).
                     "clean_line": g["draft_engine"] is None,
                     "unseen": g.get("eval_set") == "unseen"})

    def mean(key, sel=lambda x: True):
        xs = [x[key] for x in rows if sel(x)]
        return round(sum(xs) / len(xs), 3) if xs else None

    out = {
        "engine": engine + (f" ({lang})" if lang else ""),
        "variant": variant,
        "label": engine + (f" ({lang})" if lang else "") + f" · {variant}",
        "n": len(rows),
        "skipped_short": skipped_short,
        "cer": mean("cer"), "wer": mean("wer"),
        "soft_cer": mean("scer"), "soft_wer": mean("swer"),
        # Draft bias: errors on lines with this engine's draft and without it.
        "cer_drafted": mean("cer", lambda x: x["drafted"]),
        "cer_not_drafted": mean("cer", lambda x: not x["drafted"]),
        # The score the route is chosen by: lines with NO draft at all, not
        # merely without this engine's draft — otherwise the drafter is
        # measured on a handful of lines and its rival on three times as many,
        # and that compares yardsticks, not engines.
        "soft_cer_clean": mean("scer", lambda x: x["clean_line"]),
        "n_clean": sum(1 for x in rows if x["clean_line"]),
        # Evaluation set from documents no training has seen
        # (gt.build_eval_blocks) — the class engine is chosen by it.
        "soft_cer_unseen": round(u_err / u_chars, 3) if u_chars else None,
        "soft_wer_unseen": mean("swer", lambda x: x["unseen"]),
        "n_unseen": sum(1 for g in items if g.get("eval_set") == "unseen"),
    }
    out["draft_bias"] = (round(out["cer_not_drafted"] / out["cer_drafted"], 1)
                         if out["cer_drafted"] and out["cer_not_drafted"] else None)
    return out


def run(conn: sqlite3.Connection, progress=None,
        variant_set: list[str] | None = None,
        only_engines: list[str] | None = None) -> dict:
    """`only_engines` narrows the pool. It lets the bench be computed in parts
    where that is possible: a hub may have Tesseract but neither torch nor
    ollama, so it can answer the upscaling question for its own engine without
    waiting for the worker."""
    gt = ground_truth(conn)
    variant_set = variant_set or list(variants.VARIANTS)
    results: dict = {"n_lines": len(gt), "variants": variant_set, "by_kind": {}}
    for kind, cands in CANDIDATES.items():
        items = [g for g in gt if g["kind"] == kind]
        if not items:
            continue
        table = []
        for engine, lang in cands:
            if only_engines and engine not in only_engines:
                continue
            if not engines.available(engine, lang):
                if progress:
                    progress(kind, engine, {"n": 0, "soft_cer": None,
                                            "skipped": "model not downloaded"})
                continue
            for variant in variant_set:
                vpath = {g["line_id"]: str(variants.make(Path(g["crop"]), variant))
                         for g in items}
                if lang == "by-lang":
                    hyp = {}
                    langs = {g["line_id"]: _tess_lang(g["language"]) for g in items}
                    for lg in set(langs.values()):
                        sub = [Path(vpath[g["line_id"]]) for g in items
                               if langs[g["line_id"]] == lg]
                        hyp.update(engines.run("tesseract", sub, lang=lg))
                else:
                    hyp = engines.run(engine, [Path(vpath[g["line_id"]]) for g in items],
                                      lang=lang, cache_dir=HTR)
                row = _score(items, hyp, vpath, engine, lang, variant)
                table.append(row)
                if progress:
                    progress(kind, row["label"], row)
        # inf rather than None: None is common here (an engine may have drafted
        # all of its lines), and comparing None with None while sorting raises.
        table.sort(key=lambda t: t["soft_cer_clean"]
                   if t["soft_cer_clean"] is not None else float("inf"))
        results["by_kind"][kind] = table
    HTR.mkdir(parents=True, exist_ok=True)
    # A partial run writes a separate file: otherwise measuring only Tesseract
    # would overwrite the full table and "lose" the engines that were not here.
    name = "bench.json" if not only_engines else \
        "bench-" + "-".join(sorted(only_engines)) + ".json"
    (HTR / name).write_text(json.dumps(results, ensure_ascii=False, indent=1))
    results["file"] = name
    return results
