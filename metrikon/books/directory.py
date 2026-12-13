"""The directory: small books of people, families and events, without scans.

Built from the GEDCOM file of ``metrikon gedcom`` (the same tree that goes to
Gramps Web, after every merge and every human decision), not from the raw
mentions, so the books and the tree never disagree. :func:`load` is also the
person model of the documentary books (person_books, lineage_books).

``metrikon directory`` makes:

- ``directory.pdf``: all families of the archive (A5): family charts,
  descendant lists, families, personal entries, a chronicle by year, an index;
- ``directory-<surname>.pdf``: the same for every lineage with at least
  ``[books] min_persons`` bearers of the surname (their spouses and everyone in
  the lineage's charts are included);
- ``directory-unattached.pdf``: people without any family link, so that
  someone may recognise a relative among them.

PRIVACY: the books describe real, possibly living people. They are written
under ``data/export/books/`` (git-ignored); keep them private and do not
publish them without the consent of the family.
"""
from __future__ import annotations

import copy
import json
import re
import sys
from collections import Counter
from pathlib import Path

from ..config import DATA, cfg
from ..translit import slug as _slug
from . import labels, render

OUT = DATA / "export" / "books"
TEMPLATE = "directory.typ"
# Event type that gedcom.export gives to receipts and tax books; it is one
# event spanning years per person, too frequent for the chronicle.
TAX_EVENT = "Tax payments"
# A family chart on an A5 page stays readable up to about this many persons;
# bigger trees are split (see _split).
TREE_LIMIT = 18


class BooksError(RuntimeError):
    pass


def ged_path(ged: Path | None = None) -> Path:
    if ged:
        return Path(ged)
    from ..gedcom import DEFAULT_OUT
    return DEFAULT_OUT


# ---------- GEDCOM ----------

def parse_ged(path: Path) -> dict[str, dict]:
    """GEDCOM -> {xref: node}; node = {tag, value, kids: [nodes]}."""
    recs: dict[str, dict] = {}
    stack: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"(\d+) (?:(@[^@]+@) )?(\S+) ?(.*)", line)
        if not m:
            continue
        lvl, xref, tag, val = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        if tag in ("CONT", "CONC") and stack:
            stack[-1]["value"] += ("\n" if tag == "CONT" else "") + val
            continue
        node = {"tag": tag, "value": val, "kids": []}
        del stack[lvl:]
        if lvl == 0:
            if xref:
                node["tag"], node["value"] = val or tag, ""
                recs[xref] = node
        elif stack:
            stack[-1]["kids"].append(node)
        stack.append(node)
    return recs


def _k(node: dict, tag: str) -> list[dict]:
    return [k for k in node["kids"] if k["tag"] == tag]


def _v(node: dict, tag: str) -> str | None:
    ks = _k(node, tag)
    return ks[0]["value"] if ks else None


def year_of(d: str | None) -> int | None:
    m = re.search(r"\d{4}", d or "")
    return int(m.group()) if m else None


def localize_suffix(name: str, t: dict) -> str:
    """The namesake note that gedcom.export appends in English ("(father X, b. 1859)")
    in the book's language."""
    def loc(m):
        s = re.sub(r"\bfather ([^,)]+)", lambda f: t["father"].format(x=f.group(1)), m.group(1))
        s = re.sub(r"\bb\. (\d{3,4})", lambda b: t["born"].format(d=b.group(1)), s)
        return f"({s})"
    return re.sub(r"\(([^()]*)\)\s*$", loc, name)


def focus_surnames() -> list[str]:
    return [str(s) for s in (cfg("archive", "focus_surnames", []) or []) if s]


def _focus_rank(text: str, focus: list[str]) -> int:
    low = (text or "").casefold()
    return next((i for i, s in enumerate(focus) if s.casefold() in low), len(focus))


