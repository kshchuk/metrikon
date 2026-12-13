"""Archive research plan: gaps in the genealogy and where to look for them.

For every person of the family (up to ``[gaps] max_steps`` family links from
the root person, default 3): what the archive's documents tell, what is
missing, and where to look for it with a range of years. The ranges come from
the documents themselves: a person is ALIVE in the years they pay, sell,
testify; NOT ALIVE from the first document that calls them deceased; born
before their children and before their first role that needs a grown-up.

Where to look comes from ``[gaps] archives`` in metrikon.toml: a list of
``{name, covers, years, note}`` (covers: birth, death, marriage, property, or
any). Nothing about any particular region is built in; inventory and file
numbers must be checked in the archives' finding aids, so none are invented
here.

Contradictions (a person called deceased earlier than they still act in a
document) go into a separate section at the top: either a matching error or a
namesake, and exactly that is worth checking first.

    metrikon gaps [--out FILE] [--root "Given Surname [birth year]"] [--max-steps N]

PRIVACY: the plan lists real, possibly living people. It is written under
``data/export/`` (git-ignored); keep it private.
"""
from __future__ import annotations

import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from .books import labels
from .config import DATA, cfg

DEFAULT_OUT = DATA / "export" / "research-plan.md"

# Roles that show the person alive in the year of the document.
ALIVE_ROLES = {"payer", "owner", "seller", "buyer", "party", "plaintiff", "defendant",
               "witness", "neighbour", "heir", "guardian", "addressee", "sender", "spouse"}
# Proof that the person is alive only when they ACT themselves. A payer in a
# tax book, an owner in a land register, a neighbour across a plot boundary, a
# "party" in an inheritance case: that is often the name of someone already
# dead (registers keep the name of the late owner for years). Only acting
# roles make a contradiction with "deceased".
ACTS_ROLES = {"seller", "buyer", "plaintiff", "defendant", "witness", "heir", "guardian",
              "sender", "spouse"}
# Rules of thumb for the year ranges.
ADULT_AGE = 18          # first role that needs a grown-up -> born at least this much earlier
PARENT_MIN_AGE = 16     # a parent is at least this much older than the child
MAX_AGE = 70            # earliest birth = first year alive - MAX_AGE
BIRTH_SPAN = 40         # without any year alive: earliest birth = latest - BIRTH_SPAN
DEATH_SPAN = 45         # latest death = last year alive + DEATH_SPAN
LIFE_SPAN = 100         # latest death = birth + LIFE_SPAN, when only the birth is known
KINDS = ("birth", "death", "marriage", "property")


def _rels():
    from .gedcom import CHILD_RELS, PARENT_RELS, SPOUSE_RELS
    return PARENT_RELS, CHILD_RELS, SPOUSE_RELS


def _years(v) -> tuple[int | None, int | None]:
    """'1784-1939', '1784–1939', [1784, 1939], {from, to}, '-1939', 1850."""
    if v is None or v == "":
        return None, None
    if isinstance(v, dict):
        return v.get("from"), v.get("to")
    if isinstance(v, (list, tuple)):
        return (v[0] if v else None), (v[1] if len(v) > 1 else None)
    if isinstance(v, int):
        return v, v
    m = re.match(r"\s*(\d{3,4})?\s*[-–—]\s*(\d{3,4})?\s*$", str(v))
    if m:
        return (int(m.group(1)) if m.group(1) else None), (int(m.group(2)) if m.group(2) else None)
    m = re.match(r"\s*(\d{3,4})\s*$", str(v))
    return (int(m.group(1)), int(m.group(1))) if m else (None, None)


def archives(raw=None) -> list[dict]:
    """[gaps] archives normalised: [{name, covers: set, from, to, note}]."""
    raw = cfg("gaps", "archives", []) if raw is None else raw
    out = []
    for a in raw or []:
        a = {"name": a} if isinstance(a, str) else dict(a)
        covers = a.get("covers") or []
        if isinstance(covers, str):
            covers = covers.split(",")
        lo, hi = _years(a.get("years"))
        out.append({"name": str(a.get("name") or "?"),
                    "covers": {str(c).strip().lower() for c in covers if str(c).strip()},
                    "from": lo, "to": hi, "note": str(a.get("note") or "")})
    return out


