"""Documentary life stories for the books: a dossier per person -> a language model.

The books are meant as a documentary about each member of the family, not a
list of records. The DOSSIER is only what the archive holds: family and events
from the tree (the same GEDCOM as in Gramps Web, see directory.load), the
documents that name the person with the line that names them and the machine
translation, and family testimony (family_known notes, reviewers' notes on
mentions, lines of the knowledge file ``[paths] knowledge`` that name the
person). The model writes a narrative in the voice of a documentary film;
the historical background of the period is allowed as a backdrop, never as a
fact about the person.

The request goes through metrikon.cloud (any OpenAI-compatible endpoint, with
its budget guard) with a strict JSON schema (sections -> paragraphs). The text
is cached in the table ``biography`` under the hash of model + prompt + schema
+ language + dossier: a re-run costs nothing until the dossier changes.

Lessons kept from real use:

- The dossier lists the YEARS OF DOCUMENTS ("Document years ... NOT years of
  life"), and the person's name goes WITHOUT the namesake note of the tree
  ("(father X, 1844–1909)"): those are document years, and the model read them
  as years of life ("born 1844, died 1909" for a man who died decades earlier).
- Every claim must be grounded in the dossier; the prompt forbids invented
  names, dates, relations, sums, occupations, feelings and scenes, asks to name
  contradictions instead of smoothing them and to cite documents by name.
- Translations are machine-made and may misread names; the model is told so.
- Little material -> a short text: one paragraph for a person named in one
  line of one document, no filler.

PRIVACY: dossiers and life stories describe real, possibly living people. The
cache lives in the archive database under ``data/``; the books under
``data/export/books/``. Keep them private; do not publish them without the
consent of the family.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from ..config import cfg
from ..config import path as cfg_path
from ..family_known import KNOWN_BASE
from . import labels

# Documents where the person acts (buys, inherits, goes to court) come first;
# tax receipts, where a name is only a payer, last.
ROLE_RANK = {"buyer": 0, "seller": 0, "heir": 1, "plaintiff": 1, "defendant": 1, "deceased": 1,
             "guardian": 2, "ward": 2, "witness": 2, "spouse": 2, "sender": 2, "party": 3,
             "owner": 3, "child": 3, "parent": 3, "addressee": 4, "neighbour": 4, "payer": 6}
TAX = {"receipt", "tax-book"}
MAX_CHARS = 60000          # dossier size cap (characters)
MAX_TRANSLATION = 3500     # per document in the dossier
ANSWER_SCHEMA = {"type": "object", "properties": {"sections": {"type": "array", "items": {
    "type": "object", "properties": {"title": {"type": "string"},
                                     "paragraphs": {"type": "array", "items": {"type": "string"}}},
    "required": ["title", "paragraphs"]}}}, "required": ["sections"]}

PROMPT = """You are an author of documentary films and books about the history of families.
Write the documentary story of the life of one person from the family archive "{archive}"{setting}.
Write in {language}, in the lively but restrained voice of a documentary narrator.

