"""Documentary books of lineages: "The X lineage: a documentary history".

A prologue about the lineage (biography.write_lineage) -> generations along the
tree (the founder, spouses, children, ...), every person with their
documentary life story (biography.write; the same texts as in the person
books) -> family charts. Members are as in the directory: bearers of the
surname, their spouses and everyone in the lineage's charts.

Which lineages (``[books] lineages``): ``"focus"`` (default) -- the surnames
of ``[archive] focus_surnames`` when set, otherwise every surname with at
least ``[books] min_persons`` persons (default 10); ``"all"`` -- every surname
with that many persons, the focus surnames first; or a list of surnames.
``--surname`` picks lineages by hand. A lineage book requests a life story for
every member that has none yet, so it can be expensive: the cloud budget guard
applies (``[cloud] budget_usd``, ``[books] budget_tokens``).

    metrikon lineage-books [--surname X ...] [--min-persons N]

PRIVACY: these books describe real, possibly living people. They are written
under ``data/export/books/`` (git-ignored); keep them private and do not
publish them without the consent of the family.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from ..config import cfg
from ..translit import slug as _slug
from . import biography, directory, labels, person_books, render

OUT = directory.OUT
TEMPLATE = "lineage.typ"


def order(mini: dict, surname: str, ids: set[str]) -> list[tuple[int, str]]:
    """(generation, id): walk the lineage's descendant lists: a person, their
    spouses, then the children by birth year. Members outside the lists get 0."""
    by_id = {p["id"]: p for p in mini["persons"]}
    seen: set[str] = set()
    out: list[tuple[int, str]] = []

    def walk(i, g):
        if i in seen or i not in ids:
            return
        seen.add(i)
        out.append((g, i))
        for s in by_id[i]["spouse_ids"]:
            if s in ids and s not in seen:
                seen.add(s)
                out.append((g, s))
        for k in sorted(by_id[i]["kid_ids"],
                        key=lambda k: (by_id[k]["birth_year"] or 9999, by_id[k]["short"])):
            walk(k, g + 1)

    for r in mini["roots"]:
        if by_id[r["id"]]["surname"] == surname:
            walk(r["id"], 1)
    rest = sorted((i for i in ids if i not in seen and i in by_id),
                  key=lambda i: (by_id[i]["surname"], by_id[i]["given"]))
    return out + [(0, i) for i in rest]


def relation(p: dict, t: dict) -> str:
    """'son of A and B; wife: C; children in the tree: 10'."""
    sex = p["sex"] if p["sex"] in ("M", "F") else "U"
    bits = []
    if p["parents"]:
        bits.append(t["child_of"][sex].format(p=p["parents"][0]))
    if p["spouses"]:
        bits.append(t["spouse_is"][sex].format(s=", ".join(p["spouses"])))
    if p["kids"]:
        bits.append(t["kids_in_tree"].format(n=len(p["kids"])))
    return "; ".join(bits)


def material(members: list[dict]) -> str:
    """Material for the prologue (model input, in English). Document years are
    marked as such: they are not years of life."""
    L = []
    for p in members:
        ev = Counter(e.get("kind") or e["type"] for e in p["events"])
        ys = sorted(e["y"] for e in p["events"] if e["y"])
        L.append(f"- {p['short']}" + (f" (life years: {p['life']})" if p["life"]
                                       else " (life years unknown)")
                 + (f"; parents: {'; '.join(p['parents'])}" if p["parents"] else "")
                 + (f"; spouses: {', '.join(p['spouses'])}" if p["spouses"] else "")
                 + (f"; children: {len(p['kids'])}" if p["kids"] else "")
                 + (f"; residence: {', '.join(p['resi'][:2])}" if p["resi"] else "")
                 + (f"; documents {ys[0]}–{ys[-1]} (not years of life): "
                    + ", ".join(f"{k.lower()} {n}" for k, n in ev.most_common(5)) if ys else ""))
    return "\n".join(L)


def selected(mini: dict, surnames: list[str] | None, n_min: int) -> list[str]:
    """The lineages that get a book, in book order (see the module docstring)."""
    if surnames:                                    # --surname: by hand, any size
        return directory.big_lineages(mini, 0, surnames)
    mode = cfg("books", "lineages", "focus")
    if isinstance(mode, (list, tuple)):             # an explicit list from the config
        return directory.big_lineages(mini, 0, [str(x) for x in mode])
    focus = directory.focus_surnames()
    if str(mode).strip().lower() == "all":
        names = directory.big_lineages(mini, n_min)
        rank = {f.casefold(): i for i, f in enumerate(focus)}
        return sorted(names, key=lambda s: rank.get(s.casefold(), len(rank)))
    if str(mode).strip().lower() != "focus":
        raise directory.BooksError(
            f'[books] lineages = {mode!r}: expected "focus", "all" or a list of surnames')
    return directory.big_lineages(mini, n_min, focus or None)


def build(conn: sqlite3.Connection, surnames: list[str] | None = None,
          min_persons: int | None = None, progress=print, client=None,
          ged: Path | None = None, out: Path | None = None, lang: str | None = None,
          keep: bool | None = None) -> list[Path]:
    """Build the lineage books; returns the PDFs."""
    out = Path(out) if out else OUT
    lang = lang or labels.language()
    t = labels.table(lang)
    archive = str(cfg("archive", "name", "Archive"))
    mini = directory.load(ged, out, lang, charts=True)
    by_id = {p["id"]: p for p in mini["persons"]}
    n_min = int(min_persons if min_persons is not None else cfg("books", "min_persons", 10))
    chosen = selected(mini, surnames, n_min)
    typ = render.install_template(TEMPLATE, out)
    booked = {e["gid"] for e in person_books.load_manifest(out).values()}
    pdfs = []
    for surname in chosen:
        ids = directory.lineage_ids(mini, surname)
        seq = order(mini, surname, ids)
        members = [by_id[i] for _, i in seq]
        bios = biography.write(conn, members, by_id, progress=lambda m: progress("  " + m),
                               client=client, lang=lang, keep=keep)
        prologue = biography.write_lineage(conn, surname, material(members), client=client,
                                           lang=lang, keep=keep)
        gens: dict[int, list] = {}
        for g, i in seq:
            p = by_id[i]
            text = bios.get(i, (None, []))[0]
            gens.setdefault(g, []).append({
                "id": i, "name": p["short"], "life": p["life"], "rel": relation(p, t),
                "sections": biography.parse_sections(text) if text else [],
                "has_book": i in booked})
        ys = sorted(e["y"] for p in members for e in p["events"] if e["y"])
        title = t["lineage_title"].format(surname=surname)
        data = {"lang": lang, "t": t, "archive": archive, "surname": surname, "title": title,
                "place": str(cfg("gedcom", "home_place", "") or ""),
                "years": f"{ys[0]}–{ys[-1]}" if ys else "",
                "prologue": biography.parse_sections(prologue) if prologue else [],
                "generations": [{"n": g, "persons": gens[g]} for g in sorted(gens) if g > 0]
                               + ([{"n": 0, "persons": gens[0]}] if 0 in gens else []),
                "trees": [tr for tr in mini["trees"] if tr["clan"] == surname],
                "stats": t["lineage_stats"].format(
                    persons=len(members), events=sum(len(p["events"]) for p in members)),
                "colophon": person_books.colophon(t)}
        stem = f"lineage-{_slug(surname)}"
        (out / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        pdf = render.compile_pdf(typ, out / f"{stem}.pdf", {"data": f"{stem}.json"}, root=out)
        pdfs.append(pdf)
        progress(f"{surname}: {len(members)} persons -> {pdf.name} "
                 f"({pdf.stat().st_size // 1024} KB)")
    return pdfs


# ---------- CLI ----------

def add_arguments(p) -> None:
    """`metrikon lineage-books`: documentary books of the big lineages."""
    p.add_argument("--surname", action="append",
                   help="only this lineage (repeatable); ignores the size threshold")
    p.add_argument("--min-persons", type=int,
                   help="a lineage gets a book from this many bearers of the surname"
                        " (default [books] min_persons = 10)")
    p.add_argument("--fresh", action="store_true",
                   help="write life stories anew even with [books] keep_texts = true")
    p.add_argument("--ged", help="GEDCOM file; default: the output of `metrikon gedcom`")
    p.add_argument("--out", help="output folder; default data/export/books")


def cmd_lineage_books(args) -> int:
    from .. import db
    try:
        biography.require_model()          # before anything else: nothing is sent otherwise
        render.require_typst()
        biography.apply_budget()
        pdfs = build(db.init(), surnames=args.surname, min_persons=args.min_persons,
                     progress=lambda m: print(m, flush=True),
                     ged=Path(args.ged) if args.ged else None,
                     out=Path(args.out) if args.out else None,
                     keep=False if getattr(args, "fresh", False) else None)
    except (biography.Disabled, render.RenderError, directory.BooksError) as exc:
        print(exc, file=sys.stderr)
        return 2
    for pdf in pdfs:
        print("PDF:", pdf)
    print("These books describe real people: keep them private.")
    return 0
