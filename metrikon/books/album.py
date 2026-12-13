"""The full book of the archive (A4, Typst): every sheet on a double page.

On the left the scan, on the right the transcription (as written), the
translation and a note: who from the genealogy is named on the sheet and in
which role, which places, where the year comes from. Documents are grouped by
periods (``[books] periods``: the language of the papers often changes with the
government, so periods of rule make natural chapters; without the setting, by
decade). The genealogy (families from the same GEDCOM as the tree) opens the
book; indexes of persons and places with page numbers close it.

    metrikon album [--only N]

No language model is involved: the book only typesets what the archive holds.

PRIVACY: the book reproduces private family documents about real, possibly
living people. It is written under ``data/export/books/`` (git-ignored); keep
it private and do not publish it without the consent of the family.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from ..config import cfg
from ..family_known import KNOWN_BASE
from . import directory, labels, render

OUT = directory.OUT
TEMPLATE = "album.typ"
# Engines whose lines a person checked (marked ✓ in the book).
HUMAN_ENGINES = ("human",)
HUMAN_PREFIXES = ("curated:",)


def periods() -> list[dict]:
    """[books] periods: [{name, from, to}], open ends allowed; [] = by decade."""
    out = []
    for p in cfg("books", "periods", []) or []:
        lo, hi = p.get("from"), p.get("to")
        years = (f"{lo}–{hi}" if lo and hi else f"≤ {hi}" if hi else f"≥ {lo}" if lo else "")
        out.append({"name": str(p.get("name") or years), "from": lo, "to": hi,
                    "years": str(p.get("years") or years)})
    return out


def period_of(y: int | None, pers: list[dict], t: dict) -> tuple[str, str, int]:
    """(chapter name, years label, sort key) of a document year."""
    if y is None:
        return t["undated"], "", 10**6
    for i, p in enumerate(pers):
        if (p["from"] is None or y >= p["from"]) and (p["to"] is None or y <= p["to"]):
            return p["name"], p["years"], i
    if pers:
        return t["undated"], "", 10**6 - 1      # outside every configured period
    d = y // 10 * 10
    return t["decade"].format(y=d), f"{d}–{d + 9}", d


def _families(mini: dict) -> list[dict]:
    return [{"husband": f["husband"], "wife": f["wife"], "kids": f["kids"]}
            for f in mini["families"]]


def build(conn: sqlite3.Connection, only: int | None = None, progress=print,
          ged: Path | None = None, out: Path | None = None, lang: str | None = None,
          data_root: Path | None = None) -> Path:
    """Prepare album.json and the images; returns the template path in ``out``."""
    from .. import places as _places
    from ..docyear import _ensure as ensure_document_year
    out = Path(out) if out else OUT
    out.mkdir(parents=True, exist_ok=True)
    lang = lang or labels.language()
    t = labels.table(lang)
    ensure_document_year(conn)
    pers = periods()
    years = dict(conn.execute("SELECT document_id, year FROM document_year"))
    ynote = dict(conn.execute("SELECT document_id, COALESCE(note, source) FROM document_year"))
    docs = [dict(r) for r in conn.execute(
        "SELECT id, folder, filename, year_hint FROM document ORDER BY id")]
    for d in docs:
        d["year"] = d["year_hint"] or years.get(d["id"])
        d["year_note"] = (None if d["year_hint"] else
                          t["year_note"].format(how=ynote[d["id"]]) if d["id"] in years else None)
    docs.sort(key=lambda d: (d["year"] is None, d["year"] or 0, d["filename"]))
    if only:
        docs = docs[:only]
    tr = dict(conn.execute("SELECT sheet_id, text FROM sheet_translation WHERE status = 'ok'"))
    lines = defaultdict(list)
    for sid, text, eng in conn.execute(
            "SELECT l.sheet_id, t.text, t.engine FROM seg_line l JOIN line_text t"
            " ON t.line_id = l.id WHERE TRIM(t.text) <> '' ORDER BY l.sheet_id, l.ordinal"):
        lines[sid].append({"t": text, "h": eng in HUMAN_ENGINES or eng.startswith(HUMAN_PREFIXES)})
    sheets = defaultdict(list)
    for sid, doc in conn.execute("SELECT id, document_id FROM sheet ORDER BY ordinal"):
        sheets[doc].append(sid)
    # Persons in the tree (those in the GEDCOM): for the notes and the index.
    try:
        mini = directory.load(ged, out, lang)
    except directory.BooksError:
        mini = {"persons": [], "families": []}
    in_tree = {int(p["id"].lstrip("I")) for p in mini["persons"]
               if int(p["id"].lstrip("I")) < KNOWN_BASE}
    persons = {r[0]: r for r in conn.execute(
        "SELECT id, given, surname, father_given, birth_year FROM person")}
    doc_persons: dict[str, dict] = defaultdict(dict)
    for pid, role, doc in conn.execute(
            "SELECT l.person_id, pm.role, s.document_id FROM person_link l"
            " JOIN person_mention pm ON pm.id = l.mention_id JOIN sheet s ON s.id = pm.sheet_id"):
        if pid in in_tree:
            doc_persons[doc].setdefault(pid, role)
    doc_places: dict[str, Counter] = defaultdict(Counter)
    for value, doc in conn.execute(
            "SELECT a.value, s.document_id FROM mention_attr a JOIN person_mention pm"
            " ON pm.id = a.mention_id JOIN sheet s ON s.id = pm.sheet_id WHERE a.kind = 'place'"):
        p = _places.canonical(value)
        if p:
            doc_places[doc][p] += 1

    def pname(pid):
        g, s = persons[pid][1], persons[pid][2]
        return f"{(g or '').capitalize()} {s or ''}".strip()

    chapters: dict[str, dict] = {}
    person_docs, place_docs = defaultdict(list), defaultdict(list)
    n_img = 0
    for i, d in enumerate(docs, 1):
        label = f"doc-{i}"
        sh = []
        for sid in sheets.get(d["id"], []):
            rel = render.sheet_image(conn, sid, out, data_root)
            n_img += bool(rel)
            if rel or lines.get(sid) or tr.get(sid):
                sh.append({"img": rel, "lines": lines.get(sid, []),
                           "tr": (tr.get(sid) or "").replace("[…]", "").strip() or None})
        if not sh:
            continue
        ps = [{"name": pname(p), "role": labels.role(t, r)}
              for p, r in doc_persons[d["id"]].items()]
        for p in doc_persons[d["id"]]:
            person_docs[p].append(label)
        for pl in doc_places[d["id"]]:
            place_docs[pl].append(label)
        name, yrs, key = period_of(d["year"], pers, t)
        chapter = chapters.setdefault(name, {"name": name, "years": yrs, "key": key, "docs": []})
        chapter["docs"].append({
            "label": label, "year": d["year"], "year_note": d["year_note"],
            "title": re.sub(r"\.pdf$", "", d["filename"], flags=re.IGNORECASE),
            "folder": d["folder"],
            "sheets": sh, "persons": ps, "places": sorted(doc_places[d["id"]])})
        if progress and i % 50 == 0:
            progress(f"documents {i}/{len(docs)}")
    dyears = sorted(d["year"] for d in docs if d["year"])
    data = {
        "lang": lang, "t": t, "archive": str(cfg("archive", "name", "Archive")),
        "place": str(cfg("gedcom", "home_place", "") or ""),
        "years": f"{dyears[0]}–{dyears[-1]}" if dyears else "",
        "periods": sorted(chapters.values(), key=lambda c: c["key"]),
        "families": _families(mini),
        "persons": sorted(
            [{"name": pname(p), "surname": persons[p][2] or "",
              "detail": ", ".join(x for x in [
                  t["father"].format(x=persons[p][3].capitalize()) if persons[p][3] else "",
                  t["born"].format(d=persons[p][4]) if persons[p][4] else ""] if x),
              "docs": ls} for p, ls in person_docs.items() if persons[p][1]],
            key=lambda x: (x["surname"], x["name"], x["detail"])),
        "places": [{"name": k, "docs": v} for k, v in sorted(place_docs.items())],
        "stats": {"docs": sum(len(c["docs"]) for c in chapters.values()),
                  "sheets": sum(len(d["sheets"]) for c in chapters.values() for d in c["docs"]),
                  "persons": len(in_tree)},
    }
    (out / "album.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    progress(f"images {n_img}; documents {data['stats']['docs']}, sheets {data['stats']['sheets']}")
    return render.install_template(TEMPLATE, out)


def add_arguments(p) -> None:
    """`metrikon album`: the full book of the archive (scan | transcription | translation)."""
    p.add_argument("--only", type=int, help="only the first N documents (a trial build)")
    p.add_argument("--ged", help="GEDCOM file; default: the output of `metrikon gedcom`")
    p.add_argument("--out", help="output folder; default data/export/books")


def cmd_album(args) -> int:
    from .. import db
    try:
        render.require_typst()
        out = Path(args.out) if args.out else OUT
        typ = build(db.init(), only=args.only, progress=lambda m: print(m, flush=True),
                    ged=Path(args.ged) if args.ged else None, out=out)
        pdf = render.compile_pdf(typ, out / "album.pdf", {"data": "album.json"}, root=out)
    except render.RenderError as exc:
        print(exc, file=sys.stderr)
        return 2
    print("PDF:", pdf)
    print("This book reproduces private documents: keep it private.")
    return 0
