"""Structured facts from the recognised text.

The main rule: **every field must point to a line**; otherwise it is not a fact
but a guess, and it does not get into the database.

Why this is not a formality. HTR on handwriting gives a CER around 0.3, i.e.
roughly every third character is wrong. A model parsing such text will happily
"read" a surname that is not on the paper: it will look plausible, because it
is made of the same letters. Without a check such a surname would enter the
family tree as evidence, and later it would be impossible to tell it apart from
a real one.

So extraction is done in two steps:

1. The model extracts fields and **names the line number** it took each from.
2. We check whether the value really is in that line (`ground`). Not
   literally — at this CER literal matches are unattainable — but with a
   tolerance for distortion. The lower the score, the lower the trust; below
   GROUND_MIN the field is rejected altogether.

The bbox is not stored separately: it is derived from seg_line.boundary via
line_id. A second source of truth for the same geometry would only drift away
from the first.

This module also holds the small helpers shared by the text stages (layers,
persons, rag): language names, the archive description for prompts, and one
text-only LLM call that goes either to the local ollama or to the
provider-neutral cloud endpoint.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata

from . import vlm
from .config import cfg, env

# Below this match a field is considered not anchored to its line and is
# rejected. 0.6 follows from the nature of the errors: at CER ~0.3 a correctly
# read word usually matches by about 2/3, an invented one almost never.
GROUND_MIN = 0.6

# Note stored when a sheet has no recognised text (not a model failure).
NO_LINES = "no lines read"

# ---------------------------------------------------------------- languages and models

# Tesseract-style (ISO 639-2) codes, as the HTR stage stores them in
# line_text.lang, → the ISO 639-1 codes of the config.
_ISO3 = {"pol": "pl", "deu": "de", "ger": "de", "ukr": "uk", "rus": "ru", "lat": "la",
         "bel": "be", "ces": "cs", "slk": "sk", "hun": "hu", "ron": "ro", "lit": "lt",
         "lav": "lv", "slv": "sl", "hrv": "hr", "srp": "sr", "bul": "bg", "yid": "yi",
         "heb": "he", "ita": "it", "fra": "fr", "spa": "es", "por": "pt", "nld": "nl",
         "eng": "en", "swe": "sv", "dan": "da", "nor": "no", "fin": "fi", "est": "et",
         "mkd": "mk"}
# Language names for prompts, keyed by both kinds of code.
LANGUAGE_NAMES = {**vlm.LANG_NAMES,
                  **{k3: vlm.LANG_NAMES[k2] for k3, k2 in _ISO3.items() if k2 in vlm.LANG_NAMES}}


def language_name(code: str | None) -> str:
    """ISO 639-1/-2 code (or a Tesseract code like "pol+deu") → English name."""
    c = (code or "").split("+")[0].strip().lower()
    if not c:
        return "unknown"
    base, latin = (c[:-6], "-latin") if c.endswith("-latin") else (c, "")
    return vlm.lang_name(_ISO3.get(base, base) + latin)


def target_language() -> str:
    """Language of normalised text, translations and chat answers."""
    return language_name(cfg("archive", "target_language", "en"))


def archive_context() -> str:
    """One phrase describing the archive for LLM prompts."""
    return (f"a historical family archive (documents of {cfg('archive', 'year_min')}-"
            f"{cfg('archive', 'year_max')} in {vlm.languages_text()})")


# A model name with this prefix goes to the OpenAI-compatible endpoint of
# [cloud] ("cloud:" alone = [cloud] text_model); anything else is a local
# ollama model. Same convention as vlm.
CLOUD_PREFIX = vlm.CLOUD_PREFIX
is_cloud = vlm.is_cloud


def default_text_model() -> str:
    """Model for text-only stages (normalisation, translation, facts).

    ``METRIKON_TEXT_MODEL`` wins (an ollama name or ``cloud:<name>``); then the
    cloud ``text_model`` if the cloud is configured; then the local VLM.
    """
    if env("TEXT_MODEL"):
        return env("TEXT_MODEL")
    if cfg("cloud", "base_url", "") and cfg("cloud", "text_model", ""):
        return CLOUD_PREFIX + cfg("cloud", "text_model")
    return vlm.MODEL


def complete(prompt: str, model: str, json_mode: bool = False,
             n_predict: int = 900) -> tuple[str | None, str | None]:
    """One text-only request → (answer, error). Exactly one of them is None.

    error "network" means the local ollama stopped answering; callers use it to
    abort a run instead of rejecting every following line.
    """
    if is_cloud(model):
        from . import cloud
        try:
            text = cloud.generate(prompt, model[len(CLOUD_PREFIX):] or None, json_mode=json_mode,
                                  max_out=max(1024, int(n_predict) * 2))
        except Exception as exc:          # quota, budget, network
            return None, f"cloud: {str(exc)[:80]}"
        return (text, None) if text is not None else (None, "cloud: refused")
    payload = {"model": model, "prompt": prompt, "stream": False,
               "options": {"temperature": 0, "num_predict": n_predict, "num_ctx": 16384}}
    if json_mode:
        payload["format"] = "json"
    res = vlm._post(payload)
    if not res or res.get("error"):
        return None, vlm.last_error or "refused"
    return res.get("response") or "", None


# ---------------------------------------------------------------- schemas

# Schemas by document type. A field is (name, description for the model).
#
# Types are grouped by what can actually be extracted from them, not by their
# name: a receipt and a tax book yield the same things (payer, house, amount),
# court papers yield parties and a case.
SCHEMAS: dict[str, list[tuple[str, str]]] = {
    # Usually the largest group. Few facts per sheet, but among them the house
    # number, which is the strongest identity signal for a person.
    "tax": [
        ("payer", "who pays: surname and given name"),
        ("house_no", "house number or conscription number"),
        ("amount", "amount with currency, as written"),
        ("tax_kind", "kind of payment or tax"),
        ("period", "for which year or period"),
        ("authority", "office or cash desk that issued it"),
        ("place", "town or village"),
        ("date", "date of the document"),
    ],
    # Dense in family relations: seller, buyer, boundary neighbours are ready
    # edges of the graph.
    "land": [
        ("seller", "who sells or cedes"),
        ("buyer", "who buys or acquires"),
        ("parcel_no", "parcel number"),
        ("house_no", "conscription (house) number"),
        ("area", "area: morgs, square fathoms, hectares"),
        ("price", "price with currency"),
        ("neighbour", "neighbour at the boundary (each one separately)"),
        ("witness", "witness"),
        ("place", "town or village"),
        ("date", "date"),
    ],
    # Few, but the most valuable: direct family relations without intermediaries.
    "metrical": [
        ("person", "the person the extract is about"),
        ("father", "father"),
        ("mother", "mother"),
        ("spouse", "wife or husband"),
        ("birth_date", "date of birth or baptism"),
        ("death_date", "date of death"),
        ("marriage_date", "date of marriage"),
        ("house_no", "house number"),
        ("place", "town or village"),
        ("godparent", "godfather or godmother"),
    ],
    # Decisions, summons, notices, court papers.
    "court": [
        ("party", "party to the case (each one separately)"),
        ("case_no", "case or letter number"),
        ("authority", "court or office that issued it"),
        ("subject", "what it is about, in one line"),
        ("amount", "amount, if mentioned"),
        ("deadline", "deadline or date of appearance"),
        ("place", "town or village"),
        ("date", "date of the document"),
    ],
}

# Sheet type → schema. What is not here is not parsed yet: either there are too
# few facts (photo, song, prayer) or the class is too uncertain (unknown).
DOC_SCHEMA = {
    "receipt": "tax", "tax-book": "tax", "insurance": "tax",
    "contract": "land", "land-register": "land", "inheritance": "land",
    "metrical-extract": "metrical", "certificate": "metrical",
    "decree": "court", "court": "court", "summons": "court",
    "notice": "court", "military": "court", "letter": "court",
}

PROMPT = """You are reading ONE document from {context}.