def load(ged: Path | None = None, out: Path | None = None, lang: str | None = None,
         charts: bool = False) -> dict:
    """People, families, descendant lists, charts and the chronicle from the GEDCOM.

    Person ids are GEDCOM xrefs without '@' ("I12"): person.id of the archive,
    or family_known.KNOWN_BASE + id for people known from family testimony.
    ``charts=True`` also draws the family charts into ``out/trees/``.
    """
    path = ged_path(ged)
    if not path.exists():
        raise BooksError(f"no GEDCOM file at {path}: run `metrikon gedcom` first")
    t = labels.table(lang)
    out = Path(out) if out else OUT
    focus = focus_surnames()
    recs = parse_ged(path)
    indi = {x: r for x, r in recs.items() if r["tag"] == "INDI"}
    fam = {x: r for x, r in recs.items() if r["tag"] == "FAM"}
    sour = {x: _v(r, "TITL") for x, r in recs.items() if r["tag"] == "SOUR"}
    from ..family_known import SOURCE_XREF

    def name_node(x):
        ns = _k(indi[x], "NAME")
        return ns[0] if ns else {"value": "?", "kids": []}

    def full(x):
        return localize_suffix(" ".join(name_node(x)["value"].replace("/", "").split()) or "?", t)

    def short(x):   # without the namesake suffix
        n = name_node(x)
        return " ".join(f"{_v(n, 'GIVN') or ''} {_v(n, 'SURN') or ''}".split()) or full(x)

    def ev_date(x, tag):
        return next((_v(e, "DATE") for e in _k(indi[x], tag) if _v(e, "DATE")), None)

    def life(x):
        b, d = labels.date(ev_date(x, "BIRT"), t), labels.date(ev_date(x, "DEAT"), t)
        if b and d:
            return f"{b} – {d}"
        return t["born"].format(d=b) if b else (t["died"].format(d=d) if d else "")

    P: dict[str, dict] = {}
    chron: dict[tuple, dict] = {}
    for x, r in indi.items():
        famc = [k["value"] for k in _k(r, "FAMC") if k["value"] in fam]
        parents = [(_v(fam[f], "HUSB"), _v(fam[f], "WIFE")) for f in famc]
        spouses, kids = [], []
        for f in (k["value"] for k in _k(r, "FAMS")):
            if f not in fam:
                continue
            other = _v(fam[f], "WIFE") if _v(fam[f], "HUSB") == x else _v(fam[f], "HUSB")
            if other in indi:
                spouses.append(other)
            kids += [k["value"] for k in _k(fam[f], "CHIL") if k["value"] in indi]
        events = []
        for e in _k(r, "EVEN"):
            title = re.split(r":\s*[“«\"]", _v(e, "NOTE") or "", maxsplit=1)[0].strip()
            kind = _v(e, "TYPE") or ""
            y = year_of(_v(e, "DATE"))
            events.append({"y": y, "date": labels.date(_v(e, "DATE"), t) or "", "kind": kind,
                           "type": labels.event_type(t, kind), "doc": title})
            if y and kind != TAX_EVENT:
                key = (y, kind, title)
                chron.setdefault(key, {"y": y, "kind": kind, "type": labels.event_type(t, kind),
                                       "doc": title, "who": []})["who"].append(x)
        for e in _k(r, "DEAT"):
            if _v(e, "DATE"):
                events.append({"y": year_of(_v(e, "DATE")), "date": labels.date(_v(e, "DATE"), t),
                               "kind": "Death", "type": labels.event_type(t, "Death"),
                               "doc": ""})
        events.sort(key=lambda e: (e["y"] or 9999, e["type"]))
        resi = []
        for e in _k(r, "RESI"):
            pl = _v(e, "ADDR") or _v(e, "PLAC")
            if pl:
                resi.append(pl + (f" ({labels.date(_v(e, 'DATE'), t)})" if _v(e, "DATE") else ""))
        note = next((k["value"] for k in _k(r, "NOTE")
                     if k["value"].startswith("As written in the documents")), "")
        nn = name_node(x)
        P[x] = {"id": x.strip("@"), "name": full(x), "short": short(x), "life": life(x),
                "birth_year": year_of(ev_date(x, "BIRT")),
                "death_year": year_of(ev_date(x, "DEAT")),
                "surname": _v(nn, "SURN") or "", "given": _v(nn, "GIVN") or "",
                "parents": [],
                "parent_ids": [p.strip("@") for pr in parents for p in pr if p in indi],
                "spouses": [], "spouse_ids": [s.strip("@") for s in spouses],
                "kids": [], "kid_ids": [k.strip("@") for k in kids],
                "_parents": parents, "_spouses": spouses, "_kids": kids,
                "occu": list(dict.fromkeys(k["value"] for k in _k(r, "OCCU")))[:3],
                "resi": resi[:4], "events": events,
                "written": note.split("\n")[0].split(": ", 1)[-1] if note else "",
                "sex": _v(r, "SEX") or "U",
                "known": any(k["value"] == SOURCE_XREF for k in _k(r, "SOUR"))}
    for x, p in P.items():
        p["parents"] = [f" {t['and']} ".join(P[q]["short"] for q in pr if q in P)
                        for pr in p.pop("_parents")]
        p["spouses"] = [P[s]["short"] for s in p.pop("_spouses")]
        p["kids"] = [P[k]["short"] + (f" ({P[k]['life']})" if P[k]["life"] else "")
                     for k in p.pop("_kids")]

    # Descendant lists from the founders (persons without parents in the tree).
    def node(x, seen):
        seen.add(x)
        ch = []
        for f in (k["value"] for k in _k(indi[x], "FAMS")):
            if f in fam:
                ch += [k["value"] for k in _k(fam[f], "CHIL") if k["value"] in indi]
        elsewhere = (bool(ch) and all(c in seen for c in ch)) or None
        ch = [c for c in ch if c not in seen]
        ch = sorted(dict.fromkeys(ch), key=lambda c: (P[c]["birth_year"] or 9999, P[c]["short"]))
        seen.update(ch)     # a child appears once, even if it is in two families
        return {"id": x.strip("@"), "name": P[x]["short"], "life": P[x]["life"],
                "sex": P[x]["sex"], "spouses": P[x]["spouses"], "elsewhere": elsewhere,
                "kids": [node(c, seen) for c in ch],
                "sp": [{"id": s, "name": P[f"@{s}@"]["short"], "life": P[f"@{s}@"]["life"],
                        "sex": P[f"@{s}@"]["sex"]} for s in P[x]["spouse_ids"]]}

    married_in = {s for p in P.values() for s in p["spouse_ids"]}
    roots: list[dict] = []
    seen: set[str] = set()
    cand = [x for x, p in P.items() if not p["parent_ids"] and p["kid_ids"]]
    # The archive's own lineages first ([archive] focus_surnames, in that
    # order), so a couple's children land in the list of the husband's lineage;
    # husband before wife: a wife without parents in the tree is shown in her
    # husband's list instead of founding a list of her own.
    cand.sort(key=lambda x: (_focus_rank(P[x]["surname"], focus), P[x]["sex"] == "F",
                             -len(P[x]["kid_ids"])))
    for x in cand:
        if x in seen or (x.strip("@") in married_in and P[x]["sex"] == "F"
                         and any(f"@{s}@" in seen or not P[f"@{s}@"]["parent_ids"]
                                 for s in P[x]["spouse_ids"])):
            continue
        n = node(x, seen)
        if _size(n) >= 3:
            roots.append(n)
    roots.sort(key=lambda n: (_focus_rank(P[f"@{n['id']}@"]["surname"], focus), -_size(n)))
    families = []
    for f, r in fam.items():
        h, w = _v(r, "HUSB"), _v(r, "WIFE")
        families.append({
            "husband": P[h]["short"] if h in P else None, "h_life": P[h]["life"] if h in P else "",
            "h_id": h.strip("@") if h in P else None,
            "wife": P[w]["short"] if w in P else None, "w_life": P[w]["life"] if w in P else "",
            "w_id": w.strip("@") if w in P else None,
            "kids": [P[k["value"]]["short"] + (f" ({P[k['value']]['life']})"
                                               if P[k["value"]]["life"] else "")
                     for k in _k(r, "CHIL") if k["value"] in P]})
    families.sort(key=lambda f: (_focus_rank(f"{f['husband']} {f['wife']}", focus),
                                 f["husband"] or f["wife"] or ""))
    chronicle = sorted(chron.values(), key=lambda e: (e["y"], e["type"], e["doc"]))
    for e in chronicle:
        e["ids"] = [x.strip("@") for x in dict.fromkeys(e["who"])]
        e["who"] = [P[x]["short"] for x in dict.fromkeys(e["who"])]
    persons = sorted(P.values(), key=lambda p: (p["surname"], p["given"], p["name"]))
    trees = _charts(roots, P, out, t) if charts else []
    return {"roots": roots, "trees": trees, "families": families, "persons": persons,
            "chronicle": chronicle,
            "stats": {"persons": len(P), "families": len(fam), "sources": len(sour),
                      "events": sum(len(p["events"]) for p in P.values())}}


