"""Chat with the archive: answers only from sources, always with citations.

A person's question ("who was Jan?", "what happened with the auction of 1909?")
is searched in three ways, because each one alone is blind:
- FTS over word skeletons (search.py) catches names in any script and
  grammatical case, but does not understand meaning;
- embeddings (of a sheet's translation or normalised text) catch meaning
  ("sale of land" ≈ "Kontrakt kupna"), but confuse names;
- the person graph: a name in the question pulls in the person from the tree,
  their family and the documents that mention them.
Sources are numbered [1], [2]…; the model may only say what is in them and
must mark every statement with a number. In the web UI the number links to the
sheet with the line highlighted and a crop of the scan.

Optionally the archive owner's notes (``config.path("knowledge")``, free-form
Markdown: what the family knows beyond the documents) are indexed too and cited
as "Owner's notes". A missing file is simply ignored.

Cost: sheet embeddings are computed once (cached by text hash); per question
there is one embedding and one chat request. The daily cap on questions is
``[rag] daily_questions``.

All model calls go through the provider-neutral ``cloud`` module.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading

import numpy as np

from . import cloud, search
from .config import cfg, env, path
from .facts import target_language

# Environment overrides: METRIKON_CLOUD_EMBED_MODEL (as in cloud.embed_model),
# METRIKON_RAG_MODEL, METRIKON_RAG_DAILY.
EMBED_MODEL = env("CLOUD_EMBED_MODEL") or cfg("cloud", "embed_model", "")
CHAT_MODEL = env("RAG_MODEL") or cfg("rag", "model", "")       # empty = [cloud] text_model
DAILY = int(env("RAG_DAILY") or cfg("rag", "daily_questions", 100))
CHUNK = 1200
KNOWLEDGE = path("knowledge")

# Question words that find nothing: without them FTS with OR does not drown in noise.
# Language data for English, Ukrainian, Polish and German questions.
STOP = set("""who what when where which whose whom why how was were is are has had have
did does the and for with from about tell me him her his hers them their they this that
these those there any some document documents archive family
хто що такий така таке такі коли де чи був була було були який яка яке які
про розкажи розкажіть скажи документи документах документі документ архів архіві
мені його її їх він вона вони цей ця це ці той та те ті з із зі на в у до від для
як чому скільки має мав мала мали є нього неї або також ще вже сім'я
родина родині родини рід роду
kto kim czym jest był była było byli jaki jaka jakie kiedy gdzie dlaczego jak oraz
dokument dokumenty archiwum rodzina rodziny
wer was wann warum wie welche welcher war waren ist sind der die das und mit von
über dokument dokumente archiv familie""".split())

SCHEMA = """CREATE TABLE IF NOT EXISTS rag_chunk (
    id INTEGER PRIMARY KEY, sheet_id TEXT, kind TEXT NOT NULL, text TEXT NOT NULL,
    line_ids TEXT, hash TEXT NOT NULL, vec BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS rag_log (
    id INTEGER PRIMARY KEY, asked_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    who TEXT, question TEXT NOT NULL, answer TEXT, sources TEXT, tokens INTEGER)"""


def ensure(conn: sqlite3.Connection) -> None:
    from .docyear import _ensure as ensure_document_year
    conn.executescript(SCHEMA)
    ensure_document_year(conn)        # _year() joins it even before the doc-year stage ran


def _require_cloud() -> None:
    if not cloud.enabled():
        raise cloud.CloudDisabled("the archive chat needs the cloud endpoint: set [cloud]"
                                  " base_url, embed_model and text_model")


def _year(conn: sqlite3.Connection, sheet_id: str):
    r = conn.execute(
        "SELECT COALESCE(y.year, d.year_hint), d.filename, d.folder FROM sheet s"
        " JOIN document d ON d.id = s.document_id"
        " LEFT JOIN document_year y ON y.document_id = d.id WHERE s.id = ?", (sheet_id,)).fetchone()
    return r if r else (None, sheet_id, "")


# ---- Embeddings ----

def embed(texts: list[str], task: str | None = None) -> np.ndarray:
    """Unit-length embeddings, one row per text.

    ``task`` ("RETRIEVAL_DOCUMENT" / "RETRIEVAL_QUERY") is kept for callers;
    OpenAI-compatible endpoints have no task types, so it is not sent.
    """
    _require_cloud()
    out: list[list[float]] = []
    for i in range(0, len(texts), 100):
        out += cloud.embed(texts[i:i + 100])
    if not out:
        return np.zeros((0, 0), np.float32)
    v = np.array(out, dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def _pack(pieces: list[tuple[str, str | None]]) -> list[tuple[str, list[str]]]:
    """Joins (text, line_id) into chunks of up to CHUNK characters."""
    out, buf, ids = [], [], []
    for text, lid in pieces:
        if buf and sum(len(b) for b in buf) + len(text) > CHUNK:
            out.append(("\n".join(buf), ids))
            buf, ids = [], []
        buf.append(text)
        if lid:
            ids.append(lid)
    if buf:
        out.append(("\n".join(buf), ids))
    return out


def chunks(conn: sqlite3.Connection) -> list[dict]:
    """A sheet's translation, or where there is none its normalised (or
    diplomatic) lines; plus the sections of the owner's notes, if any."""
    tr = dict(conn.execute("SELECT sheet_id, text FROM sheet_translation WHERE status = 'ok'"))
    lines: dict[str, list] = {}
    for sid, lid, text, norm in conn.execute(
            "SELECT l.sheet_id, l.id, t.text, n.norm FROM seg_line l"
            " LEFT JOIN line_text t ON t.line_id = l.id"
            " LEFT JOIN line_norm n ON n.line_id = l.id AND n.status = 'ok'"
            " ORDER BY l.sheet_id, l.ordinal"):
        s = (norm or text or "").strip()
        if len(s) >= 3:
            lines.setdefault(sid, []).append((s, lid))
    out = []
    for sid in sorted(set(tr) | set(lines)):
        year, fn, folder = _year(conn, sid)
        head = f"{year or '?'} · {folder} · {fn}\n"
        if sid in tr:
            paras = [(p.strip(), None) for p in tr[sid].split("\n") if p.strip() and p.strip() != "[…]"]
            for text, _ in _pack(paras):
                out.append({"sheet_id": sid, "kind": "tr", "text": head + text, "line_ids": []})
        else:
            for text, ids in _pack(lines[sid]):
                out.append({"sheet_id": sid, "kind": "lines", "text": head + text, "line_ids": ids})
    if KNOWLEDGE.is_file():
        for sec in re.split(r"\n(?=## )", KNOWLEDGE.read_text(encoding="utf-8")):
            for text, _ in _pack([(p, None) for p in sec.strip().split("\n\n") if p.strip()]):
                out.append({"sheet_id": None, "kind": "owner", "text": text, "line_ids": []})
    return out


