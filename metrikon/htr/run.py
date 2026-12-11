"""Full HTR pass: read every line of the archive with an engine.

The route comes from the router file (`config.path("router")`, by default
config/router.toml) — it is a decision, not a computation, and is edited by
hand. The line kind is known only for ground-truth lines (the operator's
answers on cards), so for the rest the route rests on the SHEET class, and
for sheets without a known script — on the language alone. The difference is
visible in line_text.routed_by: 'kind' is a measurement, 'sheet' and
'fallback' are approximations.

The pass is resumable: lines already read are skipped, so a run cut short by
a flaky connection or a sleeping worker is simply caught up by the next one.
"""
from __future__ import annotations

import json
import sqlite3
import time
import tomllib
from pathlib import Path

from .. import config
from ..db import DATA
from ..lines import LINES, crop_line
from . import engines
from .bench import error_rates

ROUTER = config.path("router")
# Tesseract is a separate process per line, so the batch only sets how often
# we report. Hugging Face models are loaded once per CALL, and small batches
# would mean reloading the model hundreds of times on a large class. The HF
# worker flushes its own cache every 50 lines, so a large batch loses no work
# when interrupted.
BATCH = {"tesseract": 200}
BATCH_HF = 1500


def load_router(path: Path | None = None) -> dict:
    with open(path or ROUTER, "rb") as fh:
        return tomllib.load(fh)


def _route(router: dict, kind: str | None, sheet_script: str | None,
           language: str | None) -> tuple[str, str | None, str, str]:
    """→ (engine, language, kind, what the choice rests on)."""
    by_kind = router["by_kind"]

    def lang_of(r: dict) -> str | None:
        # "by-lang" is a pseudo-language: bench resolves it itself, but here
        # it must be resolved before the run, otherwise `tesseract -l by-lang`
        # silently returns nothing for every line.
        lg = r.get("lang")
        if lg != "by-lang":
            return lg
        fb = router["fallback"]
        return fb["lang_map"].get(language or "", fb["lang_default"])

    if kind and kind in by_kind:
        r = by_kind[kind]
        return r["engine"], lang_of(r), kind, "kind"
    if sheet_script and sheet_script in by_kind:
        r = by_kind[sheet_script]
        return r["engine"], lang_of(r), sheet_script, "sheet"
    fb = router["fallback"]
    lang = fb["lang_map"].get(language or "", fb["lang_default"])
    return fb["engine"], lang, sheet_script or "unknown", "fallback"


def plan(conn: sqlite3.Connection, router: dict, redo: bool = False) -> list[dict]:
    """Lines to read, with the engine already chosen."""
    kinds = _operator_kinds(conn)
    rows = conn.execute(
        "SELECT l.id, l.sheet_id, COALESCE(f.hand_script, f.script) AS script,"
        "       f.language"
        "  FROM seg_line l"
        "  LEFT JOIN sheet_class_final f ON f.sheet_id = l.sheet_id"
        # Human text (htr/human.py) and curated transcriptions are never
        # re-read, not even with --redo.
        + (" WHERE l.id NOT IN (SELECT line_id FROM line_text WHERE engine = 'human' OR engine LIKE 'curated:%')" if redo else
           " WHERE l.id NOT IN (SELECT line_id FROM line_text)")
        + " ORDER BY l.sheet_id, l.id").fetchall()
    out = []
    for r in rows:
        engine, lang, kind, why = _route(router, kinds.get(r["id"]),
                                         r["script"], r["language"])
        out.append({"line_id": r["id"], "engine": engine, "lang": lang,
                    "kind": kind, "routed_by": why})
    return out


def _operator_kinds(conn: sqlite3.Connection) -> dict[str, str]:
    """Line kinds named by the operator on transcription cards."""
    out: dict[str, str] = {}
    for tgt, verdict in conn.execute(
            "SELECT t.target, d.verdict FROM review_task t"
            "  JOIN review_decision d ON d.id = (SELECT id FROM review_decision"
            "       WHERE task_id = t.id ORDER BY decided_at DESC, uid DESC LIMIT 1)"
            " WHERE t.kind = 'transcribe' AND d.unsure = 0"):
        try:
            v = json.loads(verdict) if verdict else None
        except ValueError:
            continue
        if isinstance(v, dict) and v.get("line_kind") not in (None, "none", "mixed"):
            out[tgt] = v["line_kind"]
    return out