def _size(n: dict) -> int:
    return 1 + sum(_size(k) for k in n["kids"])


def _split(tree: dict, limit: int = TREE_LIMIT) -> list[dict]:
    """A big tree on an A5 page would need a magnifying glass: cut off branches
    until every tree has at most ``limit`` persons. Each time the biggest branch
    that fits into one tree on its own is cut, so the root keeps a meaningful
    tree (not "founder -> son" of two persons) and at least 4 persons."""
    out = [tree]
    while _size(tree) > limit:
        nodes, stack = [], list(tree["kids"])
        while stack:
            n = stack.pop()
            nodes.append(n)
            stack += n["kids"]
        ok = [n for n in nodes if n["kids"] and _size(tree) - _size(n) + 1 >= 4]
        fits = [n for n in ok if 4 <= _size(n) <= limit]
        best = max(fits or ok, key=_size, default=None)
        if best is None:
            break
        part = copy.deepcopy(best)
        best["kids"] = []
        best["cont"] = part["name"]
        out += _split(part, limit)
    return out


def _tree_dot(root: dict, t: dict) -> str:
    """Descendants left to right (generations are columns, children are stacked:
    families with 10-13 children would not fit a page otherwise). A box is a
    family: the person (frame colour by sex) and "⚭ spouse"."""
    L = ['digraph G {', ('graph [rankdir=LR, nodesep=0.05, ranksep=0.28, splines=ortho, '
                         'bgcolor="transparent"];'),
         ('node [shape=box, style="rounded,filled", fontname="DejaVu Sans", fontsize=8, '
          'margin="0.05,0.02", penwidth=0.6, height=0.2];'),
         'edge [arrowhead=none, penwidth=0.6, color="#666666"];']
    esc = render.dot_label

    def walk(n):
        fill = {"M": "#dbe8f5", "F": "#f6dde4"}.get(n["sex"], "#eeeeee")
        lab = esc(n["name"]) + (f", {esc(n['life'])}" if n["life"] else "")
        for sp in n["sp"]:
            lab += "\\n⚭ " + esc(sp["name"]) + (f", {esc(sp['life'])}" if sp["life"] else "")
        if n.get("elsewhere"):
            lab += "\\n" + esc(t["tree_elsewhere"])
        if n.get("cont"):
            lab += "\\n" + esc(t["tree_cont"].format(name=n["cont"]))
        L.append(f'"{n["id"]}" [label="{lab}", fillcolor="{fill}"];')
        for k in n["kids"]:
            walk(k)
            L.append(f'"{n["id"]}" -> "{k["id"]}";')

    walk(root)
    L.append("}")
    return "\n".join(L)