def build(conn: sqlite3.Connection, progress=print) -> dict:
    """Rebuild the chunks; embeddings are computed only for new or changed ones."""
    ensure(conn)
    old = {h: v for h, v in conn.execute("SELECT hash, vec FROM rag_chunk")}
    cs = chunks(conn)
    for c in cs:
        c["hash"] = hashlib.sha1((EMBED_MODEL + c["text"]).encode()).hexdigest()
    todo = [c for c in cs if c["hash"] not in old]
    if todo:
        progress(f"embeddings: {len(todo)} new chunks of {len(cs)}")
        vecs = embed([c["text"] for c in todo], "RETRIEVAL_DOCUMENT")
        for c, v in zip(todo, vecs):
            old[c["hash"]] = v.astype(np.float32).tobytes()
    conn.execute("DELETE FROM rag_chunk")
    conn.executemany(
        "INSERT INTO rag_chunk (sheet_id, kind, text, line_ids, hash, vec) VALUES (?,?,?,?,?,?)",
        [(c["sheet_id"], c["kind"], c["text"], json.dumps(c["line_ids"]), c["hash"], old[c["hash"]])
         for c in cs])
    conn.commit()
    _index.clear()
    return {"chunks": len(cs), "embedded": len(todo)}


_index: dict = {}
_ilock = threading.Lock()


