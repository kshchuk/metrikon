"""Family tree as GEDCOM 5.5.1 — for Gramps / Gramps Web and any genealogy program.

A person is a cluster of mentions (identity.cluster). Which persons go into the
file is configurable (``[gedcom] unlinked_min_mentions``): by default everyone
with at least one family link; officials, notaries and one-off witnesses stay
in the database but do not clutter the tree.

Every person carries sources: the archive document (SOUR) and the line where
the person is named (PAGE — line id and the text as written). Nothing is added
"from ourselves": a date that is not in a document does not appear; spelling
variants of the name go into a NOTE.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .config import cfg
from .db import DATA
from .identity import _year, given_key

# Default output path (cli `gedcom` and deploy/gramps-web/reimport.sh use it).
DEFAULT_OUT = DATA / "export" / "archive.ged"

MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
# Month-name stems (Polish, Ukrainian, German) -> month number.
_PL = {"stycz": 1, "lut": 2, "marc": 3, "marz": 3, "kwie": 4, "maj": 5, "czerw": 6, "lip": 7,
       "sierp": 8, "wrze": 9, "paźdz": 10, "pazdz": 10, "listop": 11, "grud": 12,
       "січ": 1, "лют": 2, "берез": 3, "квіт": 4, "трав": 5, "черв": 6, "лип": 7,
       "серп": 8, "верес": 9, "жовт": 10, "листоп": 11, "груд": 12,
       "jän": 1, "jan": 1, "feb": 2, "märz": 3, "apr": 4, "mai": 5, "jun": 6, "jul": 7,
       "aug": 8, "sep": 9, "okt": 10, "nov": 11, "dez": 12}

# Role in a document -> a person's event. Without events, Gramps reports,
# timelines and charts stay empty (people would only be "mentioned in a
# document"). Party or owner — by document type; taxes collapse into one event
# spanning the years.
EVENT_ROLE = {"buyer": "Purchase", "seller": "Sale", "heir": "Inheritance",
              "plaintiff": "Lawsuit (plaintiff)", "defendant": "Lawsuit (defendant)",
              "witness": "Witness", "guardian": "Guardian", "ward": "Ward", "sender": "Letter",
              "neighbour": "Neighbouring plot"}
EVENT_DOC = {"contract": "Contract", "court": "Lawsuit", "summons": "Lawsuit",
             "decree": "Court decree", "land-register": "Land register", "inheritance": "Inheritance",
             "letter": "Letter", "certificate": "Certificate", "military": "Military record",
             "notice": "Notice"}
TAX_DOCS = {"receipt", "tax-book"}

PARENT_RELS = {"son", "daughter", "child"}          # the mention IS a child of the target
CHILD_RELS = {"father", "mother"}                    # the mention IS a parent of the target
SPOUSE_RELS = {"wife", "husband", "widow_of", "widower_of"}


def gdate(text: str | None) -> str | None:
    """'9/6 844' -> '9 JUN 1844'; 'dnia 20 maja 1884' -> '20 MAY 1884'; otherwise the year."""
    if not text:
        return None
    y = _year(text)
    if y is None:
        return None
    m = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})", text)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31:
        return f"{int(m.group(1))} {MON[int(m.group(2)) - 1]} {y}"
    low = text.lower()
    for k, mo in _PL.items():
        if k in low:
            d = re.search(r"(?<!\d)(\d{1,2})(?!\d)", low)
            return f"{int(d.group(1))} {MON[mo - 1]} {y}" if d else f"{MON[mo - 1]} {y}"
    return str(y)


def _esc(s: str) -> str:
    return " ".join((s or "").replace("@", "@@").split())


def _site() -> str | None:
    """Base URL of the review UI for "open this line in the archive" links
    (#doc=<sheet>&line=<line>), only if [gedcom] link_review is on."""
    url = (cfg("web", "public_url", "") or "").strip()
    if not url or not cfg("gedcom", "link_review", False):
        return None
    return url.rstrip("/") + "/"


def _note(level: int, text: str, tag: str = "NOTE") -> list[str]:
    """Multi-line GEDCOM note: CONT for every line, CONC for long chunks."""
    out = []
    for i, line in enumerate((text or "").replace("@", "@@").split("\n")):
        chunks = [line[k:k + 200] for k in range(0, len(line), 200)] or [""]
        out.append(f"{level if i == 0 else level + 1} {tag if i == 0 else 'CONT'} {chunks[0]}")
        out += [f"{level + 1} CONC {c}" for c in chunks[1:]]
    return out


def _events(p: int, ms: list, doc_year: dict, sour: dict, docs: dict, has_death: bool,
            pg: dict | None = None) -> list[str]:
    """A person's events from their roles in documents: one event per (document, type)."""
    L: list[str] = []
    seen, tax, dead = set(), [], []
    for m in sorted(ms, key=lambda m: (doc_year.get(m[7]) or 9999, m[7])):
        role, doc, dtype = m[3], m[7], m[8]
        y = doc_year.get(doc)
        if role == "deceased":
            if y:
                dead.append(y)
            continue
        if dtype in TAX_DOCS and role in ("payer", "owner", "party", "addressee"):
            tax.append(m)
            continue
        kind = EVENT_ROLE.get(role) or (EVENT_DOC.get(dtype) if role in ("party", "owner", "addressee")
                                        else None)
        if not kind or (doc, kind) in seen:
            continue
        seen.add((doc, kind))
        L += ["1 EVEN", f"2 TYPE {kind}"]
        if y:
            L.append(f"2 DATE {y}")
        L.append(f"2 NOTE {_esc(re.sub(r'[.]pdf$', '', docs[doc][2]))}: “{_esc(m[2])[:80]}”")
        L += [f"2 SOUR {sour[doc]}",
              f"3 PAGE {(pg or {}).get(m[4], '')}{_esc(m[5] or m[4])}: {_esc(m[6] or m[2])[:200]}"]
    if tax:
        ys = sorted({doc_year.get(m[7]) for m in tax} - {None})
        L += ["1 EVEN", "2 TYPE Tax payments"]
        if ys:
            L.append(f"2 DATE {ys[0]}" if ys[0] == ys[-1] else f"2 DATE FROM {ys[0]} TO {ys[-1]}")
        L.append(f"2 NOTE Receipts and tax books: {len({m[7] for m in tax})}")
        for doc in list(dict.fromkeys(m[7] for m in tax))[:8]:
            L.append(f"2 SOUR {sour[doc]}")
    # "The late X" in a document of year y: died before y (if no exact death date).
    if dead and not has_death:
        L += ["1 DEAT", f"2 DATE BEF {min(dead)}",
              "2 NOTE Called deceased in a document of this year; no exact date."]
    return L


def _home(keep: set[int], persons: dict, inferred: dict) -> int | None:
    """The tree's home person (first in the file, so Gramps numbers it first and
    sync_tree.py makes it the default person for reports and charts).

    [gedcom] home_person = "Given Surname [birth year]"; if empty, the person
    with the most mentions among [archive] focus_surnames; otherwise none."""
    spec = (cfg("gedcom", "home_person", "") or "").split()
    if spec:
        year = int(spec[-1]) if spec[-1].isdigit() else None
        words = spec[:-1] if year else spec
        g = given_key(words[0]) if words else None
        sur = " ".join(words[1:]).casefold()
        cands = [x for x in keep if persons[x]["given"] == g
                 and (not sur or (persons[x]["surname"] or inferred.get(x, "")).casefold() == sur)
                 and (year is None or persons[x]["birth_year"] == year)]
    else:
        focus = {s.casefold() for s in (cfg("archive", "focus_surnames", []) or []) if s}
        cands = [x for x in keep if focus and persons[x]["given"]
                 and (persons[x]["surname"] or inferred.get(x, "")).casefold() in focus]
    return max(cands, key=lambda x: persons[x]["n_mentions"], default=None)


def export(conn: sqlite3.Connection, out: Path | None = None, media: bool = True) -> dict:
    out = Path(out) if out else DEFAULT_OUT
    site = _site()
    focus = [s for s in (cfg("archive", "focus_surnames", []) or []) if s]
    home_place = (cfg("gedcom", "home_place", "") or "").strip()
    pid = dict(conn.execute("SELECT mention_id, person_id FROM person_link"))
    persons = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM person")}
    # Relations at the level of persons.
    parents: dict[int, Counter] = defaultdict(Counter)
    spouses: dict[int, set[int]] = defaultdict(set)
    sp_n: dict[int, Counter] = defaultdict(Counter)
    for a, rel, b in conn.execute("SELECT mention_id, rel, target_id FROM mention_rel"):
        x, y = pid.get(a), pid.get(b)
        if x is None or y is None or x == y:
            continue
        if rel in PARENT_RELS:
            parents[x][y] += 1
        elif rel in CHILD_RELS:
            parents[y][x] += 1
        elif rel in SPOUSE_RELS:
            sp_n[x][y] += 1
            sp_n[y][x] += 1

    # Spouses only if the link is not lost against the main one: a couple named
    # together in thirty documents vs. a "spouse" in two (a mis-attached line);
    # every such weak link used to create a separate family.
    def strong(x, y):
        top = max(sp_n[x].values())
        return sp_n[x][y] * 3 >= top
    for x in sp_n:
        for y in sp_n[x]:
            if strong(x, y) and strong(y, x):
                spouses[x].add(y)
    # People and links known from family testimony, not from documents
    # (family_known.py): numbered from family_known.KNOWN_BASE, their links
    # outweigh documentary ones. A no-op while its tables are absent or empty.
    from . import family_known
    known = family_known.merge(conn, persons, parents, spouses)
    related = set(parents) | {p for ps in parents.values() for p in ps} | set(spouses)
    # Who goes into the tree: everyone with a family link; persons without any
    # link only if they have at least [gedcom] unlinked_min_mentions mentions
    # (0 = never) and a given name.
    unlinked_min = int(cfg("gedcom", "unlinked_min_mentions", 0) or 0)
    keep = {i for i, p in persons.items()
            if i in related or (unlinked_min > 0 and p["n_mentions"] >= unlinked_min and p["given"])}
    # Mentions, documents and attributes of each person.
    ments: dict[int, list] = defaultdict(list)
    for r in conn.execute(
            "SELECT l.person_id, pm.id, pm.name, pm.role, pm.sheet_id, pm.line_id, t.text,"
            "       s.document_id, pm.doc_type FROM person_link l"
            "  JOIN person_mention pm ON pm.id = l.mention_id"
            "  JOIN sheet s ON s.id = pm.sheet_id"
            "  LEFT JOIN line_text t ON t.line_id = pm.line_id"):
        if r[0] in keep:
            ments[r[0]].append(r)
    attrs: dict[int, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for person, kind, value in conn.execute(
            "SELECT l.person_id, a.kind, a.value FROM mention_attr a"
            "  JOIN person_link l ON l.mention_id = a.mention_id"):
        if person in keep:
            attrs[person][kind].append(value)
    docs = {r[0]: r for r in conn.execute("SELECT id, folder, filename, year_hint FROM document")}
    doc_year = dict(conn.execute(
        "SELECT d.id, COALESCE(dy.year, d.year_hint) FROM document d"
        " LEFT JOIN document_year dy ON dy.document_id = d.id"))
    used_docs = sorted({m[7] for ms in ments.values() for m in ms})
    sour = {d: f"@S{i}@" for i, d in enumerate(used_docs, 1)}
    # Images for Gramps Web (gramps_media.py): sheets attach to the source, the
    # mention's line to the citation. Without them the tree offers no way to
    # see the document.
    M = {"sheets": {}, "lines": {}, "pdfs": {}}
    if media:
        from . import gramps_media
        M = gramps_media.build(conn, set(used_docs),
                               {m[5] for ms in ments.values() for m in ms[:30] if m[5]})
        # The original PDF: from every fact one can reach the scan itself.
        M["pdfs"] = gramps_media.pdfs(conn, set(used_docs))
    # PDF pages of each sheet (a stitched sheet = several scanner passes).
    pdf_pages: dict[str, list] = defaultdict(list)
    for sid, n in conn.execute("SELECT sp.sheet_id, p.pdf_page FROM sheet_pass sp"
                               " JOIN scan_pass p ON p.id = sp.scan_pass_id"):
        pdf_pages[sid].append(n + 1)
    pg = {sid: (f"PDF p. {min(ns)}" if min(ns) == max(ns) else f"PDF pp. {min(ns)}–{max(ns)}") + " · "
          for sid, ns in pdf_pages.items()}
    obje = {}
    for kind in ("pdfs", "sheets", "lines"):
        for key, rel in M[kind].items():
            obje[(kind, key)] = (f"@M{len(obje) + 1}@", rel)
    sheets_of: dict[str, list] = defaultdict(list)
    for sid, doc, n in conn.execute("SELECT id, document_id, ordinal FROM sheet ORDER BY ordinal"):
        sheets_of[doc].append(sid)
    # Places of residence: person -> {settlement: [document years]}.
    from . import places as _places
    geo = _places.geocode(conn, progress=lambda *_: None)
    res: dict[int, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for person, value, yr in conn.execute(
            "SELECT l.person_id, a.value, COALESCE(dy.year, d.year_hint) FROM mention_attr a"
            "  JOIN person_link l ON l.mention_id = a.mention_id"
            "  JOIN person_mention pm ON pm.id = a.mention_id JOIN sheet s ON s.id = pm.sheet_id"
            "  JOIN document d ON d.id = s.document_id"
            "  LEFT JOIN document_year dy ON dy.document_id = d.id WHERE a.kind = 'place'"):
        name = _places.canonical(value)
        if name:
            res[person][name].append(yr)

    # Families: child -> (father, mother); a father with a single known wife — a couple.
    def sex(p):
        return persons[p]["sex"]

    fams: dict[tuple, set[int]] = defaultdict(set)
    for child, ps in parents.items():
        if child not in keep:
            continue
        # Father and mother are those most documents point to: one wrong
        # attachment (a wife named as her husband's "mother") must not
        # outweigh the metrical books.
        ranked = [p for p, _ in ps.most_common() if p in keep]
        f = next((p for p in ranked if sex(p) != "f"), None)
        m = next((p for p in ranked if sex(p) == "f"), None)
        if f and not m and len({s for s in spouses.get(f, ()) if s in keep}) == 1:
            m = next(iter(s for s in spouses[f] if s in keep))
        if m and not f and len({s for s in spouses.get(m, ()) if s in keep}) == 1:
            f = next(iter(s for s in spouses[m] if s in keep))
        if f or m:
            fams[(f, m)].add(child)
    for a, ss in spouses.items():
        for b in ss:
            # Same-sex spouses here are a wrong relation from the model, not a family.
            if a in keep and b in keep and not (sex(a) == sex(b) and sex(a) in ("m", "f")):
                h, w = (a, b) if sex(a) != "f" else (b, a)
                fams.setdefault((h, w), set())
    # A surname found in no mention: from the father (child), the husband
    # (wife), the son (father). An inferred surname is marked in a NOTE.
    inferred: dict[int, str] = {}
    for _ in range(3):
        for (f, m), kids in fams.items():
            fs = (f and (persons[f]["surname"] or inferred.get(f)))
            for c in kids:
                if not persons[c]["surname"] and fs and c not in inferred:
                    inferred[c] = fs
            if m and not persons[m]["surname"] and fs and m not in inferred:
                inferred[m] = fs
            if f and not persons[f]["surname"] and f not in inferred:
                ks = [persons[c]["surname"] for c in kids
                      if persons[c]["surname"] and persons[c]["sex"] == "m"]
                if ks:
                    inferred[f] = Counter(ks).most_common(1)[0][0]
    # Whoever still has no surname is a separate person without a family that
    # has one (Latin metrics "Joannes filius Joannis"): not in the tree, kept in the DB.
    drop = {p for p in keep if not persons[p]["surname"] and p not in inferred}
    # No given name and a single mention ("? Nowak") is only noise in the tree.
    drop |= {p for p in keep if not persons[p]["given"] and persons[p]["n_mentions"] < 2}
    keep -= drop
    for k in list(fams):
        kids = {c for c in fams[k] if c in keep}
        f, m = (k[0] if k[0] in keep else None), (k[1] if k[1] in keep else None)
        del fams[k]
        if f or m:
            fams.setdefault((f, m), set()).update(kids)
    # One main wife per father (otherwise far too many families): a father whose
    # children have three different "mothers", one document each. Children go
    # to the confirmed wife (spouse relation), without one to the mother named
    # with the most children. A separate family remains only for real multiple
    # marriages.
    by_f: dict[int, list] = defaultdict(list)
    for (f, m), kids in fams.items():
        if f:
            by_f[f].append((m, kids))
    for f, lst in by_f.items():
        wives = {s for s in spouses.get(f, ()) if s in keep}
        cand = Counter()
        for m, kids in lst:
            if m:
                cand[m] += len(kids) + (100 if m in wives else 0)
        main = cand.most_common(1)[0][0] if cand else None
        for m, kids in lst:
            if m == main or (m in wives and m is not None):
                continue
            fams.setdefault((f, main), set()).update(kids)
            del fams[(f, m)]
    # A mother without a husband but with a single confirmed husband — to him.
    for (f, m) in [k for k in fams if k[0] is None and k[1]]:
        hs = [h for h in spouses.get(m, ()) if h in keep]
        if len(hs) == 1:
            fams.setdefault((hs[0], m), set()).update(fams.pop((None, m)))
    # One parent and no child is no family (a widow whose husband is not in the tree).
    for k in [k for k, kids in fams.items() if not kids and not (k[0] and k[1])]:
        del fams[k]
    indi = {p: f"@I{p}@" for p in keep}
    fam_id = {k: f"@F{i}@" for i, k in enumerate(fams, 1)}
    famc: dict[int, list] = defaultdict(list)
    fams_of: dict[int, list] = defaultdict(list)
    for k, kids in fams.items():
        for c in kids:
            famc[c].append(fam_id[k])
        for p in k:
            if p:
                fams_of[p].append(fam_id[k])

    L = ["0 HEAD", "1 SOUR METRIKON", f"2 NAME {_esc(cfg('archive', 'name', 'Archive'))}",
         "1 GEDC", "2 VERS 5.5.1",
         "2 FORM LINEAGE-LINKED", "1 CHAR UTF-8", f"1 DATE {date.today():%d %b %Y}".upper(),
         "1 NOTE Generated automatically from the archive: every fact cites its source — "
         "document and line."]
    # Namesakes look identical in the Gramps list; a name suffix tells them
    # apart: father's name, birth year or document years.
    same_name = Counter(((persons[p]["given"] or ""), persons[p]["surname"] or inferred.get(p, ""))
                        for p in keep)

    def suffix(P, surname):
        if same_name[((P["given"] or ""), surname)] < 2:
            return ""
        bits = []
        if P["father_given"]:
            bits.append(f"father {P['father_given'].capitalize()}")
        if P["birth_year"]:
            bits.append(f"b. {P['birth_year']}")
        elif P["first_year"]:
            bits.append(f"{P['first_year']}" + (f"–{P['last_year']}" if P["last_year"]
                                                  and P["last_year"] != P["first_year"] else ""))
        return "(" + ", ".join(bits) + ")" if bits else ""

    # The home person goes first: Gramps numbers persons in file order, and
    # reports and charts start from the home person (sync_tree.py) rather than
    # from whoever happens to have the lowest number.
    home = _home(keep, persons, inferred)
    for p in sorted(keep, key=lambda x: (x != home, x)):
        P = persons[p]
        given = (P["given"] or "").capitalize()
        surname = P["surname"] or inferred.get(p, "")
        sfx = suffix(P, surname)
        L += [f"0 {indi[p]} INDI", f"1 NAME {_esc(given)} /{_esc(surname)}/" + (f" {_esc(sfx)}" if sfx else "")]
        if given:
            L.append(f"2 GIVN {_esc(given)}")
        if surname:
            L.append(f"2 SURN {_esc(surname)}")
        if sfx:
            L.append(f"2 NSFX {_esc(sfx)}")
        L.append(f"1 SEX {'M' if P['sex'] == 'm' else 'F' if P['sex'] == 'f' else 'U'}")
        if p in known:      # family testimony: no documents, its own source
            L += family_known.indi_lines(known[p])
            L += [f"1 FAMC {f}" for f in famc.get(p, [])]
            L += [f"1 FAMS {f}" for f in fams_of.get(p, [])]
            continue
        A = attrs.get(p, {})
        for tag, kind in (("BIRT", "birth_date"), ("DEAT", "death_date"), ("BAPM", "baptism_date")):
            ds = [d for d in (gdate(v) for v in A.get(kind, [])) if d]
            if ds:
                L += [f"1 {tag}", f"2 DATE {Counter(ds).most_common(1)[0][0]}"]
        if not A.get("birth_date") and P["birth_year"]:
            L += ["1 BIRT", f"2 DATE ABT {P['birth_year']}"]
        L += _events(p, ments.get(p, []), doc_year, sour, docs,
                     has_death=bool([d for d in map(gdate, A.get("death_date", [])) if d]), pg=pg)
        # Residence with place and coordinates — for the Gramps Web map. The
        # place comes from documents that name the person "of <village>"; a
        # member of a focus family without any place gets [gedcom] home_place
        # (the archive's home village), if configured. A house number only if
        # it repeats (single ones are often a plot or a neighbour's number);
        # without repeats, the most frequent one.
        hc = Counter(x for x in (re.sub(r'\D', '', v) for v in A.get("house_no", [])) if x)
        houses = sorted((h for h, k in hc.items() if k >= 2), key=int) or [h for h, _ in hc.most_common(1)]
        pl = res.get(p) or ({home_place: []} if home_place and surname in focus else {})
        main = max(pl, key=lambda k: len(pl[k])) if pl else None
        for name in sorted(pl, key=lambda k: -len(pl[k])):
            ys = sorted(y for y in pl[name] if y)
            L.append("1 RESI")
            if ys:
                L.append(f"2 DATE {ys[0]}" if ys[0] == ys[-1] else f"2 DATE FROM {ys[0]} TO {ys[-1]}")
            L.append(f"2 PLAC {name}")
            if name in geo:
                la, lo = geo[name]
                L += ["3 MAP", f"4 LATI {'N' if la >= 0 else 'S'}{abs(la):.5f}",
                      f"4 LONG {'E' if lo >= 0 else 'W'}{abs(lo):.5f}"]
            if name == main and houses:
                L.append(f"2 ADDR {name}, house {', '.join(houses)}")
            if not pl[name]:
                L.append(f"2 NOTE Place not named in the documents; {name} is the archive's home place.")
        if not pl:
            for hn in houses:
                L += ["1 RESI", f"2 ADDR house {hn}"]
        for occ in list(dict.fromkeys(A.get("occupation", [])))[:3]:
            L.append(f"1 OCCU {_esc(occ)}")
        names = Counter(m[2] for m in ments.get(p, []))
        L.append("1 NOTE As written in the documents: "
                 + _esc("; ".join(f"{n} ×{k}" if k > 1 else n for n, k in names.most_common(12))))
        if P["first_year"]:
            L.append(f"2 CONT Document years: {P['first_year']}–{P['last_year']}")
        if p in inferred:
            L.append("2 CONT No surname in the documents — inferred from the family.")
        for m in ments.get(p, [])[:30]:
            L += [f"1 SOUR {sour[m[7]]}",
                  f"2 PAGE {pg.get(m[4], '')}{_esc(m[5] or m[4])}: {_esc(m[6] or m[2])[:200]}"]
            if ("lines", m[5]) in obje:
                L.append(f"2 OBJE {obje[('lines', m[5])][0]}")
            if site:
                L.append(f"2 NOTE Open the line in the archive: {site}#doc={m[4]}&line={m[5] or ''}")
        for f in famc.get(p, []):
            L.append(f"1 FAMC {f}")
        for f in fams_of.get(p, []):
            L.append(f"1 FAMS {f}")
    for k, kids in fams.items():
        L.append(f"0 {fam_id[k]} FAM")
        if k[0]:
            L.append(f"1 HUSB {indi[k[0]]}")
        if k[1]:
            L.append(f"1 WIFE {indi[k[1]]}")
        for c in sorted(kids):
            L.append(f"1 CHIL {indi[c]}")
    tr = {}
    for sid, text in conn.execute("SELECT sheet_id, text FROM sheet_translation WHERE status = 'ok'"):
        tr[sid] = text
    lang = cfg("archive", "target_language", "en")
    if known:               # the "Family testimony" source (family_known.py)
        L += family_known.source_record()
    for d, s in sour.items():
        _, folder, filename, year = docs[d]
        sheets = sheets_of.get(d, [])
        L += [f"0 {s} SOUR", f"1 TITL {_esc(filename)}", f"1 PUBL {_esc(folder)}"]
        L += _note(1, (f"Open the document in the archive (images, lines, text): "
                       f"{site}#doc={sheets[0] if sheets else d}\n" if site else "")
                   + f"Archive id: {d}")
        text = "\n\n".join(f"— sheet {i + 1} —\n{tr[x].strip()}" if len(sheets) > 1 else tr[x].strip()
                           for i, x in enumerate(sheets) if x in tr)
        if text:
            L += _note(1, f"Translation ({lang}; machine translation of the recognised text):\n" + text)
        if ("pdfs", d) in obje:
            L.append(f"1 OBJE {obje[('pdfs', d)][0]}")
        for x in sheets:
            if ("sheets", x) in obje:
                L.append(f"1 OBJE {obje[('sheets', x)][0]}")
    sheet_pos = {x: (doc, i) for doc, xs in sheets_of.items() for i, x in enumerate(xs)}
    for (kind, key), (oid, rel) in obje.items():
        if kind == "pdfs":
            L += [f"0 {oid} OBJE", f"1 FILE {rel}", "2 FORM pdf",
                  f"2 TITL {_esc('Original PDF — ' + docs[key][2])}"]
            continue
        if kind == "sheets":
            doc, i = sheet_pos.get(key, (None, 0))
            pages = pg.get(key, "").replace(" · ", "")
            title = f"{docs[doc][2] if doc in docs else key} — sheet {i + 1}" + (f" ({pages})" if pages else "")
        else:
            title = f"Line {key}"
        L += [f"0 {oid} OBJE", f"1 FILE {rel}", "2 FORM jpg", f"2 TITL {_esc(title)}"]
    L.append("0 TRLR")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return {"persons": len(keep), "families": len(fams), "sources": len(sour), "path": str(out)}