def _charts(roots: list[dict], P: dict, out: Path, t: dict) -> list[dict]:
    trees = []
    (out / "trees").mkdir(parents=True, exist_ok=True)
    for r in roots:
        for k, tr in enumerate(_split(copy.deepcopy(r))):
            g = render.dot_svg(_tree_dot(tr, t))
            if not g:
                continue
            fn = f"trees/tree-{len(trees)}.svg"
            (out / fn).write_text(g[0], encoding="utf-8")
            ids, stack = [], [tr]
            while stack:
                n = stack.pop()
                ids += [n["id"]] + [x["id"] for x in n["sp"]]
                stack += n["kids"]
            trees.append({"title": (t["tree_root"] if k == 0 else t["tree_part"]).format(
                              name=r["name"] if k == 0 else tr["name"]),
                          "svg": fn, "w": g[1], "h": g[2], "size": _size(tr), "ids": ids,
                          "clan": P[f"@{r['id']}@"]["surname"]})
    return trees


# ---------- Books ----------

def _book(data: dict, title: str, subtitle: str, intro: str, t: dict, lang: str) -> dict:
    return {**data, "title": title, "subtitle": subtitle, "intro": intro, "t": t, "lang": lang,
            "place": str(cfg("gedcom", "home_place", "") or "")}


def _subset(mini: dict, ids: set[str], trees: list) -> dict:
    roots = [r for r in mini["roots"] if r["id"] in ids]
    fams = [f for f in mini["families"] if f["h_id"] in ids or f["w_id"] in ids]
    persons = [p for p in mini["persons"] if p["id"] in ids]
    chron = [e for e in mini["chronicle"] if set(e.get("ids", [])) & ids]
    return {"trees": trees, "roots": roots, "families": fams, "persons": persons,
            "chronicle": chron,
            "stats": {"persons": len(persons), "families": len(fams),
                      "events": sum(len(p["events"]) for p in persons),
                      "sources": mini["stats"]["sources"]}}