def index(conn: sqlite3.Connection) -> dict:
    """The embedding matrix in process memory; re-read when build has changed it.

    The dimension is whatever the embedding model returns; build re-embeds
    everything when the model changes (the model name is part of the hash).
    """
    n = conn.execute("SELECT count(*), max(id) FROM rag_chunk").fetchone()
    with _ilock:
        if _index.get("key") != tuple(n):
            rows = conn.execute("SELECT id, sheet_id, kind, text, line_ids, vec FROM rag_chunk"
                                " ORDER BY id").fetchall()
            dim = len(rows[0][5]) // 4 if rows else 0
            same = [r for r in rows if len(r[5]) == dim * 4]
            _index.update(key=tuple(n), rows=[r[:5] for r in same],
                          mat=np.frombuffer(b"".join(r[5] for r in same), dtype=np.float32)
                          .reshape(-1, dim) if same else np.zeros((0, 0), np.float32))
        return _index


# ---- Retrieval ----

def _words(q: str) -> list[str]:
    return [w for w in re.findall(r"\w+", q.lower()) if w not in STOP and len(w) >= 3]


def fts_sheets(conn: sqlite3.Connection, q: str, limit: int = 10) -> dict[str, dict]:
    """OR over the meaningful words: a natural question need not have all its words in a line."""
    parts = []
    for w in _words(q):
        k = search.skel(w)
        alt = [f'text:"{w}"*'] + ([f'skel:"{k}"*'] if len(k) >= 3 else [])
        parts.append("(" + " OR ".join(alt) + ")")
    if not parts:
        return {}
    out: dict[str, dict] = {}
    for sid, lid, text, score in conn.execute(
            "SELECT sheet_id, line_id, text, bm25(archive_fts) FROM archive_fts"
            " WHERE archive_fts MATCH ? ORDER BY rank LIMIT 400", (" OR ".join(parts),)):
        d = out.setdefault(sid, {"score": 0.0, "lines": []})
        d["score"] += -score
        if lid and len(d["lines"]) < 6 and lid not in [x[0] for x in d["lines"]]:
            d["lines"].append((lid, text))
    return dict(sorted(out.items(), key=lambda x: -x[1]["score"])[:limit])


def match_persons(conn: sqlite3.Connection, q: str, limit: int = 3) -> list[int]:
    """Persons whose given name (and surname, if named) is in the question — in any grammatical case."""
    ks = [search.skel(w) for w in _words(q)]
    ks = [k for k in ks if len(k) >= 3]
    if not ks:
        return []

    def hit(name: str | None) -> bool:
        s = search.skel(name or "")
        return len(s) >= 3 and any(k.startswith(s) or s.startswith(k) for k in ks)

    full, given_only = [], []
    for pid, given, surname, father in conn.execute(
            "SELECT id, given, surname, father_given FROM person WHERE given IS NOT NULL"
            " ORDER BY n_mentions DESC"):
        if not hit(given):
            continue
        if hit(surname):
            # "Jan son of Piotr": a father named in the question is the most precise sign.
            full.append((0 if hit(father) else 1, pid))
        else:
            given_only.append(pid)
    full.sort(key=lambda x: x[0])
    return ([p for _, p in full] or given_only)[:limit]