HARD RULES
- Facts about the person and the family come ONLY from the dossier below. Do not invent
  names, dates, family relations, sums, occupations, character traits, feelings or scenes.
  Where the dossier is incomplete, say so ("the documents are silent", "probably", "one can
  only assume").
- Years of documents are NOT years of life. State a year of birth or death only if the
  dossier gives it under "Life years" or as an event; a document year only says the person
  was named in a document that year.
- Historical background of the place and period is allowed and welcome, but only as a
  backdrop, never as a fact about the person, and chronologically exact: never move events of
  later years into earlier ones. {context}Do not invent motives or feelings.
- Refer to documents in the text: (document title, year), as they are named in the dossier.
- The translations are machine-made and may misread names; do not smooth over
  contradictions, name them.
- Lines under "Family testimony" are the family's knowledge; they take precedence over the
  documents.

FORM (JSON by the schema)
- sections: {nsec} sections by stages of life or by themes (origins, family, land and
  household, lawsuits, wars, last years, legacy); title: a short section title (2-6 words,
  no number); paragraphs: paragraphs of 3-6 sentences.
- Length: at least {words} words in total, at least {per} words per section (there is
  enough material: tell about EVERY document in the dossier: what happened in it, who else
  is named, which sums, plots, witnesses; and explain the background of the time). Do not
  repeat the same fact.
- No introductory phrases about yourself, no moralising conclusions, no markdown.

DOSSIER
{dossier}
"""

LINEAGE_PROMPT = """You are an author of documentary films and books about the history of families.
Write the PROLOGUE of a documentary book about the {surname} lineage from the family archive
"{archive}"{setting}. Write in {language}, in the voice of a documentary narrator.

HARD RULES: facts about the lineage come only from the material below (people, years, events,
places); do not invent names, dates or relations. Years of documents are not years of life.
Historical background only as a backdrop and chronologically exact. {context}Where material
is lacking, say so.

FORM (JSON by the schema): 3-5 sections (title: 2-6 words), about {words} words in total:
where the lineage comes from and where it lived; generations and branches (who descends from
whom, which families it married into); land, household, lawsuits; wars and changes of rule in
the lineage's fate; what remains: documents and memory.

MATERIAL
{material}
"""


class Disabled(RuntimeError):
    """No language model configured: nothing is sent anywhere."""


def _client(client=None):
    if client is not None:
        return client
    from .. import cloud
    return cloud


def require_model(client=None) -> None:
    """Fail with a clear message, before any request, when no endpoint is set."""
    c = _client(client)
    if not c.enabled():
        raise Disabled("documentary books need a language model: set [cloud] base_url and "
                       "text_model in metrikon.toml (an OpenAI-compatible endpoint). Nothing "
                       "was sent over the network.")


def model_name(client=None) -> str:
    """[books] model, else [cloud] text_model (else [cloud] model)."""
    name = str(cfg("books", "model", "") or "")
    if name:
        return name
    try:
        return _client(client).text_model()
    except RuntimeError as exc:         # cloud.CloudDisabled
        raise Disabled(f"no model for the books: set [books] model or [cloud] text_model"
                       f" ({exc})") from None


def apply_budget(client=None) -> None:
    """[books] budget_tokens: a token ceiling for this run, if the cloud has none
    (a lineage book requests a life story for every member)."""
    n = int(cfg("books", "budget_tokens", 0) or 0)
    c = _client(client)
    if n > 0 and not getattr(c, "BUDGET", 0):
        c.BUDGET = n


def _language(lang: str | None) -> str:
    from ..vlm import lang_name
    return lang_name(lang or labels.language())


def _setting() -> str:
    s = str(cfg("books", "setting", "") or cfg("gedcom", "home_place", "") or "")
    return f" ({s})" if s else ""


def _context() -> str:
    c = str(cfg("books", "historical_context", "") or "").strip()
    return f"The period and place, for background: {c} " if c else ""


# Cache of generated texts. dossier_hash covers model, prompt, answer schema,
# language and the dossier itself, so any change makes a new request.
SCHEMA = """
CREATE TABLE IF NOT EXISTS biography (
    key          TEXT PRIMARY KEY,     -- person_key() or 'lineage:<surname>'
    name         TEXT,
    dossier_hash TEXT NOT NULL,
    model        TEXT,
    text         TEXT NOT NULL,        -- '## title' + paragraphs
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def keep_texts(keep: bool | None = None) -> bool:
    """Reuse a stored life story even when its dossier, model or prompt changed
    ([books] keep_texts). For texts the family has already read: they stay as
    they are, and only persons without a text get one. ``keep`` (from
    ``--fresh``) overrides the setting for one run."""
    return bool(cfg("books", "keep_texts", False)) if keep is None else bool(keep)


def _cached(conn: sqlite3.Connection, key: str, h: str, keep: bool) -> tuple[str, bool] | None:
    """(text, stale) from the cache: the exact hash, or with ``keep`` any text
    stored under the key (stale = written from an older dossier)."""
    row = conn.execute("SELECT text FROM biography WHERE key = ? AND dossier_hash = ?",
                       (key, h)).fetchone()
    if row:
        return row[0], False
    if keep:
        row = conn.execute("SELECT text FROM biography WHERE key = ?", (key,)).fetchone()
        if row:
            return row[0], True
    return None


def pid_of(gid: str) -> int:
    return int(str(gid).lstrip("I"))


def person_key(conn: sqlite3.Connection, gid: str) -> str:
    """A stable key: the person number changes with every identity run, the
    smallest mention id does not ('k<id>' for people from family testimony)."""
    n = pid_of(gid)
    if n >= KNOWN_BASE:
        return f"k{n - KNOWN_BASE}"
    m = conn.execute("SELECT MIN(mention_id) FROM person_link WHERE person_id = ?",
                     (n,)).fetchone()[0]
    return f"m{m}" if m is not None else f"p{n}"


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                             (table,)).fetchone())