def lineage_ids(mini: dict, surname: str) -> set[str]:
    """Members of a lineage: bearers of the surname, everyone in the lineage's
    charts, and their spouses (wives and husbands from other families)."""
    by_id = {p["id"]: p for p in mini["persons"]}
    ids = {p["id"] for p in mini["persons"] if p["surname"] == surname}
    for tr in mini["trees"]:
        if tr["clan"] == surname:
            ids |= set(tr["ids"])
    ids |= {s for i in list(ids) for s in by_id.get(i, {}).get("spouse_ids", [])}
    return ids


def big_lineages(mini: dict, min_persons: int, only: list[str] | None = None) -> list[str]:
    """Surnames with at least ``min_persons`` bearers, the biggest first;
    restricted to ``only`` when given."""
    counts = Counter(p["surname"] for p in mini["persons"] if p["surname"])
    want = {s.casefold() for s in only} if only else None
    return [s for s, n in counts.most_common()
            if n >= min_persons and (want is None or s.casefold() in want)]


def build(ged: Path | None = None, out: Path | None = None, lang: str | None = None,
          min_persons: int | None = None, lineages: bool = True, progress=print) -> list[Path]:
    """All directory books; returns the PDFs."""
    render.require_typst()
    out = Path(out) if out else OUT
    lang = lang or labels.language()
    t = labels.table(lang)
    archive = str(cfg("archive", "name", "Archive"))
    mini = load(ged, out, lang, charts=True)
    typ = render.install_template(TEMPLATE, out)
    pdfs = []

    def make(stem: str, data: dict) -> Path:
        (out / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        pdf = render.compile_pdf(typ, out / f"{stem}.pdf", {"data": f"{stem}.json"}, root=out)
        pdfs.append(pdf)
        return pdf

    pdf = make("directory", _book(mini, t["directory_title"].format(archive=archive),
                                  t["directory_subtitle"], "", t, lang))
    progress(f"all families: {mini['stats']['persons']} persons, "
             f"{len(mini['trees'])} charts -> {pdf.name}")
    if lineages:
        n_min = int(min_persons if min_persons is not None else cfg("books", "min_persons", 10))
        for surname in big_lineages(mini, n_min):
            trees = [tr for tr in mini["trees"] if tr["clan"] == surname]
            data = _subset(mini, lineage_ids(mini, surname), trees)
            pdf = make(f"directory-{_slug(surname)}", _book(
                data, t["lineage_dir_title"].format(surname=surname), t["lineage_dir_subtitle"],
                t["lineage_dir_intro"].format(surname=surname), t, lang))
            progress(f"{surname}: {data['stats']['persons']} persons -> {pdf.name}")
    lone = {p["id"] for p in mini["persons"]
            if not p["parent_ids"] and not p["spouse_ids"] and not p["kid_ids"]}
    if lone:
        data = _subset(mini, lone, [])
        pdf = make("directory-unattached", _book(data, t["unattached_title"],
                                                 t["unattached_subtitle"], t["unattached_intro"],
                                                 t, lang))
        progress(f"without a family link: {data['stats']['persons']} persons -> {pdf.name}")
    return pdfs


# ---------- CLI ----------

def add_arguments(p) -> None:
    """`metrikon directory`: small books (A5) of people, families and events."""
    p.add_argument("--ged", help="GEDCOM file; default: the output of `metrikon gedcom`")
    p.add_argument("--out", help="output folder; default data/export/books")
    p.add_argument("--min-persons", type=int,
                   help="a lineage gets its own book from this many bearers of the surname"
                        " (default [books] min_persons = 10)")
    p.add_argument("--no-lineages", action="store_true", help="only the book of all families")


def cmd_directory(args) -> int:
    try:
        for pdf in build(Path(args.ged) if args.ged else None, Path(args.out) if args.out else None,
                         min_persons=args.min_persons, lineages=not args.no_lineages,
                         progress=lambda m: print(m, flush=True)):
            print("PDF:", pdf)
    except (BooksError, render.RenderError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print("These books describe real people: keep them private.")
    return 0