def where(kind: str, lo: int | None, hi: int | None, arch: list[dict], t: dict) -> str:
    """Archives that cover ``kind`` and overlap the years lo..hi (unknown = any)."""
    hits = []
    for a in arch:
        if a["covers"] and kind not in a["covers"] and "any" not in a["covers"]:
            continue
        if hi is not None and a["from"] is not None and hi < a["from"]:
            continue
        if lo is not None and a["to"] is not None and lo > a["to"]:
            continue
        extra = ", ".join(x for x in (
            f"{a['from'] or ''}–{a['to'] or ''}" if a["from"] or a["to"] else "", a["note"]) if x)
        hits.append(a["name"] + (f" ({extra})" if extra else ""))
    return "; ".join(hits) or t["no_archive"]


def _person_of(conn: sqlite3.Connection) -> dict[int, int]:
    return dict(conn.execute("SELECT mention_id, person_id FROM person_link"))


def graph(conn: sqlite3.Connection) -> tuple[dict, dict]:
    """(neighbours by parent/child/spouse links, children of each person)."""
    PARENT, CHILD, SPOUSE = _rels()
    pid = _person_of(conn)
    nb: dict[int, set[int]] = defaultdict(set)
    kids: dict[int, set[int]] = defaultdict(set)
    for a, rel, b in conn.execute("SELECT mention_id, rel, target_id FROM mention_rel"):
        x, y = pid.get(a), pid.get(b)
        if not x or not y or x == y:
            continue
        if rel in PARENT | CHILD | SPOUSE:
            nb[x].add(y)
            nb[y].add(x)
        if rel in PARENT:
            kids[y].add(x)
        elif rel in CHILD:
            kids[x].add(y)
    return nb, kids


def family(nb: dict, root: int, depth: int) -> dict[int, int]:
    """Persons up to ``depth`` links from root: {person: distance}."""
    seen = {root: 0}
    frontier = [root]
    for d in range(1, depth + 1):
        nxt = []
        for p in frontier:
            for q in nb.get(p, ()):
                if q not in seen:
                    seen[q] = d
                    nxt.append(q)
        frontier = nxt
    return seen


def root_spec() -> str:
    """[gaps] root, else the home person of the tree ("Given Surname [birth year]")."""
    for sec in ("gaps", "archive", "gedcom"):
        key = "root" if sec == "gaps" else "home_person"
        v = str(cfg(sec, key, "") or "").strip()
        if v:
            return v
    return ""


def resolve_root(conn: sqlite3.Connection, spec: str | None = None) -> int | None:
    """The root person: by "Given Surname [birth year]", else the most mentioned
    person among [archive] focus_surnames; None if neither gives anyone."""
    from .identity import given_key
    words = (root_spec() if spec is None else spec).split()
    rows = [dict(r) for r in conn.execute(
        "SELECT id, given, surname, birth_year, n_mentions FROM person"
        " WHERE given IS NOT NULL AND given <> ''")]
    if words:
        year = int(words[-1]) if words[-1].isdigit() else None
        names = words[:-1] if year else words
        g = given_key(names[0]) if names else None
        sur = " ".join(names[1:]).casefold()
        cands = [r for r in rows if r["given"] == g
                 and (not sur or (r["surname"] or "").casefold() == sur)
                 and (year is None or r["birth_year"] == year)]
    else:
        focus = {str(s).casefold() for s in (cfg("archive", "focus_surnames", []) or []) if s}
        cands = [r for r in rows if focus and (r["surname"] or "").casefold() in focus]
    best = max(cands, key=lambda r: r["n_mentions"] or 0, default=None)
    return best["id"] if best else None


