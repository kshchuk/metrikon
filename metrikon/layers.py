"""Three text layers.

    diplomatic transcription (line_text)  — what HTR read; NEVER rewritten by
                                            this module
    normalised (line_norm)                — the same language, modern spelling,
                                            evident reading errors fixed
    translation into the target language  — per sheet (sheet_translation);
      (sheet_translation)                   the language is [archive]
                                            target_language

Why normalisation per line and translation per sheet. Normalisation can be
checked mechanically: it must stay close to what was read, so every line is
measured by edit distance and rejected if the model "corrected" too much —
i.e. started inventing. Translation cannot be checked that way: it legitimately
changes everything. So a whole sheet is translated (a line without its
neighbours cannot be translated properly), and only what is checkable is
checked: the numbers.

The translation is a reading aid, not a source of facts. Facts are taken only
from the diplomatic layer and anchored to a line.

Which lines go to the model. LLM correction of a line read with CER 0.4 is the
generation of plausible text that is not on the paper. Hence the gates:

    print      — print read by a reliable engine: always
    agree      — handwriting where two engines agree (agreement ≤ AGREE_MAX):
                 in our measurements the error against ground truth is lowest
                 exactly there
    no-second  — handwritten Cyrillic when no second hypothesis has been
                 computed for it yet and the fine-tuned model is decent. Let
                 through, but the gate is recorded so these lines can be
                 filtered out
    the rest   — left alone (including lines whose engine was picked by an
                 approximation rather than a measured class)
"""
from __future__ import annotations

import json
import re
import sqlite3

from . import vlm
from .config import cfg
from .facts import (CLOUD_PREFIX, LANGUAGE_NAMES, _lev, archive_context, complete,
                    default_text_model, is_cloud, language_name, target_language, text_hash)

# The model is a setting, as in vlm: the winner is chosen by measurement, not
# by editing code. "cloud:<name>" uses the [cloud] endpoint, anything else the
# local ollama.
MODEL = default_text_model()

PRINT_KINDS = {"latin-print", "fraktur", "cyrillic-print"}
PRINT_ENGINES = {"churro"}
# Print read by the cloud VLM is reliable too: a CER of a few percent against
# human ground truth in our experiments.
PRINT_ENGINE_PREFIXES = ("cloud:",)
# unknown — printed forms filled in by hand; once they are read by a cloud VLM
# (CER ~0.1) they pass the same agreement gate as handwriting.
HAND_KINDS = {"latin-cursive", "kurrent", "mixed", "unknown"}
NO_SECOND_KINDS = {"cyrillic-cursive"}
# Agreement — the distance between two readings (0 — identical). Above 0.3
# begins the band where the engines read different words, and the model would
# be choosing between them at random.
AGREE_MAX = 0.3

# Share of characters the normalisation is allowed to change. Modernised
# spelling and two or three corrected letters fit into 0.35; more is already a
# different text.
MAX_EDIT = 0.35
# Translate a sheet only when at least this share of it (by characters) is
# reliable lines. Otherwise the translation would consist mostly of "[…]" and
# guesses.
MIN_SHEET_SHARE = 0.5
CHUNK = 40

# Language names for prompts; keys are ISO 639-1 codes from the config and the
# Tesseract-style codes the HTR stage stores in line_text.lang.
LANG_NAME = LANGUAGE_NAMES


def _first_lang(cyrillic: bool, fallback: str) -> str:
    """First configured language written in (or not in) Cyrillic."""
    return next((c for c in cfg("archive", "languages", []) or []
                 if (c in vlm.CYRILLIC_LANGS) == cyrillic), fallback)


_LATIN_LANG = _first_lang(False, "la")
_CYR_LANG = _first_lang(True, "ru")
# Fallback when HTR did not record a line's language: Kurrent and Fraktur are
# German scripts; other scripts → the first configured language using them.
LANG_OF_KIND = {"latin-cursive": _LATIN_LANG, "kurrent": "de", "cyrillic-cursive": _CYR_LANG,
                "cyrillic-print": _CYR_LANG, "fraktur": "de", "mixed": _LATIN_LANG}