def n_documents(conn: sqlite3.Connection, gid: str) -> int:
    """All documents naming the person (not only those that fit the dossier)."""
    n = pid_of(gid)
    if n >= KNOWN_BASE:
        return 0
    return conn.execute("SELECT COUNT(DISTINCT s.document_id) FROM person_link l"
                        " JOIN person_mention pm ON pm.id = l.mention_id"
                        " JOIN sheet s ON s.id = pm.sheet_id WHERE l.person_id = ?",
                        (n,)).fetchone()[0]


def documents(conn: sqlite3.Connection, pid: int) -> list[dict]:
    """Documents naming the person: year, title, roles, lines with the name, translation."""
    from ..docyear import _ensure as ensure_document_year
    ensure_document_year(conn)
    docs: dict[str, dict] = {}
    for doc, title, year, role, dtype, line, sheet, folder in conn.execute(
            "SELECT d.id, d.filename, COALESCE(dy.year, d.year_hint), pm.role, pm.doc_type,"
            "       t.text, pm.sheet_id, d.folder"
            "  FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
            "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
            "  LEFT JOIN document_year dy ON dy.document_id = d.id"
            "  LEFT JOIN line_text t ON t.line_id = pm.line_id WHERE l.person_id = ?", (pid,)):
        t = re.sub(r"\.pdf$", "", title, flags=re.IGNORECASE)
        # A title that is only a year ("1920", "1931-2") says nothing: add the folder.
        if re.fullmatch(r"[\d\s_\-–()]+", t):
            t = f"{folder} · {t}"
        d = docs.setdefault(doc, {"id": doc, "title": t, "year": year, "roles": set(),
                                  "types": set(), "lines": [], "sheets": []})
        d["roles"].add(role)
        d["types"].add(dtype)
        if line and line not in d["lines"]:
            d["lines"].append(line)
        if sheet not in d["sheets"]:
            d["sheets"].append(sheet)
    for d in docs.values():
        d["rank"] = min(ROLE_RANK.get(r, 5) for r in d["roles"]) + (5 if d["types"] <= TAX else 0)
        d["tr"] = "\n".join(t for (t,) in conn.execute(
            f"SELECT text FROM sheet_translation WHERE status = 'ok' AND sheet_id IN"
            f" ({','.join('?' * len(d['sheets']))}) ORDER BY sheet_id", d["sheets"]) if t)
    return sorted(docs.values(), key=lambda d: (d["rank"], d["year"] or 9999, d["title"]))


def knowledge_lines(names: list[str], limit: int = 12) -> list[str]:
    """Lines of the knowledge file that name the person (given AND surname).
    Crude stemming (the last letter of words longer than 4 dropped) lets
    inflected forms match."""
    p = cfg_path("knowledge")
    if not p.exists():
        return []
    stems = [n[:-1] if len(n) > 4 else n for n in names if n]
    if len(stems) < 2:
        return []
    return [ln.strip("-* ").strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if all(s in ln for s in stems[:2])][:limit]


def testimony(conn: sqlite3.Connection, p: dict) -> list[str]:
    """Family testimony about the person: the known-person note, reviewers' notes
    on the person's mentions, lines of the knowledge file."""
    pid = pid_of(p["id"])
    own: list[str] = []
    if pid >= KNOWN_BASE:
        if _has(conn, "known_person"):
            r = conn.execute("SELECT note FROM known_person WHERE id = ?",
                             (pid - KNOWN_BASE,)).fetchone()
            own += [r[0]] if r and r[0] else []
    elif _has(conn, "mention_fix"):
        own += [n for (n,) in conn.execute(
            "SELECT DISTINCT f.note FROM mention_fix f JOIN person_link l"
            " ON l.mention_id = f.mention_id"
            " WHERE l.person_id = ? AND f.note <> '' AND f.drop_it = 0", (pid,))][:10]
    own += knowledge_lines([p["given"], p["surname"]])
    return list(dict.fromkeys(o for o in own if o))