The text below was produced by handwriting recognition and CONTAINS ERRORS.
Some lines are badly garbled. That is expected.

Lines are numbered. Extract only the fields listed below.

{fields}

Rules — the first one matters most:
- For EVERY value you must give the number of the line you took it from.
  A value you cannot point to a line for must be omitted entirely.
- Copy the value as it appears in that line. Do not correct spelling, do not
  translate, do not modernise, do not expand abbreviations.
- If a line is too garbled to read, skip it. Do NOT guess what it "should" say.
- Omit any field you do not find. An empty answer is a correct answer.
- A field may repeat (several neighbours, several parties): give each
  separately with its own line number.

Answer with JSON only, in this shape:
{{"facts": [{{"field": "...", "value": "...", "line": 12}}]}}

TEXT:
{text}
"""


# Grounding guards against invention, but not against mixing up fields: the
# name of a district court recorded as `amount` IS present in the line, so it
# passes the check. Therefore every field must also look like itself.
NEEDS_DIGIT = {"amount", "house_no", "parcel_no", "case_no", "date",
               "birth_date", "death_date", "marriage_date", "deadline", "area",
               "price", "period"}
NEEDS_LETTERS = {"payer", "seller", "buyer", "party", "witness", "neighbour",
                 "person", "father", "mother", "spouse", "godparent",
                 "authority", "place", "tax_kind", "subject"}


# Numbers and dates written in words ("czternastego czerwca roku tysiąc ośmset
# ośmdziesiątego piątego" was being rejected as "a date without digits"). Stems
# of months, numerals and currencies in Polish, Ukrainian/Russian and German.
_NUM_WORDS = re.compile(
    r"(stycz|lut|marz|kwie|maj|czerw|lip|sierp|wrze|paźdz|pazdz|listop|grud|"
    r"січ|лют|берез|квіт|трав|черв|лип|серп|верес|жовт|листоп|груд|"
    r"янв|февр|март|апрел|июн|июл|август|сентяб|октяб|нояб|декаб|"
    r"jän|janu|febr|märz|april|juni|juli|augu|septem|oktob|novem|dezem|"
    r"tysiąc|tysiac|тисяч|тысяч|tausend|"
    r"jeden|dwa|trzy|cztery|pięć|sześć|siedem|osiem|ośm|dziewięć|dziesię|dwadzie|"
    r"trzydzie|czterdzie|pięćdzie|sto|set|naście|nascie|dzieści|dziesiąt|sześ|szes|pięci|"
    r"piętna|siedm|ośmi|tygod|miesi|один|два|три|чотир|п.ят|шіст|сім|вісім|"
    r"дев.ят|десят|сорок|сто|zło|złot|kor|halerz|groszy|grosz|rubl|руб|корон|зол)", re.I)


def type_ok(field: str, value: str) -> bool:
    """Whether the value looks like its field.

    A deliberately coarse check: an amount must have a digit, a name must have
    letters and mostly not only digits. Stricter rules would hurt here: the
    documents contain amounts written in words ("osiemdziesiąt osiem złotych")
    and numbers with letters ("№ 198/b").
    """
    digits = sum(ch.isdigit() for ch in value)
    letters = sum(ch.isalpha() for ch in value)
    if (field in NEEDS_DIGIT and digits == 0 and not _NUM_WORDS.search(value)
            and not re.search(r"\b[IVXLC]{1,6}\b", value)):
        return False
    if field in NEEDS_LETTERS:
        if letters < 2:
            return False
        # The name of an office with a number is fine; bare digits as a name are not.
        if digits > letters:
            return False
    return True


def text_hash(text: str) -> str:
    """Fingerprint of a line's text: shows that grounding was measured against
    another version of the reading and the fact has to be re-checked."""
    import hashlib
    return hashlib.sha256(_norm(text).encode()).hexdigest()[:12]


def _norm(s: str) -> str:
    """Comparison form: no case, no diacritics, no punctuation.

    Grounding is measured exactly like this because HTR mostly confuses
    diacritics and case rather than the letter itself. Otherwise a correctly
    found "Nowak" would not match the recognised "Nowak," and we would reject
    a real fact.
    """
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^\w\s]", " ", s).strip()


def _lev(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _dehyphen(value: str) -> str:
    """"Mi- kołaja" → "Mikołaja": the model sometimes returns a value with a line-break hyphen."""
    return re.sub(r"(\w)[-=¬]\s+(\w)", r"\1\2", value)


def ground(value: str, line_text: str) -> float:
    """0..1 — how much the value is really present in the line.

    A literal occurrence cannot be required: the line was read with errors,
    and a correctly extracted value often differs from what is written in it.
    So we look for the best window of the same length and measure edit distance.
    """
    v, t = _norm(_dehyphen(value)), _norm(line_text)
    if not v or not t:
        return 0.0
    if v in t:
        return 1.0
    if len(v) > len(t):
        return max(0.0, 1.0 - _lev(v, t) / len(v))
    best = min(_lev(v, t[i:i + len(v)]) for i in range(len(t) - len(v) + 1))
    return max(0.0, 1.0 - best / len(v))


# Neighbouring lines only with a higher bar: short values (a date, an amount)
# are almost always "found" inexactly somewhere nearby.
NEAR_MIN = 0.85
FAR_MIN = 0.95
WORDS_WINDOW = 6


def _join(a: str, b: str) -> str:
    """A line and the next one as a whole; a "Now-"/"Now=" hyphenation is joined without a space."""
    a = a.rstrip()
    if a.endswith(("-", "=", "¬")):
        return a[:-1] + b.lstrip()
    return a + " " + b.lstrip()


def ground_near(value: str, lines: list[dict], idx: int) -> tuple[float, int]:
    """(score, line index) — look for the value in line idx and around it.

    Human review of fact-check cards showed that nearly every value rejected by
    the check was on the sheet: the model had simply pointed at a neighbouring
    line, or the value continued onto the next one. So besides the line itself
    we look at lines ±1 and at the line joined with its neighbour (with
    hyphenation). The fact is anchored to the line where the value starts.
    """
    g = ground(value, lines[idx]["text"])
    if g >= GROUND_MIN or not lines:
        return g, idx
    best = (g, idx)
    cands = []
    if idx + 1 < len(lines):
        cands += [(lines[idx + 1]["text"], idx + 1),
                  (_join(lines[idx]["text"], lines[idx + 1]["text"]), idx)]
    if idx > 0:
        cands += [(lines[idx - 1]["text"], idx - 1),
                  (_join(lines[idx - 1]["text"], lines[idx]["text"]), idx - 1)]
    for text, j in cands:
        gj = ground(value, text)
        if gj >= NEAR_MIN and gj > best[0]:
            best = (gj, j)
    if best[0] >= GROUND_MIN:
        return best
    # The model may also have pointed at a distant line: then anywhere on the
    # page, but almost literally, and the fact is anchored where the value is.
    for j in range(len(lines)):
        for text in (lines[j]["text"],
                     _join(lines[j]["text"], lines[j + 1]["text"]) if j + 1 < len(lines) else None):
            if text is None:
                continue
            gj = ground(value, text)
            if gj >= FAR_MIN and gj > best[0]:
                best = (gj, j)
    if best[0] >= GROUND_MIN:
        return best
    # Tables (payment books): "Podatek" and "gruntowy", "Jan" and "Nowak" are
    # separate cells, i.e. separate lines, not necessarily adjacent. Accepted
    # only if EVERY word of the value (3+ letters, at least two of them) is
    # almost literally in the lines nearby; anchored to the first word's line.
    words = [w for w in _norm(_dehyphen(value)).split() if len(w) >= 3]
    if len(words) >= 2:
        lo, hi = max(0, idx - WORDS_WINDOW), min(len(lines), idx + WORDS_WINDOW + 1)
        found = []
        for w in words:
            hit = None
            for j in range(lo, hi):
                if ground(w, lines[j]["text"]) >= NEAR_MIN:
                    hit = j
                    break
            if hit is None:
                break
            found.append(hit)
        if len(found) == len(words):
            return NEAR_MIN, found[0]
    return best


def sheet_lines(conn: sqlite3.Connection, sheet_id: str) -> list[dict]:
    """Recognised lines of a sheet in reading order."""
    return [{"line_id": r["id"], "text": r["text"]} for r in conn.execute(
        "SELECT l.id, t.text FROM seg_line l JOIN line_text t ON t.line_id = l.id"
        " WHERE l.sheet_id = ? AND TRIM(t.text) <> '' ORDER BY l.ordinal",
        (sheet_id,))]


def extract(conn: sqlite3.Connection, sheet_id: str, schema: str,
            model: str | None = None) -> dict:
    """Facts of one sheet. Returns {'facts': [...], 'rejected': n, 'note': ...}."""
    lines = sheet_lines(conn, sheet_id)
    if not lines:
        return {"facts": [], "rejected": 0, "note": NO_LINES}
    fields = "\n".join(f"- {n}: {d}" for n, d in SCHEMAS[schema])
    numbered = "\n".join(f"{i}. {ln['text']}" for i, ln in enumerate(lines, 1))
    raw, err = complete(PROMPT.format(context=archive_context(), fields=fields, text=numbered),
                        model or default_text_model(), json_mode=True, n_predict=900)
    if raw is None:
        return {"facts": [], "rejected": 0, "note": f"model: {err or 'refused'}"}
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {"facts": [], "rejected": 0, "note": "answer is not JSON"}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"facts": [], "rejected": 0, "note": "broken JSON"}

    known = {n for n, _ in SCHEMAS[schema]}
    out, rejected, rej_items = [], 0, []
    for f in data.get("facts") or []:
        if not isinstance(f, dict):
            rejected += 1
            continue
        field, value = f.get("field"), str(f.get("value") or "").strip()
        idx = f.get("line")
        if field not in known or not value:
            rejected += 1
            continue
        # A line number out of range — the model invented it, like everything
        # else in this record.
        if not isinstance(idx, int) or not (1 <= idx <= len(lines)):
            rejected += 1
            continue
        if not type_ok(field, value):
            ln = lines[idx - 1]
            rejected += 1
            rej_items.append({"field": field, "value": value[:300], "line_id": ln["line_id"],
                              "reason": "type", "grounded": None})
            continue
        g, j = ground_near(value, lines, idx - 1)
        ln = lines[j]
        if g < GROUND_MIN:
            rejected += 1
            rej_items.append({"field": field, "value": value[:300], "line_id": ln["line_id"],
                              "reason": "ground", "grounded": round(g, 3)})
            continue
        out.append({"field": field, "value": value[:300],
                    "line_id": ln["line_id"], "grounded": round(g, 3),
                    "text_hash": text_hash(ln["text"])})
    return {"facts": out, "rejected": rejected, "note": None, "rejected_items": rej_items}


def run(conn: sqlite3.Connection, limit: int | None = None, redo: bool = False,
        progress=None, model: str | None = None) -> dict:
    """Parse the sheets whose type has a schema."""
    done = set() if redo else {r[0] for r in conn.execute("SELECT sheet_id FROM fact_run")}
    rows = conn.execute(
        "SELECT f.sheet_id, f.doc_type FROM sheet_class_final f"
        " JOIN sheet s ON s.id = f.sheet_id ORDER BY f.sheet_id").fetchall()
    todo = [r for r in rows
            if r["doc_type"] in DOC_SCHEMA and r["sheet_id"] not in done]
    if limit:
        todo = todo[:limit]
    mdl = model or default_text_model()
    stats = {"sheets": 0, "facts": 0, "rejected": 0, "empty": 0, "by_field": {}}
    for i, r in enumerate(todo, 1):
        schema = DOC_SCHEMA[r["doc_type"]]
        res = extract(conn, r["sheet_id"], schema, mdl)
        for f in res["facts"]:
            conn.execute(
                "INSERT OR IGNORE INTO fact (sheet_id, doc_type, field, value,"
                " line_id, grounded, text_hash, model) VALUES (?,?,?,?,?,?,?,?)",
                (r["sheet_id"], r["doc_type"], f["field"], f["value"],
                 f["line_id"], f["grounded"], f["text_hash"], mdl))
            stats["by_field"][f["field"]] = stats["by_field"].get(f["field"], 0) + 1
        # Rejected values go to human review. The sheet is parsed anew, so the
        # sheet's old rejections are no longer relevant either.
        conn.execute("DELETE FROM fact_rejected WHERE sheet_id = ?", (r["sheet_id"],))
        conn.executemany(
            "INSERT OR IGNORE INTO fact_rejected (sheet_id, doc_type, field, value, line_id,"
            " reason, grounded, model) VALUES (?,?,?,?,?,?,?,?)",
            [(r["sheet_id"], r["doc_type"], x["field"], x["value"], x["line_id"],
              x["reason"], x["grounded"], mdl) for x in res.get("rejected_items") or []])
        conn.execute(
            "INSERT OR REPLACE INTO fact_run (sheet_id, doc_type, n_fields,"
            " n_rejected, note, model) VALUES (?,?,?,?,?,?)",
            (r["sheet_id"], r["doc_type"], len(res["facts"]), res["rejected"],
             res["note"], mdl))
        conn.commit()
        stats["sheets"] += 1
        stats["facts"] += len(res["facts"])
        stats["rejected"] += res["rejected"]
        stats["empty"] += (0 if res["facts"] else 1)
        if progress and (i % 10 == 0 or i == len(todo)):
            progress(f"{i}/{len(todo)} sheets  facts {stats['facts']}"
                     f"  rejected {stats['rejected']}")
    return stats


def reground(conn: sqlite3.Connection, drop: bool = False, progress=None) -> dict:
    """Re-check facts against the CURRENT text of their lines.

    Needed every time HTR is re-run. A fact is anchored not just to a line but
    to how that line was read at the time: a better model changes the text,
    and the anchoring silently goes stale — in the database the fact still
    looks valid. After a re-run of HTR on handwriting, over a tenth of the
    facts went stale in our experiments.

    `drop` — delete those that no longer pass the threshold. Without it we only
    update the score: it helps to see the scale before deleting anything.
    """
    rows = conn.execute(
        "SELECT f.id, f.field, f.value, f.grounded, f.text_hash, t.text, f.sheet_id, f.line_id"
        "  FROM fact f JOIN line_text t ON t.line_id = f.line_id"
        # Confirmed by a person on a fact-check card — not checked against the
        # text: it was asked precisely because the line's text did not contain it.
        " WHERE f.model NOT LIKE 'human:%'").fetchall()
    st = {"checked": 0, "changed": 0, "stale": 0, "dropped": 0}
    for r in rows:
        st["checked"] += 1
        h = text_hash(r["text"])
        # Not only changed text. A fact that once lost its anchoring must be
        # re-checked every time too: otherwise a run WITHOUT --drop updates the
        # hash, the fact looks "fresh", and the next run WITH --drop no longer
        # sees it — and fields with score 0.0 stay in the database.
        if h == r["text_hash"] and (r["grounded"] or 0) >= GROUND_MIN:
            continue
        if h != r["text_hash"]:
            st["changed"] += 1
        g = ground(r["value"], r["text"])
        if g < GROUND_MIN:
            # The value may have moved to a neighbouring line (ground_near).
            lines = sheet_lines(conn, r["sheet_id"])
            idx = next((i for i, ln in enumerate(lines) if ln["line_id"] == r["line_id"]), None)
            if idx is not None:
                g, _ = ground_near(r["value"], lines, idx)
        if g < GROUND_MIN:
            st["stale"] += 1
            if drop:
                conn.execute("DELETE FROM fact WHERE id = ?", (r["id"],))
                st["dropped"] += 1
                continue
        conn.execute("UPDATE fact SET grounded = ?, text_hash = ? WHERE id = ?",
                     (round(g, 3), h, r["id"]))
    conn.commit()
    if progress:
        progress(f"checked {st['checked']}, text changed in {st['changed']},"
                 f" lost anchoring {st['stale']}")
    return st


# ---------------------------------------------------------------- human review of rejected values

CHECK_CHOICES = [["", "— choose —"],
                 ["yes", "yes, exactly this is on the sheet"],
                 ["other", "it is there, but written differently"],
                 ["no", "this is not on the sheet"]]
CHECK_PER_CARD = 12


def _label(field: str) -> str:
    for fields in SCHEMAS.values():
        for n, d in fields:
            if n == field:
                return d.split(":")[0]
    return field


def _asks(field: str, value: str) -> str:
    """The question of a card about one value, without the number of its frame."""
    return f"{_label(field)}: “{value}”"


def asked_about(conn: sqlite3.Connection, sheet_id: str, question: dict) -> sqlite3.Row | None:
    """The rejected value a person was asked about. Its words decide and not its number: after
    `facts --redo` SQLite gives the numbers out again, to other values."""
    rows = conn.execute("SELECT * FROM fact_rejected WHERE sheet_id = ? ORDER BY id <> ?, id",
                        (sheet_id, question["rej"]))
    return next((r for r in rows
                 if question["label"].startswith(_asks(r["field"], r["value"]))), None)


def build_check_cards(conn: sqlite3.Connection, progress=None) -> int:
    """"Is this on the sheet?" cards from rejected values, grouped by sheet.

    One card — one sheet (up to CHECK_PER_CARD values): a person studies the
    document once and answers several questions. Above the fields is the part
    of the sheet with numbered frames around the lines the model pointed at;
    the number in the question is the frame number.
    """
    from .htr.gt import block_image, page_image
    from .db import DATA
    rows = conn.execute(
        "SELECT r.id, r.sheet_id, r.field, r.value, r.line_id, r.reason, l.ordinal"
        "  FROM fact_rejected r JOIN seg_line l ON l.id = r.line_id"
        " WHERE r.reason IN ('ground', 'type')"
        " ORDER BY r.sheet_id, l.ordinal").fetchall()
    asked = {(target.rpartition("#")[0], q["label"].rpartition(" — frame ")[0])
             for target, payload in conn.execute(
                 "SELECT target, payload FROM review_task WHERE kind = 'fact-check'")
             for q in json.loads(payload).get("fields") or []}
    by_sheet: dict[str, list] = {}
    for r in rows:
        if (r["sheet_id"], _asks(r["field"], r["value"])) not in asked:
            by_sheet.setdefault(r["sheet_id"], []).append(r)
    created = 0
    for sid, items in by_sheet.items():
        sheet = conn.execute(
            "SELECT d.filename, d.folder FROM sheet s JOIN document d ON d.id = s.document_id"
            " WHERE s.id = ?", (sid,)).fetchone()
        for k in range(0, len(items), CHECK_PER_CARD):
            part = items[k:k + CHECK_PER_CARD]
            ids = sorted({x["line_id"] for x in part},
                         key=lambda i: next(x["ordinal"] for x in part if x["line_id"] == i))
            try:
                page = str(page_image(conn, ids).relative_to(DATA))
                img = str(block_image(conn, ids).relative_to(DATA))
            except Exception:
                continue                      # the sheet image cannot be read
            fields = [{"name": f"r{x['id']}", "rej": x["id"],
                       "label": f"{_asks(x['field'], x['value'])} — frame {ids.index(x['line_id']) + 1}",
                       "value": "", "choices": CHECK_CHOICES} for x in part]
            payload = {
                "question": "Is this really written on the sheet?",
                "document": sheet["filename"], "folder": sheet["folder"],
                "images": [page, img],
                "captions": ["whole page: frames mark the lines we ask about (click to enlarge)",
                             "the same lines, closer"],
                "hint": ("The model extracted these values, but the check found them neither "
                         "in the recognised line nor in its neighbours. Look at the page: if "
                         "the value is there (anywhere, not necessarily inside the frame), "
                         "answer “yes”; if it is there but written differently, answer "
                         "“differently” and write how exactly in the field below."),
                "fields": fields,
                "rejected_ids": [x["id"] for x in part],
                "submit": "Confirm",
            }
            cur = conn.execute(
                "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                " VALUES ('fact-check', ?, ?, ?)",
                (f"{sid}#{text_hash(' '.join(q['label'] for q in fields))}",
                 json.dumps(payload, ensure_ascii=False), 40.0))
            created += cur.rowcount
    conn.commit()
    if progress:
        progress(f"fact-check cards: {created}")
    return created


def apply_check_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    """"yes" on a fact-check card — the value becomes a fact (grounded 1.0, a human decision)."""
    rows = conn.execute(
        "SELECT t.target, t.payload, d.verdict, d.reviewer, d.note FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'fact-check' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for target, payload, verdict, reviewer, note in rows:
        v = json.loads(verdict) if verdict else {}
        if not isinstance(v, dict):
            continue
        fields = json.loads(payload).get("fields") or []
        others = [fl for fl in fields if v.get(fl["name"]) == "other"]
        # "Differently" with a note: one such value — the whole note; several —
        # the note comma-separated in the same order ("marca, września,
        # grudnia"). Otherwise one cannot tell which value the note belongs to.
        parts = [x.strip() for x in (note or "").split(",")]
        fix_of = ({others[0]["name"]: (note or "").strip()} if len(others) == 1 else
                  {fl["name"]: x for fl, x in zip(others, parts)}
                  if len(others) > 1 and len(parts) == len(others) else {})
        for fl in fields:
            ans = v.get(fl["name"])
            fixed = fix_of.get(fl["name"]) if ans == "other" else None
            if ans != "yes" and not fixed:
                continue
            r = asked_about(conn, target.rpartition("#")[0], fl)
            if r is None:
                continue
            txt = conn.execute("SELECT text FROM line_text WHERE line_id = ?",
                               (r["line_id"],)).fetchone()
            cur = conn.execute(
                "INSERT OR IGNORE INTO fact (sheet_id, doc_type, field, value, line_id,"
                " grounded, text_hash, model) VALUES (?,?,?,?,?,?,?,?)",
                (r["sheet_id"], r["doc_type"], r["field"], fixed or r["value"], r["line_id"],
                 1.0, text_hash(txt[0]) if txt else None, f"human:{reviewer}"))
            n += cur.rowcount
    conn.commit()
    return n


def reconsider_rejected(conn: sqlite3.Connection) -> dict:
    """Rejected values once more — now with neighbouring lines (ground_near).

    What is found becomes a fact and leaves fact_rejected; open fact-check
    cards that nobody has answered yet are rebuilt from the rest.
    """
    st = {"checked": 0, "rescued": 0}
    rows = conn.execute("SELECT * FROM fact_rejected WHERE reason IN ('ground', 'type')").fetchall()
    cache: dict = {}
    for r in rows:
        st["checked"] += 1
        lines = cache.get(r["sheet_id"]) or cache.setdefault(r["sheet_id"], sheet_lines(conn, r["sheet_id"]))
        idx = next((i for i, ln in enumerate(lines) if ln["line_id"] == r["line_id"]), None)
        if idx is None or not type_ok(r["field"], r["value"]):
            continue
        g, j = ground_near(r["value"], lines, idx)
        if g < GROUND_MIN:
            continue
        ln = lines[j]
        conn.execute(
            "INSERT OR IGNORE INTO fact (sheet_id, doc_type, field, value, line_id, grounded,"
            " text_hash, model) VALUES (?,?,?,?,?,?,?,?)",
            (r["sheet_id"], r["doc_type"], r["field"], r["value"], ln["line_id"],
             round(g, 3), text_hash(ln["text"]), r["model"]))
        conn.execute("DELETE FROM fact_rejected WHERE id = ?", (r["id"],))
        # This value is no longer asked about — remove it from the open card too.
        st["rescued"] += 1
    # Cards without a single decision — rebuild from what remains.
    conn.execute("DELETE FROM review_task WHERE kind = 'fact-check' AND state = 'open'"
                 " AND NOT EXISTS (SELECT 1 FROM review_decision d WHERE d.task_id = review_task.id)")
    conn.commit()
    st["cards"] = build_check_cards(conn)
    return st