def person_block(conn: sqlite3.Connection, pid: int) -> tuple[str, dict]:
    d = search.person(conn, pid)
    p = d["person"]
    name = f"{(p['given'] or '').capitalize()} {p['surname'] or ''}".strip()
    bits = [name]
    if p["father_given"]:
        bits.append(f"father {p['father_given'].capitalize()}")
    if p["birth_year"]:
        bits.append(f"born c. {p['birth_year']}")
    bits.append(f"in documents {p['first_year'] or '?'}–{p['last_year'] or '?'},"
                f" {p['n_mentions']} mentions")
    rel = "; ".join(f"{r['how']}: {r['name'].title()}" for r in d["relatives"][:10])
    roles: dict[str, int] = {}
    for m in d["mentions"]:
        roles[m["role"]] = roles.get(m["role"], 0) + 1
    text = (", ".join(bits) + (f".\nFamily according to the documents: {rel}." if rel else "")
            + "\nRoles in documents: " + ", ".join(f"{k} ×{v}" for k, v in
                                                  sorted(roles.items(), key=lambda x: -x[1])))
    return text, d


def retrieve(conn: sqlite3.Connection, q: str, k_sheets: int = 8) -> dict:
    ix = index(conn)
    sims = np.zeros(0)
    if len(ix["rows"]):
        qm = embed([q], "RETRIEVAL_QUERY")
        # A matrix from another embedding model (build not re-run yet) is skipped.
        if len(qm) and ix["mat"].shape[1] == qm.shape[1]:
            sims = ix["mat"] @ qm[0]
    order = np.argsort(-sims)[:40]
    emb_sheets: list[str] = []
    best_chunk: dict[str, tuple] = {}
    owner = []
    for i in order:
        cid, sid, kind, text, lids = ix["rows"][i]
        if kind == "owner":
            if sims[i] > 0.62 and len(owner) < 2:
                owner.append(text)
            continue
        if sid not in best_chunk:
            best_chunk[sid] = (text, json.loads(lids or "[]"), float(sims[i]))
            emb_sheets.append(sid)
    fts = fts_sheets(conn, q)
    pids = match_persons(conn, q)
    persons = [(pid, *person_block(conn, pid)) for pid in pids]
    # Rank fusion (RRF): a sheet ranked high both in FTS and in embeddings goes to the top.
    score: dict[str, float] = {}
    for r, sid in enumerate(emb_sheets[:20]):
        score[sid] = score.get(sid, 0) + 1 / (10 + r)
    for r, sid in enumerate(fts):
        score[sid] = score.get(sid, 0) + 1 / (10 + r)
    # Documents of the named persons that were already found get a boost.
    for pid, _, d in persons:
        mine = {m["sheet_id"] for m in d["mentions"]}
        for sid in list(score):
            if sid in mine:
                score[sid] += 0.03
    sheets = sorted(score, key=lambda s: -score[s])[:k_sheets]
    return {"sheets": sheets, "best": best_chunk, "fts": fts, "persons": persons, "owner": owner}


def _sheet_source(conn: sqlite3.Connection, sid: str, best: dict, fts: dict) -> dict:
    year, fn, folder = _year(conn, sid)
    tr = conn.execute("SELECT text FROM sheet_translation WHERE sheet_id = ? AND status = 'ok'",
                      (sid,)).fetchone()
    body = []
    if tr:
        t = tr[0]
        if sid in best and len(t) > 2500:
            t = best[sid][0].split("\n", 1)[-1]
        body.append("Translation: " + t[:2500])
    elif sid in best:
        body.append("Text (machine reading): " + best[sid][0].split("\n", 1)[-1])
    hits = fts.get(sid, {}).get("lines", [])
    if hits:
        body.append("Original lines containing words of the question:\n"
                    + "\n".join(f"– {t}" for _, t in hits))
    line = hits[0][0] if hits else ((best.get(sid) or (None, []))[1] or [None])[0]
    return {"type": "doc", "sheet_id": sid, "line_id": line, "year": year, "filename": fn,
            "folder": folder, "text": "\n".join(body)}