def crop_path(line_id: str) -> Path:
    return LINES / (line_id.replace("/", "__") + ".png")


def _spread(todo: list[dict], limit: int) -> list[dict]:
    """A sample for a trial run — equal shares from every (engine, language) group.

    Lines come in sheet order, so the first N are one or two documents and one
    engine: such a trial would measure the speed of one model and say nothing
    about the rest. We take from every group, and within a group evenly across
    the whole set rather than consecutively, so as not to get stuck on one sheet.
    """
    groups: dict[tuple, list[dict]] = {}
    for it in todo:
        groups.setdefault((it["engine"], it["lang"]), []).append(it)
    per = max(1, limit // len(groups)) if groups else limit
    out = []
    for items in groups.values():
        step = max(1, len(items) // per)
        out.extend(items[::step][:per])
    return out[:limit]


def run(conn: sqlite3.Connection, limit: int | None = None, redo: bool = False,
        progress=None, kinds: list[str] | None = None) -> dict:
    router = load_router()
    todo = plan(conn, router, redo)
    # Narrowing to classes. Needed when the route changed for only one of
    # them: without it --redo would re-read every line of the archive, even
    # though the new engine concerns only one class, and the rest would give
    # the same result for hours of extra work.
    if kinds:
        want = set(kinds)
        todo = [it for it in todo if it["kind"] in want]
    if limit:
        todo = _spread(todo, limit)
    sheet_cache: dict = {}
    stats = {"lines": 0, "skipped_missing": 0, "empty": 0,
             "by_engine": {}, "by_routed": {}, "seconds": 0.0}
    started = time.time()
    # Group by (engine, language): the model is loaded once per group, not per line.
    groups: dict[tuple[str, str | None], list[dict]] = {}
    for it in todo:
        groups.setdefault((it["engine"], it["lang"]), []).append(it)

    for (engine, lang), items in groups.items():
        if not engines.available(engine, lang):
            if progress:
                progress(f"{engine} ({lang}): not available, skipping {len(items)} lines")
            continue
        # The batch is both how many lines go into the engine at once and how
        # often we report. On a full pass 1500 is right, but on a small class
        # the first report would never appear and the worker would look dead.
        # So on short runs the batch is smaller: ten reports are better than
        # none, and there is no extra model-loading cost here — the model is
        # loaded once per group anyway.
        step = BATCH.get(engine, BATCH_HF)
        step = min(step, max(50, len(items) // 10))
        for i in range(0, len(items), step):
            chunk = items[i:i + step]
            paths, keep = [], []
            for it in chunk:
                # Crops exist only for ground-truth lines — gt.py cuts them on
                # demand. For a full pass we cut them here. The cache keeps one
                # sheet in memory, and lines within a group come in sheet order,
                # so a page is read from disk once rather than once per line.
                try:
                    paths.append(crop_line(conn, it["line_id"], sheet_cache))
                    keep.append(it)
                except Exception as exc:
                    stats["skipped_missing"] += 1
                    if progress and stats["skipped_missing"] <= 3:
                        progress(f"crop {it['line_id']}: {type(exc).__name__}: {exc}")
            if not paths:
                continue
            hyp = engines.run(engine, paths, lang=lang, cache_dir=DATA / "htr" / "run")
            for it, p in zip(keep, paths):
                text = (hyp.get(str(p)) or "").strip()
                if not text:
                    stats["empty"] += 1
                conn.execute(
                    "INSERT OR REPLACE INTO line_text"
                    " (line_id, text, engine, lang, kind, routed_by, chars)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (it["line_id"], text, engine, lang, it["kind"],
                     it["routed_by"], len(text)))
                stats["lines"] += 1
                stats["by_engine"][engine] = stats["by_engine"].get(engine, 0) + 1
                stats["by_routed"][it["routed_by"]] = \
                    stats["by_routed"].get(it["routed_by"], 0) + 1
            conn.commit()
            if progress:
                done, total = stats["lines"], len(todo)
                el = time.time() - started
                rate = done / el if el else 0
                left = (total - done) / rate if rate else 0
                progress(f"{engine} ({lang}): {done}/{total}"
                         f"  {rate:.1f} lines/s  ~{left / 60:.0f} min left")
    stats["seconds"] = round(time.time() - started, 1)
    return stats


def plan_second(conn: sqlite3.Connection, router: dict,
                redo: bool = False) -> list[dict]:
    """Lines lacking a second hypothesis, with the second engine already chosen."""
    second = router.get("second_pass", {})
    if not second:
        return []
    rows = conn.execute(
        "SELECT t.line_id, t.kind, t.lang, t.engine FROM line_text t"
        + ("" if redo else
           " WHERE t.agreement IS NULL")).fetchall()
    out = []
    for r in rows:
        eng = second.get(r["kind"])
        # The second engine must differ from the first, otherwise it is not a
        # second opinion.
        if not eng or eng == r["engine"]:
            continue
        # Only Tesseract needs a language; the models do not take one.
        lang = r["lang"] if eng == "tesseract" else None
        if eng == "tesseract" and not lang:
            fb = router["fallback"]
            lang = fb["lang_default"]
        out.append({"line_id": r["line_id"], "engine": eng, "lang": lang,
                    "kind": r["kind"]})
    return out


def run_second(conn: sqlite3.Connection, limit: int | None = None,
               redo: bool = False, progress=None,
               kinds: list[str] | None = None) -> dict:
    """A second engine on every line + its agreement with the first.

    Agreement is the soft CER between the two hypotheses: 0 means both read the
    same. It is not reading quality but trust: in our experiments on ground
    truth, lines where the engines agreed had several times fewer errors
    against the reference than the disputed ones.
    """
    router = load_router()
    todo = plan_second(conn, router, redo)
    if kinds:
        want = set(kinds)
        todo = [it for it in todo if it["kind"] in want]
    if limit:
        todo = _spread(todo, limit)
    stats = {"lines": 0, "skipped_missing": 0, "agree": 0, "dispute": 0,
             "by_engine": {}, "seconds": 0.0}
    started = time.time()
    sheet_cache: dict = {}
    groups: dict[tuple[str, str | None], list[dict]] = {}
    for it in todo:
        groups.setdefault((it["engine"], it["lang"]), []).append(it)

    for (engine, lang), items in groups.items():
        if not engines.available(engine, lang):
            if progress:
                progress(f"{engine} ({lang}): not available, skipping {len(items)}")
            continue
        step = BATCH.get(engine, BATCH_HF)
        for i in range(0, len(items), step):
            chunk = items[i:i + step]
            paths, keep = [], []
            for it in chunk:
                try:
                    paths.append(crop_line(conn, it["line_id"], sheet_cache))
                    keep.append(it)
                except Exception:
                    stats["skipped_missing"] += 1
            if not paths:
                continue
            hyp = engines.run(engine, paths, lang=lang, cache_dir=DATA / "htr" / "run2")
            for it, p in zip(keep, paths):
                text = (hyp.get(str(p)) or "").strip()
                first = conn.execute("SELECT text FROM line_text WHERE line_id = ?",
                                     (it["line_id"],)).fetchone()
                agree = error_rates(text, first["text"] if first else "", soft=True)[0]
                conn.execute(
                    "INSERT OR REPLACE INTO line_hypothesis"
                    " (line_id, engine, lang, text, chars) VALUES (?,?,?,?,?)",
                    (it["line_id"], engine, lang, text, len(text)))
                conn.execute(
                    "UPDATE line_text SET agreement = ?, second_engine = ?"
                    " WHERE line_id = ?", (round(agree, 3), engine, it["line_id"]))
                stats["lines"] += 1
                stats["agree" if agree <= 0.5 else "dispute"] += 1
                stats["by_engine"][engine] = stats["by_engine"].get(engine, 0) + 1
            conn.commit()
            if progress:
                done, total = stats["lines"], len(todo)
                el = time.time() - started
                rate = done / el if el else 0
                progress(f"{engine} ({lang}): {done}/{total}  {rate:.1f} lines/s"
                         f"  ~{(total - done) / rate / 60:.0f} min left" if rate
                         else f"{engine}: {done}/{total}")
    stats["seconds"] = round(time.time() - started, 1)
    return stats