def dossier(conn: sqlite3.Connection, p: dict, by_id: dict,
            max_chars: int | None = None) -> tuple[str, list[dict]]:
    """The dossier for the model (always in English; the book's language is in
    the prompt) and the documents it uses (for the book's sources)."""
    max_chars = int(max_chars or cfg("books", "max_dossier_chars", MAX_CHARS))
    pid = pid_of(p["id"])
    # The short name, WITHOUT the namesake note of the tree (see the module docstring).
    L = [f"PERSON: {p['short']}", f"Life years: {p['life'] or 'unknown'}"]
    yrs = sorted(int(m) for e in p["events"] for m in re.findall(r"\d{4}", e["date"] or ""))
    if yrs:
        L.append(f"Years of the documents that name this person (NOT years of life): "
                 f"{yrs[0]}–{yrs[-1]}")
    if p["parents"]:
        L.append("Parents: " + "; ".join(p["parents"]))
    if p["spouses"]:
        L.append("Spouses: " + ", ".join(p["spouses"]))
    if p["kids"]:
        L.append("Children: " + "; ".join(p["kids"]))
    for sid in p["kid_ids"]:
        k = by_id.get(sid)
        if k and k["kids"]:
            L.append(f"Grandchildren (children of {k['short']}): " + "; ".join(k["kids"]))
    if p["resi"]:
        L.append("Residence: " + "; ".join(p["resi"]))
    if p["occu"]:
        L.append("Occupation (as in the documents): " + ", ".join(p["occu"]))
    if p["written"]:
        L.append("How the name is written in the documents: " + p["written"])
    if p["events"]:
        L.append("Events (year of the document — event — document):")
        L += [f"  {e['date'] or '?'} — {e.get('kind') or e['type']}"
              + (f" — {e['doc']}" if e["doc"] else "") for e in p["events"]]
    own = testimony(conn, p)
    if own:
        L.append("Family testimony:")
        L += [f"  {o}" for o in own]
    used: list[dict] = []
    if pid < KNOWN_BASE:
        docs = documents(conn, pid)
        tax = [d for d in docs if d["types"] <= TAX]
        if tax:
            ys = sorted({d["year"] for d in tax if d["year"]})
            L.append(f"Tax receipts and tax books: {len(tax)} documents"
                     + (f", years {ys[0]}–{ys[-1]}" if ys else "") + ".")
        L.append("\nDOCUMENTS (machine translation; the line that names the person):")
        size = sum(len(x) for x in L)
        for d in docs:
            if d["types"] <= TAX and len(used) > 3:
                continue
            block = (f"\n### {d['title']}" + (f", {d['year']}" if d["year"] else ", year unknown")
                     + f" — role: {', '.join(sorted(d['roles']))}\n"
                     + "Line: " + " / ".join(d["lines"][:3]) + "\n"
                     + (f"Translation: {d['tr'][:MAX_TRANSLATION]}" if d["tr"]
                        else "No translation."))
            if size + len(block) > max_chars:
                continue
            L.append(block)
            size += len(block)
            used.append(d)
    return "\n".join(L), used


def target_words(n_docs: int) -> int:
    """Little material -> a short text (a paragraph for one line in one document)."""
    return (120 if n_docs <= 1 else 250 if n_docs <= 2 else 400 if n_docs <= 3
            else 900 if n_docs <= 8 else 1600 if n_docs <= 20 else 2600)


def n_sections(words: int) -> int:
    return (1 if words <= 150 else 2 if words <= 250 else 3 if words <= 400 else 4 if words <= 900
            else 5 if words <= 1600 else 7)


def _hash(*parts: str) -> str:
    return hashlib.sha1("\x00".join(parts).encode()).hexdigest()


def sections_text(raw: str | None) -> str | None:
    """The model's JSON -> '## title' + paragraphs separated by blank lines."""
    try:
        secs = json.loads(raw)["sections"] if raw else None
    except (ValueError, KeyError, TypeError):
        return None
    if not secs:
        return None
    out = []
    for x in secs:
        paras = [" ".join(str(p).split()) for p in x.get("paragraphs") or [] if str(p).strip()]
        if paras:
            out.append(f"## {' '.join(str(x.get('title') or '').split())}\n\n" + "\n\n".join(paras))
    return "\n\n".join(out) or None


def parse_sections(text: str, default_title: str = "") -> list[dict]:
    """'## title' + paragraphs -> [{title, paras}] (what the templates read)."""
    secs, cur = [], None
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        block = block.strip()
        m = re.match(r"^#+\s*(.+?)\s*(?:\n|$)(.*)", block, re.DOTALL)
        if m:
            cur = {"title": m.group(1).strip(), "paras": []}
            secs.append(cur)
            block = m.group(2).strip()
            if not block:
                continue
        if cur is None:
            cur = {"title": default_title, "paras": []}
            secs.append(cur)
        if block:
            cur["paras"].append(" ".join(block.split()))
    return [s for s in secs if s["paras"]]


