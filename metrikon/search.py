"""Search and browsing of the archive (the "Archive" tab of the web UI).

Search is FTS5 over three text layers: diplomatic (line_text), normalised
(line_norm), translation (sheet_translation). The main difficulty is the
script: "Новак" must find "Nowak", "Nowaka", "Nowakowi". So next to the text we
index the "skeleton" of every word, shared by Cyrillic and Latin spellings
(Новак → novak, Nowak → novak; Іван/Iwan → ivan; Юрій/Jurij → uri), and a
query searches both the text and the skeleton with a prefix: novak* catches
the grammatical cases.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .translit import translit

# j → i before iu → u: otherwise "Jurij" (iuri) and "Юрій" (uri) would diverge.
_DIGRAPHS = [("shch", "sc"), ("szcz", "sc"), ("sch", "s"), ("sz", "s"), ("sh", "s"),
             ("cz", "c"), ("ch", "c"), ("ts", "c"), ("kh", "h"), ("zh", "z"), ("rz", "z"),
             ("j", "i"), ("y", "i"), ("iu", "u"), ("ia", "a"), ("ie", "e"), ("w", "v"),
             ("x", "ks"), ("q", "k")]


def skel(word: str) -> str:
    """Skeleton of a word: the same for "Новак" and "Nowak" (novak)."""
    s = translit(word)
    s = re.sub(r"[^a-z]", "", s)
    for a, b in _DIGRAPHS:
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s)


def _skel_text(text: str) -> str:
    return " ".join(k for k in (skel(w) for w in re.findall(r"\w+", text or "")) if len(k) >= 2)


def build(conn: sqlite3.Connection) -> int:
    conn.execute("DROP TABLE IF EXISTS archive_fts")
    conn.execute("CREATE VIRTUAL TABLE archive_fts USING fts5("
                 " text, skel, line_id UNINDEXED, sheet_id UNINDEXED, layer UNINDEXED,"
                 " tokenize = 'unicode61 remove_diacritics 2')")
    rows = []
    for lid, sid, text in conn.execute(
            "SELECT t.line_id, l.sheet_id, t.text FROM line_text t JOIN seg_line l"
            " ON l.id = t.line_id WHERE TRIM(t.text) <> ''"):
        rows.append((text, _skel_text(text), lid, sid, "dipl"))
    for lid, sid, norm in conn.execute(
            "SELECT n.line_id, l.sheet_id, n.norm FROM line_norm n JOIN seg_line l"
            " ON l.id = n.line_id WHERE n.status = 'ok' AND n.norm IS NOT NULL"):
        rows.append((norm, _skel_text(norm), lid, sid, "norm"))
    for sid, text in conn.execute(
            "SELECT sheet_id, text FROM sheet_translation WHERE status = 'ok'"):
        for para in (text or "").split("\n"):
            if para.strip():
                rows.append((para, _skel_text(para), None, sid, "tr"))
    conn.executemany("INSERT INTO archive_fts (text, skel, line_id, sheet_id, layer)"
                     " VALUES (?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def _fts_query(q: str) -> str | None:
    parts = []
    for w in re.findall(r"\w+", q):
        k = skel(w)
        alt = [f'text:"{w}"*']
        if len(k) >= 2:
            alt.append(f'skel:"{k}"*')
        parts.append("(" + " OR ".join(alt) + ")")
    return " AND ".join(parts) or None


def search(conn: sqlite3.Connection, q: str, limit: int = 60) -> dict:
    fq = _fts_query(q)
    if not fq:
        return {"docs": [], "persons": []}
    hits = conn.execute(
        "SELECT sheet_id, line_id, layer,"
        "       snippet(archive_fts, 0, '[[', ']]', '…', 14) AS snip"
        " FROM archive_fts WHERE archive_fts MATCH ? ORDER BY rank LIMIT 600", (fq,)).fetchall()
    by_sheet: dict[str, dict] = {}
    for sid, lid, layer, snip in hits:
        d = by_sheet.setdefault(sid, {"sheet_id": sid, "hits": 0, "snips": [], "line_id": lid})
        d["hits"] += 1
        if len(d["snips"]) < 3:
            d["snips"].append({"layer": layer, "text": snip, "line_id": lid})
    docs = list(by_sheet.values())[:limit]
    for d in docs:
        r = conn.execute(
            "SELECT doc.filename, doc.folder, doc.year_hint FROM sheet s JOIN document doc"
            " ON doc.id = s.document_id WHERE s.id = ?", (d["sheet_id"],)).fetchone()
        d.update({"filename": r[0], "folder": r[1], "year": r[2]} if r else {})
    # Persons: by the skeleton of the given name and surname.
    words = [skel(w) for w in re.findall(r"\w+", q) if len(skel(w)) >= 2]
    persons = []
    if words:
        for p in conn.execute(
                "SELECT id, given, surname, father_given, birth_year, first_year, last_year,"
                " n_mentions FROM person WHERE given IS NOT NULL ORDER BY n_mentions DESC"):
            ks = {skel(p["given"] or ""), skel(p["surname"] or "")}
            if all(any(k.startswith(w) for k in ks if k) for w in words):
                persons.append(dict(p))
                if len(persons) >= 20:
                    break
    return {"docs": docs, "persons": persons, "total_hits": len(hits)}


def document(conn: sqlite3.Connection, sheet_id: str) -> dict:
    """A sheet: image, lines with boxes and three layers, translation, mentioned persons."""
    s = conn.execute(
        "SELECT s.id, s.document_id, o.image_path, doc.filename, doc.folder, doc.year_hint"
        " FROM sheet s JOIN document doc ON doc.id = s.document_id"
        " LEFT JOIN sheet_orientation o ON o.sheet_id = s.id WHERE s.id = ?", (sheet_id,)).fetchone()
    if s is None:
        return {}
    lines = []
    for r in conn.execute(
            "SELECT l.id, l.ordinal, l.boundary, t.text, t.engine, n.norm, n.status"
            " FROM seg_line l LEFT JOIN line_text t ON t.line_id = l.id"
            " LEFT JOIN line_norm n ON n.line_id = l.id WHERE l.sheet_id = ? ORDER BY l.ordinal",
            (sheet_id,)):
        pts = json.loads(r["boundary"])
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        lines.append({"id": r["id"], "n": r["ordinal"], "text": r["text"] or "",
                      "human": r["engine"] == "human",
                      "norm": r["norm"] if r["status"] in ("ok",) else None,
                      "box": [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]})
    tr = conn.execute("SELECT text FROM sheet_translation WHERE sheet_id = ? AND status = 'ok'",
                      (sheet_id,)).fetchone()
    persons = [dict(r) for r in conn.execute(
        "SELECT DISTINCT p.id, p.given, p.surname, pm.role, pm.line_id FROM person_mention pm"
        " JOIN person_link l ON l.mention_id = pm.id JOIN person p ON p.id = l.person_id"
        " WHERE pm.sheet_id = ? ORDER BY pm.id", (sheet_id,))]
    siblings = [r[0] for r in conn.execute(
        "SELECT id FROM sheet WHERE document_id = ? ORDER BY ordinal", (s["document_id"],))]
    size = None
    if s["image_path"]:
        import cv2
        from .db import DATA
        im = cv2.imread(str(DATA / s["image_path"]))
        size = [im.shape[1], im.shape[0]] if im is not None else None
    return {"sheet_id": sheet_id, "filename": s["filename"], "folder": s["folder"],
            "year": s["year_hint"], "image": s["image_path"], "size": size, "lines": lines,
            "translation": tr[0] if tr else None, "persons": persons, "sheets": siblings}


# How the other person is related, seen from the person being shown.
# The relation is stored as "A IS <rel> OF B".
_INVERSE = {"son": "parent", "daughter": "parent", "child": "parent", "father": "child",
            "mother": "child", "wife": "husband", "husband": "wife"}
_DIRECT = {"son": "son", "daughter": "daughter", "child": "child", "father": "father",
           "mother": "mother", "wife": "wife", "husband": "husband"}
# "parent" / "child" — made precise by the relative's sex.
_BY_SEX = {"parent": ("father", "mother"), "child": ("son", "daughter"),
           "mother": ("father", "mother"), "father": ("father", "mother")}


def person(conn: sqlite3.Connection, person_id: int) -> dict:
    p = conn.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if p is None:
        return {}
    mentions = [dict(r) for r in conn.execute(
        "SELECT pm.id, pm.name, pm.role, pm.sheet_id, pm.line_id, doc.filename, doc.year_hint,"
        "       t.text FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
        " JOIN sheet s ON s.id = pm.sheet_id JOIN document doc ON doc.id = s.document_id"
        " LEFT JOIN line_text t ON t.line_id = pm.line_id WHERE l.person_id = ?"
        " ORDER BY doc.year_hint, pm.sheet_id", (person_id,))]
    attrs = [dict(r) for r in conn.execute(
        "SELECT DISTINCT a.kind, a.value FROM mention_attr a JOIN person_link l"
        " ON l.mention_id = a.mention_id WHERE l.person_id = ?", (person_id,))]
    rel = {}
    for a, kind, b in conn.execute(
            "SELECT la.person_id, r.rel, lb.person_id FROM mention_rel r"
            " JOIN person_link la ON la.mention_id = r.mention_id"
            " JOIN person_link lb ON lb.mention_id = r.target_id"
            " WHERE la.person_id = ? OR lb.person_id = ?", (person_id, person_id)):
        if a == b:
            continue
        if a == person_id:
            other, how = b, _INVERSE.get(kind, kind)
        else:
            other, how = a, _DIRECT.get(kind, kind)
        rel.setdefault((other, how), 0)
        rel[(other, how)] += 1
    names = dict(conn.execute("SELECT id, COALESCE(given,'') || ' ' || COALESCE(surname,'') FROM person"))
    sexes = dict(conn.execute("SELECT id, sex FROM person"))
    # Refine by the relative's sex, then merge duplicates.
    merged: dict[tuple, int] = {}
    for (o, h), n in rel.items():
        if h in _BY_SEX and sexes.get(o) in ("m", "f"):
            h = _BY_SEX[h][0 if sexes[o] == "m" else 1]
        merged[(o, h)] = merged.get((o, h), 0) + n
    relatives = [{"id": o, "name": names.get(o, "").strip(), "how": h, "n": n}
                 for (o, h), n in sorted(merged.items(), key=lambda x: -x[1])]
    return {"person": dict(p), "mentions": mentions, "attrs": attrs, "relatives": relatives}