PROMPT = """You are the assistant of the family archive "{archive}" (documents of
{year_min}-{year_max}). Answer the family member's question in {language}, using
ONLY the sources below.

Rules:
- Mark every statement with the number of its source in square brackets: [1], [2][4].
  Without a number — only well-known historical context, briefly.
- If the sources do not answer the question, say so; do not invent people,
  dates, family relations or surnames.
- The texts are machine readings of old manuscripts and translations: names and
  numbers may be misread, and the year of a document is sometimes approximate.
  Where something is doubtful or the sources contradict each other, say so.
- "Owner's notes" is what the archive owner knows beyond the documents; you may
  rely on it, saying that it comes from the owner's notes.
- Keep the answer short and to the point: 1-3 paragraphs, no preamble; write
  names the way they appear in the family tree.

Question: {q}

Sources:
{sources}"""

ANSWER_SCHEMA = {"type": "object", "properties": {
    "answer": {"type": "string"},
    "used": {"type": "array", "items": {"type": "integer"}}},
    "required": ["answer", "used"]}

TITLES = {"person": "Person from the family tree", "owner": "Owner's notes"}


def asked_today(conn: sqlite3.Connection) -> int:
    ensure(conn)
    return conn.execute("SELECT count(*) FROM rag_log WHERE date(asked_at) = date('now','localtime')"
                        ).fetchone()[0]


def _tokens() -> int:
    u = getattr(cloud, "usage", None) or {}
    return int(u.get("in_tokens", 0) or 0) + int(u.get("out_tokens", 0) or 0)


def _generate_answer(prompt: str) -> str | None:
    # budget=False: the chat lives in the long-running web process and has its
    # own daily cap, so it stays outside the per-run cloud budget.
    return cloud.transcribe(None, prompt=prompt, json_mode=True, max_out=4096,
                            model_name=CHAT_MODEL or cloud.text_model(),
                            schema=ANSWER_SCHEMA, budget=False)


def ask(conn: sqlite3.Connection, q: str, who: str | None = None) -> dict:
    q = q.strip()[:500]
    if not q:
        return {"answer": "", "sources": []}
    _require_cloud()
    if asked_today(conn) >= DAILY:
        raise RuntimeError(f"the daily limit of {DAILY} questions is used up — try again tomorrow")
    r = retrieve(conn, q)
    sources: list[dict] = []
    for pid, text, _ in r["persons"]:
        sources.append({"type": "person", "person_id": pid, "text": text,
                        "title": text.split(",")[0]})
    for t in r["owner"]:
        sources.append({"type": "owner", "text": t, "title": TITLES["owner"]})
    for sid in r["sheets"]:
        sources.append(_sheet_source(conn, sid, r["best"], r["fts"]))
    blocks = []
    for n, s in enumerate(sources, 1):
        head = TITLES.get(s["type"]) or f"Document {s['year'] or '?'} · {s['folder']} · {s['filename']}"
        blocks.append(f"[{n}] {head}\n{s['text']}")
    before = _tokens()
    raw = _generate_answer(PROMPT.format(
        archive=cfg("archive", "name"), year_min=cfg("archive", "year_min"),
        year_max=cfg("archive", "year_max"), language=target_language(),
        q=q, sources="\n\n".join(blocks)))
    tokens = _tokens() - before
    try:
        a = json.loads(raw or "")
    except json.JSONDecodeError:
        a = {"answer": (raw or "").strip(), "used": []}
    if not isinstance(a, dict):
        a = {"answer": str(a), "used": []}
    answer = a.get("answer") or "The model did not answer — please try again."
    cited = {int(x) for x in re.findall(r"\[(\d+)\]", answer)}
    cited |= {int(x) for x in a.get("used") or [] if isinstance(x, int) or str(x).isdigit()}
    for n, s in enumerate(sources, 1):
        s["n"] = n
        s["cited"] = n in cited
        if s["type"] == "doc":
            s["crop"] = f"lines/{s['line_id'].replace('/', '__')}.png" if s.get("line_id") else None
    conn.execute("INSERT INTO rag_log (who, question, answer, sources, tokens) VALUES (?,?,?,?,?)",
                 (who, q, answer, json.dumps([{k: s.get(k) for k in ("n", "type", "sheet_id",
                  "line_id", "person_id")} for s in sources]), tokens))
    conn.commit()
    return {"answer": answer, "sources": sources, "tokens": tokens}