def plan(conn: sqlite3.Connection, out: Path | None = None, root: int | str | None = None,
         depth: int | None = None, arch: list | None = None, lang: str | None = None,
         alive_roles: set | None = None, acts_roles: set | None = None) -> dict:
    """Write the research plan (Markdown) and return it as data:
    {persons, with_tasks, conflicts, path, root, rows: [...], conflict_list: [...]}."""
    from .docyear import _ensure as ensure_document_year
    from .gedcom import gdate
    from .identity import _year
    t = labels.table(lang)
    out = Path(out) if out else DEFAULT_OUT
    depth = int(depth if depth is not None else cfg("gaps", "max_steps", 3))
    arch = archives(arch)
    alive_roles = set(alive_roles or cfg("gaps", "alive_roles", None) or ALIVE_ROLES)
    acts_roles = set(acts_roles or cfg("gaps", "acts_roles", None) or ACTS_ROLES)
    root_id = root if isinstance(root, int) else resolve_root(conn, root)
    if root_id is None:
        raise LookupError("no root person for the research plan: set [gaps] root (or "
                          "[gedcom] home_person) to 'Given Surname [birth year]', or "
                          "[archive] focus_surnames")
    ensure_document_year(conn)
    nb, kids = graph(conn)
    fam = family(nb, root_id, depth)
    P = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM person")}
    info: dict[int, dict] = defaultdict(lambda: {"alive": [], "dead": [], "acts": [],
                                                 "attrs": defaultdict(list),
                                                 "docs": set(), "names": set()})
    # The year of a document: from its name, else an exact year found for it
    # (document_year with precision 'year'; a decade is too coarse for ranges).
    for pers, role, name, doc, y in conn.execute(
            "SELECT l.person_id, pm.role, pm.name, d.id,"
            "       COALESCE(d.year_hint, CASE WHEN dy.precision = 'year' THEN dy.year END)"
            "  FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
            "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
            "  LEFT JOIN document_year dy ON dy.document_id = d.id"):
        if pers not in fam:
            continue
        inf = info[pers]
        inf["docs"].add(doc)
        inf["names"].add(" ".join(name.split()))
        if y:
            if role == "deceased":
                inf["dead"].append(y)
            elif role in alive_roles:
                inf["alive"].append(y)
            if role in acts_roles:
                inf["acts"].append(y)
    for pers, kind, value in conn.execute(
            "SELECT l.person_id, a.kind, a.value FROM mention_attr a JOIN person_link l"
            " ON l.mention_id = a.mention_id"):
        if pers in fam:
            info[pers]["attrs"][kind].append(value)
    home = str(cfg("gedcom", "home_place", "") or "")
    place = f" ({home})" if home else ""

    def first(vals):
        return next((d for d in (gdate(v) for v in vals) if d), None)

    rows, conflicts = [], []
    for p, dist in sorted(fam.items(), key=lambda x: (x[1], -(P.get(x[0], {}).get("n_mentions")
                                                               or 0))):
        pp, inf = P.get(p), info[p]
        if not pp or not pp["given"]:
            continue
        name = f"{pp['given'].capitalize()} {pp['surname'] or ''}".strip()
        A = inf["attrs"]
        birth = first(A.get("birth_date", [])) or (str(pp["birth_year"]) if pp["birth_year"]
                                                   else None)
        death = first(A.get("death_date", []))
        marr = first(A.get("marriage_date", []))
        alive_from, alive_to = (min(inf["alive"]), max(inf["alive"])) if inf["alive"] else (None,
                                                                                            None)
        dead_by = min(inf["dead"]) if inf["dead"] else None
        acts_to = max(inf["acts"]) if inf["acts"] else None
        kid_births = [P[k]["birth_year"] for k in kids.get(p, ()) if P.get(k, {}).get("birth_year")]
        houses = sorted({re.sub(r"\D", "", v) for v in A.get("house_no", [])} - {""}, key=int)
        known = [t["known_birth"].format(d=birth) if birth else None,
                 t["known_death"].format(d=death) if death else None,
                 t["known_marriage"].format(d=marr) if marr else None,
                 t["known_active"].format(a=alive_from, b=alive_to) if alive_from else None,
                 t["known_dead_by"].format(y=dead_by) if dead_by else None,
                 t["known_house"].format(h=", ".join(houses)) if houses else None,
                 t["known_docs"].format(n=len(inf["docs"]))]
        contradictory = bool(dead_by and acts_to and dead_by < acts_to)
        if contradictory:
            conflicts.append(t["conflict"].format(name=name, dead=dead_by, acts=acts_to))
        todo = []
        if not birth:
            his = ([alive_from - ADULT_AGE] if alive_from else []) \
                + [b - PARENT_MIN_AGE for b in kid_births]
            hi = min(his) if his else None
            lo = (alive_from - MAX_AGE) if alive_from else (hi - BIRTH_SPAN if hi else None)
            rng = f"{lo}–{hi}" if lo and hi else t["range_unknown"]
            todo.append({"kind": "birth", "from": lo, "to": hi, "text": t["todo_birth"].format(
                place=place, rng=rng, where=where("birth", lo, hi, arch, t))})
        if not death:
            by = _year(birth) if birth else None
            lo, span = (alive_to, DEATH_SPAN) if alive_to else (by, LIFE_SPAN)
            if dead_by and lo and lo > dead_by and not contradictory:
                # Only weak "alive" roles after the death (a name kept in a
                # register): the range starts from what is before the death.
                lo = max((y for y in inf["alive"] if y <= dead_by), default=by)
            hi = dead_by or (lo + span if lo else None)
            if contradictory:
                rng = t["range_contradictory"]
            else:
                rng = f"{lo}–{hi}" if lo and hi else t["range_unknown"]
            todo.append({"kind": "death", "from": lo, "to": hi, "text": t["todo_death"].format(
                place=place, rng=rng, where=where("death", lo, hi, arch, t))})
        if not marr and (kids.get(p) or A.get("status")):
            first_kid = min(kid_births) if kid_births else None
            todo.append({"kind": "marriage", "from": None, "to": first_kid,
                         "text": t["todo_marriage"].format(
                             place=place,
                             before=t["before_year"].format(y=first_kid) if first_kid else "",
                             where=where("marriage", None, first_kid, arch, t))})
        if houses:
            todo.append({"kind": "property", "from": alive_from, "to": alive_to,
                         "text": t["todo_property"].format(
                             houses=", ".join(houses),
                             where=where("property", alive_from, alive_to, arch, t))})
        rows.append({"person_id": p, "name": name, "distance": dist,
                     "known": [k for k in known if k], "todo": todo,
                     "names": sorted(inf["names"])[:6]})

    rp = P[root_id]
    root_name = (f"{(rp['given'] or '').capitalize()} {rp['surname'] or ''}".strip()
                 + (f" ({rp['birth_year']})" if rp["birth_year"] else ""))
    L = [f"# {t['plan_title']}", "", t["plan_intro"].format(root=root_name), ""]
    if conflicts:
        L += [f"## {t['check_first']}", ""] + [f"- {c}" for c in conflicts] + [""]
    L += [f"## {t['plan_persons']}", ""]
    for r in rows:
        if not r["todo"]:
            continue
        L += [f"### {r['name']}  ·  {t['distance'].format(n=r['distance'])}", "",
              f"- **{t['k_known']}:** {'; '.join(r['known'])}",
              f"- **{t['k_written']}:** {'; '.join(r['names'])}"]
        L += [f"- **{t['k_search']}:** {x['text']}" for x in r["todo"]] + [""]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L), encoding="utf-8")
    return {"persons": len(rows), "with_tasks": sum(1 for r in rows if r["todo"]),
            "conflicts": len(conflicts), "path": str(out), "root": root_name,
            "rows": rows, "conflict_list": conflicts}


# ---------- CLI ----------

def add_arguments(p) -> None:
    """`metrikon gaps`: the archive research plan from the gaps in the genealogy."""
    p.add_argument("--out", help="file; default data/export/research-plan.md")
    p.add_argument("--root", help="root person 'Given Surname [birth year]'"
                                  " (default [gaps] root or [gedcom] home_person)")
    p.add_argument("--max-steps", type=int,
                   help="family links from the root (default [gaps] max_steps = 3)")


def cmd_gaps(args) -> int:
    from . import db
    try:
        st = plan(db.init(), Path(args.out) if args.out else None, root=args.root,
                  depth=args.max_steps)
    except LookupError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"family members {st['persons']}, with tasks {st['with_tasks']},"
          f" contradictions {st['conflicts']} -> {st['path']}")
    if not archives():
        print("no [gaps] archives configured: the plan says what to look for, not where")
    return 0