NORM_PROMPT = """You normalize lines from {context}. The lines were read by
handwriting recognition and contain errors. Each line is tagged with its language.

For EACH line, return a normalized version in THE SAME language:
- fix only evident recognition errors (wrong or missing letters, broken diacritics);
- modernize historical spelling to the modern standard of that language
  (for example 19th-century Polish -> modern Polish; pre-reform Cyrillic
  spelling with ѣ, ъ, ы -> modern orthography; old German spelling -> modern German);
- do NOT translate, do NOT add or remove words, do NOT expand abbreviations;
- keep all numbers, dates, amounts exactly as written;
- keep personal and place names; only fix obvious letter errors in them;
- if a line is unclear, return it unchanged.

Lines:
{lines}

Answer with JSON only: {{"lines": [{{"n": 1, "text": "..."}}, ...]}} — the same
numbers, one entry per line."""

TR_PROMPT = """Translate this document from {context} into modern {target}.
The text was read by handwriting recognition; "[…]" marks lines that could not
be read reliably — keep them as "[…]" and do not guess their content.
- do not add anything that is not in the text;
- keep every number, date and amount exactly;
- keep personal and place names recognizable: use the established {target}
  form of a name if there is one, otherwise transliterate it; never replace a
  name with a different one.
Output only the translation, preserving line breaks.

Text ({lang}):
{text}"""


def _digits(s: str) -> list[str]:
    return re.findall(r"\d+", s or "")


def _words(s: str) -> int:
    return len(re.findall(r"\w+", s or ""))