def write(conn: sqlite3.Connection, persons: list[dict], by_id: dict, progress=print,
          workers: int | None = None, client=None, lang: str | None = None,
          keep: bool | None = None) -> dict:
    """Life stories for ``persons`` (directory.load people), cached by dossier
    hash (or, with :func:`keep_texts`, by person). Returns {gid: (text, used
    documents)}. Stops sending new requests when the cloud budget is exhausted
    (what is done stays cached)."""
    keep = keep_texts(keep)
    stale = 0
    c = _client(client)
    ensure_schema(conn)
    model = model_name(c)
    lang = lang or labels.language()
    language = _language(lang)
    archive = str(cfg("archive", "name", "Archive"))
    setting, context = _setting(), _context()
    workers = int(workers or cfg("books", "workers", 4))
    jobs, out = [], {}
    for p in persons:
        d, used = dossier(conn, p, by_id)
        h = _hash(model, PROMPT, json.dumps(ANSWER_SCHEMA), lang, archive, setting, context, d)
        key = person_key(conn, p["id"])
        hit = _cached(conn, key, h, keep)
        if hit:
            out[p["id"]] = (hit[0], used)
            stale += hit[1]
            continue
        words = target_words(n_documents(conn, p["id"]))
        jobs.append((p, d, h, key, used, words))
    if stale:
        progress(f"  kept {stale} life stories written from an older dossier"
                 " ([books] keep_texts; --fresh writes them anew)")
    if not jobs:
        return out
    require_model(c)
    budget_exc = getattr(c, "BudgetExceeded", ())
    stop = {"budget": False}

    def one(job):
        p, d, _h, _key, _used, words = job
        if stop["budget"]:
            return job, None
        nsec = n_sections(words)
        prompt = PROMPT.format(archive=archive, setting=setting, language=language,
                               context=context, nsec=nsec, words=words, per=words // nsec,
                               dossier=d)
        try:
            raw = c.generate_structured(prompt, model_name=model, schema=ANSWER_SCHEMA,
                                        max_out=24000)
        except budget_exc:
            stop["budget"] = True
            return job, None
        except RuntimeError as exc:     # a provider error for this person: go on
            progress(f"  {p['short']}: {exc}")
            return job, None
        return job, sections_text(raw)

    with ThreadPoolExecutor(max(1, workers)) as ex:
        for i, ((p, d, h, key, used, words), text) in enumerate(ex.map(one, jobs), 1):
            if not text:
                if not stop["budget"]:
                    progress(f"  {p['short']}: no answer from the model")
                continue
            conn.execute("INSERT OR REPLACE INTO biography (key, name, dossier_hash, model, text)"
                         " VALUES (?,?,?,?,?)", (key, p["name"], h, model, text))
            conn.commit()
            out[p["id"]] = (text, used)
            progress(f"  {i}/{len(jobs)} {p['short']}: {len(text.split())} words")
    if stop["budget"]:
        progress("  the cloud budget is exhausted: the remaining life stories were not "
                 "requested (raise [cloud] budget_usd or [books] budget_tokens)")
    return out


def write_lineage(conn: sqlite3.Connection, surname: str, material: str, words: int = 1200,
                  client=None, lang: str | None = None, keep: bool | None = None) -> str | None:
    """Prologue of a lineage book; cached in ``biography`` under 'lineage:<surname>'."""
    c = _client(client)
    ensure_schema(conn)
    model = model_name(c)
    lang = lang or labels.language()
    archive = str(cfg("archive", "name", "Archive"))
    setting, context = _setting(), _context()
    key = f"lineage:{surname}"
    h = _hash(model, LINEAGE_PROMPT, lang, archive, setting, context, str(words), material)
    hit = _cached(conn, key, h, keep_texts(keep))
    if hit:
        return hit[0]
    require_model(c)
    prompt = LINEAGE_PROMPT.format(surname=surname, archive=archive, setting=setting,
                                   language=_language(lang), context=context, words=words,
                                   material=material[:MAX_CHARS])
    try:
        raw = c.generate_structured(prompt, model_name=model, schema=ANSWER_SCHEMA, max_out=16000)
    except getattr(c, "BudgetExceeded", ()):
        return None
    text = sections_text(raw)
    if text:
        conn.execute("INSERT OR REPLACE INTO biography (key, name, dossier_hash, model, text)"
                     " VALUES (?,?,?,?,?)", (key, surname, h, model, text))
        conn.commit()
    return text