def check_norm(dipl: str, norm: str) -> tuple[str, str | None, float]:
    """(status, rejection reason, share changed). status: ok / same / rejected."""
    norm = (norm or "").strip()
    if not norm:
        return "rejected", "empty", 1.0
    a, b = dipl.strip(), norm
    if a == b:
        return "same", None, 0.0
    edit = _lev(a.lower(), b.lower()) / max(len(a), 1)
    if edit > MAX_EDIT:
        return "rejected", f"changed {edit:.0%} of characters", edit
    # Numbers are the most valuable thing in the archive (house numbers,
    # amounts, years) and the easiest to spoil quietly by "correcting".
    if _digits(a) != _digits(b):
        return "rejected", "numbers changed", edit
    wa, wb = _words(a), _words(b)
    if abs(wa - wb) > max(1, wa // 5):
        return "rejected", f"words {wa} -> {wb}", edit
    return "ok", None, edit


# Softer rules for a second look at rejected drafts (norm-check cards). Much
# of what gets rejected is letter-spaced type joined together ("W e z w a n i e"
# → "Wezwanie"), which check_norm counts as a large change. Instead, two new
# prohibitions, because they are what caught the real failures: a change of
# script (translation instead of normalisation) and a substituted name or
# place ("Kowalska" → "Nowak").
SOFT_MAX_EDIT = 0.5
NAME_MAX_EDIT = 0.34
_CYR = re.compile(r"[а-яіїєґёѣъыэ]", re.I)
_LAT = re.compile(r"[a-ząćęłńóśźżäöüß]", re.I)


def _script(t: str) -> str:
    c, l = len(_CYR.findall(t)), len(_LAT.findall(t))
    return "cyr" if c > l else "lat" if l > c else "-"


def _unspace(t: str) -> str:
    """"W e z w a n i e" → "Wezwanie": join words written as separate letters."""
    t = re.sub(r"\b(?:\w ){2,}\w\b", lambda m: m.group(0).replace(" ", ""), t)
    # Syllables split by hyphens (primers) and stress marks are not a change
    # of content either.
    t = re.sub(r"(?<=\w)-(?=\w)", "", t)
    return t.replace("́", "")


def check_norm_soft(dipl: str, norm: str) -> tuple[str, str | None, float]:
    norm = (norm or "").strip()
    if not norm:
        return "rejected", "empty", 1.0
    a, b = _unspace(dipl.strip()), _unspace(norm)
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return ("same" if dipl.strip() == norm else "ok"), None, 0.0
    if _script(a) != _script(b) and "-" not in (_script(a), _script(b)):
        return "rejected", "script changed", 1.0
    edit = _lev(a.lower().replace(" ", ""), b.lower().replace(" ", "")) / max(len(a.replace(" ", "")), 1)
    if edit > SOFT_MAX_EDIT:
        return "rejected", f"changed {edit:.0%} of characters", edit
    if _digits(a) != _digits(b):
        return "rejected", "numbers changed", edit
    wa, wb = _words(a), _words(b)
    if abs(wa - wb) > max(2, wa // 3):
        return "rejected", f"words {wa} -> {wb}", edit
    names = [w for w in re.findall(r"\w+", a) if w[:1].isupper() and len(w) >= 3]
    bw = re.findall(r"\w+", b)
    for w in names:
        best = min((_lev(w.lower(), x.lower()) / len(w) for x in bw), default=1.0)
        if best > NAME_MAX_EDIT:
            return "rejected", f"name or place changed: '{w}'", edit
    return "ok", None, edit


def eligible(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Lines that passed a gate, with the gate label."""
    rows = conn.execute(
        "SELECT t.line_id, t.text, t.kind, t.lang, t.agreement, t.engine, l.sheet_id, l.ordinal"
        " FROM line_text t JOIN seg_line l ON l.id = t.line_id"
        " WHERE TRIM(t.text) <> '' ORDER BY l.sheet_id, l.ordinal").fetchall()
    out = []
    for r in rows:
        gate = gate_of(r)
        if gate:
            out.append((r, gate))
    return out


def gate_of(r) -> str | None:
    # Print is reliable only in the reading of the engines the benchmark
    # measured. Print read by Tesseract can be pure gibberish: the model
    # honestly left it "unchanged", and the translation turned it into a
    # "document".
    # Human text (htr/human.py) is the best there is.
    if r["engine"] == "human":
        return "human" if r["kind"] != "none" and (r["text"] or "").strip() else None
    if r["kind"] in PRINT_KINDS and (r["engine"] in PRINT_ENGINES
                                     or str(r["engine"]).startswith(PRINT_ENGINE_PREFIXES)):
        return "print"
    if r["kind"] in HAND_KINDS and r["agreement"] is not None and r["agreement"] <= AGREE_MAX:
        return "agree"
    if r["kind"] in NO_SECOND_KINDS:
        if r["agreement"] is None:
            return "no-second"
        # A second hypothesis exists — then the usual gate applies, no leniency.
        return "agree" if r["agreement"] <= AGREE_MAX else None
    return None


def _lang(r) -> str:
    return (r["lang"] or LANG_OF_KIND.get(r["kind"]) or _LATIN_LANG).split("+")[0]


def _ask_json(prompt: str, n_predict: int) -> tuple[dict | None, str | None]:
    """(parsed JSON, error). error is set only when the model itself failed."""
    text, err = complete(prompt, MODEL, json_mode=True, n_predict=n_predict)
    if text is None:
        return None, err
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None, None
    try:
        return json.loads(m.group(0)), None
    except json.JSONDecodeError:
        return None, None


def normalize_chunk(items: list) -> list[dict]:
    """items: [(row, gate)] → records for line_norm."""
    listing = "\n".join(f"{i}. [{language_name(_lang(r))}] {r['text']}"
                        for i, (r, _) in enumerate(items, 1))
    chars = sum(len(r["text"]) for r, _ in items)
    # Answer budget with a margin for Cyrillic, where one token is 1-2
    # characters: with chars // 2 the answer for a few sheets was cut off
    # halfway and the JSON never closed.
    data, err = _ask_json(NORM_PROMPT.format(context=archive_context(), lines=listing),
                          300 + chars + 20 * len(items))
    if data is None and err == "network":
        # ollama vanished mid-run — every following line would be "rejected".
        raise RuntimeError("ollama stopped answering in the middle of the run")
    got: dict[int, str] = {}
    for e in (data or {}).get("lines") or []:
        if isinstance(e, dict) and isinstance(e.get("n"), int) and isinstance(e.get("text"), str):
            got[e["n"]] = e["text"]
    out = []
    for i, (r, gate) in enumerate(items, 1):
        if data is None:
            status, reason, edit, norm = "rejected", f"model: {err or 'not JSON'}", None, None
        elif i not in got:
            status, reason, edit, norm = "rejected", "line missing from the answer", None, None
        else:
            status, reason, edit = check_norm(r["text"], got[i])
            norm = got[i].strip() if status != "rejected" else None
        draft = got.get(i, "").strip() if data is not None and status == "rejected" else None
        out.append({"line_id": r["line_id"], "norm": norm, "status": status, "reason": reason,
                    "draft": draft or None,
                    "gate": gate, "edit": None if edit is None else round(edit, 3),
                    "src_hash": text_hash(r["text"]), "model": MODEL})
    return out


def sheet_source(conn: sqlite3.Connection, sheet_id: str) -> dict | None:
    """Text of a sheet for translation, from the normalised layer.

    None — too few reliable lines (MIN_SHEET_SHARE), nothing to translate.
    """
    rows = conn.execute(
        "SELECT t.line_id, t.text, t.kind, t.lang, t.agreement, t.engine, n.norm, n.status"
        " FROM seg_line l JOIN line_text t ON t.line_id = l.id"
        " LEFT JOIN line_norm n ON n.line_id = l.id"
        " WHERE l.sheet_id = ? AND TRIM(t.text) <> '' ORDER BY l.ordinal",
        (sheet_id,)).fetchall()
    if not rows:
        return None
    total = sum(len(r["text"]) for r in rows)
    good = [r for r in rows if r["status"] in ("ok", "same") and gate_of(r)]
    share = sum(len(r["text"]) for r in good) / max(total, 1)
    if share < MIN_SHEET_SHARE:
        return None
    lines, prev_gap = [], False
    for r in rows:
        if r["status"] in ("ok", "same") and gate_of(r):
            lines.append(r["norm"])
            prev_gap = False
        elif not prev_gap:            # several unreliable lines in a row — one "[…]"
            lines.append("[…]")
            prev_gap = True
    src = "\n".join(lines)
    return {"text": src, "share": round(share, 3), "hash": text_hash(src),
            "langs": sorted({_lang(r) for r in good})}


def translate_text(sheet_id: str, src: dict) -> dict:
    """Translation; the only thing mechanically checkable here is checked — the numbers."""
    text, err = complete(TR_PROMPT.format(
                             context=archive_context(), target=target_language(),
                             lang=", ".join(language_name(x) for x in src["langs"]),
                             text=src["text"]),
                         MODEL, json_mode=False, n_predict=300 + len(src["text"]))
    base = {"sheet_id": sheet_id, "src_hash": src["hash"], "share": src["share"],
            "model": MODEL, "text": None, "status": "rejected"}
    if text is None:
        return {**base, "reason": f"model: {err or 'refused'}"}
    text = text.strip()
    if not text:
        return {**base, "reason": "empty"}
    missing = sorted(set(_digits(src["text"])) - set(_digits(text)))
    if missing:
        return {**base, "reason": "numbers lost: " + ", ".join(missing[:8])}
    return {**base, "text": text, "status": "ok", "reason": None}


def coverage(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*), SUM(chars) FROM line_text"
                         " WHERE TRIM(text) <> ''").fetchone()
    by: dict = {}
    for r, gate in eligible(conn):
        k = (gate, r["kind"])
        n, c = by.get(k, (0, 0))
        by[k] = (n + 1, c + len(r["text"]))
    return {"lines": total[0], "chars": total[1] or 0, "by_gate": by}


def run(conn: sqlite3.Connection, limit: int | None = None, redo: bool = False,
        translate: bool = True, progress=None, redo_rejected: bool = False) -> dict:
    """limit — number of sheets (for a trial run)."""
    # Without a model the run would "successfully" reject everything with the
    # reason "model: network" and finish as done. Better to fail at once.
    if is_cloud(MODEL):
        if not cfg("cloud", "base_url", ""):
            raise RuntimeError(f"model {MODEL} needs the cloud endpoint, but [cloud] base_url"
                               " is empty — configure it or set METRIKON_TEXT_MODEL")
    elif not vlm.ensure_running():
        raise RuntimeError(f"ollama at {cfg('vlm', 'ollama_url')} does not answer or has no"
                           f" model {MODEL} — start ollama and try again")
    # A failure of the model itself (timeout, not JSON) is no verdict on the
    # line; it is tried again. redo_rejected — once more only the rejected ones
    # (to have a draft for people).
    have = {} if redo else {r[0]: r[1] for r in conn.execute(
        "SELECT line_id, src_hash FROM line_norm"
        " WHERE (reason IS NULL OR reason NOT LIKE 'model:%')"
        + (" AND status <> 'rejected'" if redo_rejected else ""))}
    elig = eligible(conn)
    # The gates may have narrowed (a second hypothesis, another engine): the
    # normalisation of a line that no longer passes them is not a layer any
    # more, just a leftover of an old rule.
    keep = {r["line_id"] for r, _ in elig}
    stale = [x[0] for x in conn.execute("SELECT line_id FROM line_norm") if x[0] not in keep]
    conn.executemany("DELETE FROM line_norm WHERE line_id = ?", [(x,) for x in stale])
    conn.commit()
    if progress and stale:
        progress(f"removed normalisations outside the gates: {len(stale)}")
    # A line's gate may have changed without its text changing (a second
    # hypothesis appeared): no need to recompute the normalisation, but the
    # label must be updated, otherwise agreed Cyrillic lines stayed "no-second".
    conn.executemany("UPDATE line_norm SET gate = ? WHERE line_id = ? AND gate <> ?",
                     [(g, r["line_id"], g) for r, g in elig])
    conn.commit()
    by_sheet: dict[str, list] = {}
    for r, gate in elig:
        # The line's text changed after a re-run — recompute its normalisation.
        if have.get(r["line_id"]) == text_hash(r["text"]):
            continue
        by_sheet.setdefault(r["sheet_id"], []).append((r, gate))
    sheets = sorted(by_sheet)
    if limit:
        sheets = sheets[:limit]
    st = {"sheets": 0, "lines": 0, "ok": 0, "same": 0, "rejected": 0, "reasons": {},
          "translated": 0, "tr_rejected": 0, "tr_skipped": 0}
    # Cloud requests in parallel: a model request does not touch the database,
    # writing happens here. A local ollama serves one model on one GPU, so one
    # request at a time.
    from concurrent.futures import ThreadPoolExecutor
    workers = max(1, int(cfg("cloud", "workers", 4))) if is_cloud(MODEL) else 1
    pool = ThreadPoolExecutor(max_workers=workers)
    chunks = {sid: [by_sheet[sid][j:j + CHUNK] for j in range(0, len(by_sheet[sid]), CHUNK)]
              for sid in sheets}
    futs = {sid: [pool.submit(normalize_chunk, ch) for ch in chunks[sid]] for sid in sheets}
    for i, sid in enumerate(sheets, 1):
        for fut in futs[sid]:
            for rec in fut.result():
                conn.execute(
                    "INSERT OR REPLACE INTO line_norm (line_id, norm, status, reason, gate,"
                    " edit, src_hash, model, draft) VALUES (:line_id, :norm, :status, :reason,"
                    " :gate, :edit, :src_hash, :model, :draft)", rec)
                st["lines"] += 1
                st[rec["status"]] += 1
                if rec["reason"]:
                    key = rec["reason"].split(":")[0] if rec["reason"].startswith("model:") \
                        else re.sub(r"\d+%?", "N", rec["reason"])
                    st["reasons"][key] = st["reasons"].get(key, 0) + 1
        conn.commit()
        st["sheets"] += 1
        if progress:                  # a large local model takes minutes per sheet; report every time
            progress(f"normalisation: {i}/{len(sheets)} sheets, lines {st['lines']}"
                     f" (accepted {st['ok'] + st['same']}, rejected {st['rejected']})")
    if not translate:
        return st
    done_tr = {} if redo else {r[0]: r[1] for r in conn.execute(
        "SELECT sheet_id, src_hash FROM sheet_translation"
        " WHERE reason IS NULL OR reason NOT LIKE 'model:%'")}
    cand = [r[0] for r in conn.execute(
        "SELECT DISTINCT l.sheet_id FROM line_norm n JOIN seg_line l ON l.id = n.line_id"
        " WHERE n.status IN ('ok','same') ORDER BY 1")]
    if limit:
        cand = [s for s in cand if s in set(sheets)]
    todo_tr = []
    for sid in cand:
        src = sheet_source(conn, sid)
        if src is None:
            st["tr_skipped"] += 1
            continue
        if done_tr.get(sid) == src["hash"]:
            continue
        todo_tr.append((sid, pool.submit(translate_text, sid, src)))
    for i, (sid, fut) in enumerate(todo_tr, 1):
        res = fut.result()
        conn.execute(
            "INSERT OR REPLACE INTO sheet_translation (sheet_id, text, status, reason, share,"
            " src_hash, model) VALUES (:sheet_id, :text, :status, :reason, :share,"
            " :src_hash, :model)", res)
        conn.commit()
        st["translated" if res["status"] == "ok" else "tr_rejected"] += 1
        if progress:
            progress(f"translation: {i}/{len(todo_tr)} sheets (done {st['translated']},"
                     f" rejected {st['tr_rejected']}, too little reliable text {st['tr_skipped']})")
    return st


# ---------------------------------------------------------------- human correction of rejected drafts

NORM_PER_CARD = 12
WHY = {"numbers changed": "the model changed a number — numbers must not be corrected",
       "line missing from the answer": "the model skipped this line"}


def _why(reason: str | None) -> str:
    r = reason or ""
    if r in WHY:
        return WHY[r]
    if r.startswith("changed") and "%" in r:
        return f"{r} — too much for a correction (up to {MAX_EDIT:.0%} allowed)"
    if r.startswith("words"):
        return f"the number of words changed ({r}) — looks like a different text"
    return r or "rejected by the check"


def build_norm_cards(conn: sqlite3.Connection) -> int:
    """norm-check cards: rejected normalisations with a draft, grouped by sheet."""
    from .htr.gt import block_image, page_image
    from .lines import crop_line
    from .db import DATA
    rows = conn.execute(
        "SELECT n.line_id, n.draft, n.reason, t.text, l.sheet_id, l.ordinal"
        "  FROM line_norm n JOIN line_text t ON t.line_id = n.line_id"
        "  JOIN seg_line l ON l.id = n.line_id"
        " WHERE n.status = 'rejected' AND (n.reason IS NULL OR n.reason NOT LIKE 'model:%')"
        "   AND NOT EXISTS (SELECT 1 FROM review_task r WHERE r.kind = 'norm-check'"
        "        AND r.payload LIKE '%\"' || n.line_id || '\"%')"
        " ORDER BY l.sheet_id, l.ordinal").fetchall()
    by_sheet: dict[str, list] = {}
    for r in rows:
        by_sheet.setdefault(r["sheet_id"], []).append(r)
    created = 0
    cache: dict = {}
    for sid, items in by_sheet.items():
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d ON d.id = s.document_id"
            " WHERE s.id = ?", (sid,)).fetchone()
        for k in range(0, len(items), NORM_PER_CARD):
            part = items[k:k + NORM_PER_CARD]
            ids = [x["line_id"] for x in part]
            try:
                ctx = str(block_image(conn, ids).relative_to(DATA))
                page = str(page_image(conn, ids).relative_to(DATA))
                crops = [str(crop_line(conn, i, cache).relative_to(DATA)) for i in ids]
            except Exception:
                continue
            payload = {
                "block": True, "norm": True,
                "question": "Normalise the lines: modern spelling, no change of meaning",
                "document": sheet["filename"], "folder": sheet["folder"],
                "context": ctx, "page": page,
                "hint": ("The model proposed a normalisation (the draft in the field), but the "
                         "check rejected it — the reason is next to each number. Fix the draft: "
                         "modernised spelling, evident recognition errors corrected, the SAME "
                         "words, abbreviations and numbers as in the original. Mark what you "
                         "cannot read as [?]. If the draft is already correct, just save it."),
                "lines": [{"line_id": x["line_id"], "crop": c, "orig": x["text"],
                           "draft": x["draft"] or x["text"], "why": _why(x["reason"])}
                          for x, c in zip(part, crops)],
            }
            cur = conn.execute(
                "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                " VALUES ('norm-check', ?, ?, ?)",
                (f"{sid}#{ids[0]}", json.dumps(payload, ensure_ascii=False), 30.0))
            created += cur.rowcount
    conn.commit()
    return created


def apply_norm_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    """norm-check decisions → line_norm (status ok, model human:<who>).

    Only where the line still has the text the person saw: another reading, or another line
    under the same id after the sheet was segmented anew, needs a spelling of its own."""
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'norm-check' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for payload, verdict, reviewer in rows:
        v = json.loads(verdict) if verdict else {}
        seen = {ln["line_id"]: ln["orig"] for ln in json.loads(payload).get("lines") or []}
        for it in (v.get("lines") if isinstance(v, dict) else None) or []:
            text = (it.get("text") or "").strip()
            src = conn.execute("SELECT text FROM line_text WHERE line_id = ?",
                               (it.get("line_id"),)).fetchone()
            if not text or src is None or src[0] != seen.get(it["line_id"]):
                continue
            n += conn.execute(
                "UPDATE line_norm SET norm = ?, status = 'ok', reason = 'human',"
                " src_hash = ?, model = ? WHERE line_id = ?",
                (text, text_hash(src[0]), reviewer if str(reviewer).startswith("curated:")
                 else f"human:{reviewer}", it["line_id"])).rowcount
    conn.commit()
    return n


CTX_NORM_PROMPT = """You normalize lines from {context}. The image is the page;
below is the whole page as read by handwriting recognition (with errors), line
by line. Use the image and the neighbouring lines as context, but normalize ONLY
the lines marked with ">>".

For each marked line, return a normalized version in THE SAME language:
- fix evident recognition errors by looking at the image (wrong or missing
  letters, broken diacritics, words split or merged by mistake);
- modernize historical spelling to the modern standard of that language;
- do NOT translate, do NOT add or remove words, do NOT expand abbreviations;
- keep all numbers, dates, amounts exactly as written on the page;
- keep personal and place names; only fix obvious letter errors in them;
- the line must stay the same line: do not move text from neighbouring lines.

Page ({lang}):
{page}

Answer with JSON only: {{"lines": [{{"n": <number>, "text": "..."}}, ...]}} — one
entry per marked line, with its number."""


def normalize_in_context(conn: sqlite3.Connection, sheet_id: str, target_ids: set[str]) -> list[dict]:
    """Second attempt for rejected lines: the whole page as text and as an image.

    Needs a vision model on the cloud endpoint: MODEL if it is a cloud model,
    otherwise the [cloud] model.
    """
    from . import cloud
    from .db import DATA
    rows = conn.execute(
        "SELECT t.line_id, t.text, t.kind, t.lang FROM seg_line l JOIN line_text t"
        " ON t.line_id = l.id WHERE l.sheet_id = ? ORDER BY l.ordinal", (sheet_id,)).fetchall()
    img = conn.execute("SELECT image_path FROM sheet_orientation WHERE sheet_id = ?",
                       (sheet_id,)).fetchone()
    page = "\n".join(f"{'>>' if r['line_id'] in target_ids else '  '} {i}. {r['text']}"
                     for i, r in enumerate(rows, 1))
    langs = sorted({language_name(_lang(r)) for r in rows if r["line_id"] in target_ids})
    path = DATA / img[0] if img else None
    if path is not None:
        # The page at full resolution is a PNG of several MB; the model scales
        # it down anyway, so a ~1600 px JPEG is better to send.
        import cv2
        im = cv2.imread(str(path))
        if im is not None:
            k = 1600 / max(im.shape[:2])
            if k < 1:
                im = cv2.resize(im, (int(im.shape[1] * k), int(im.shape[0] * k)))
            path = DATA / "lines" / "ctxpage" / (sheet_id.replace("/", "__") + ".jpg")
            path.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(path), im, [cv2.IMWRITE_JPEG_QUALITY, 85])
        else:
            path = None
    name = MODEL[len(CLOUD_PREFIX):] if is_cloud(MODEL) else cfg("cloud", "model", "")
    raw = cloud.transcribe(path, None,
                           prompt=CTX_NORM_PROMPT.format(context=archive_context(),
                                                         lang=", ".join(langs), page=page),
                           json_mode=True, max_out=8192, model_name=name)
    got: dict[int, str] = {}
    try:
        data = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw or "", re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            data = None
    items = data.get("lines") if isinstance(data, dict) else None
    for e in items or []:
        if isinstance(e, dict) and isinstance(e.get("n"), int) and isinstance(e.get("text"), str):
            got[e["n"]] = e["text"]
    out = []
    for i, r in enumerate(rows, 1):
        if r["line_id"] not in target_ids:
            continue
        if i not in got:
            out.append({"line_id": r["line_id"], "status": "rejected",
                        "reason": "line missing from the answer", "norm": None, "draft": None,
                        "edit": None})
            continue
        status, reason, edit = check_norm(r["text"], got[i])
        out.append({"line_id": r["line_id"], "status": status, "reason": reason, "edit": edit,
                    "norm": got[i].strip() if status != "rejected" else None,
                    "draft": got[i].strip() if status == "rejected" else None})
    return out
