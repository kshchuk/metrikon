"""People known from family testimony, not from documents.

Relatives that no document names (a grandmother's second husband, a child who
died young, a cousin who emigrated) exist only in what the family remembers.
They are not among the mentions, so identity resolution never sees them. They
live in their own tables, filled by people (``metrikon known ...``):

- ``known_person``: name, other names, sex, birth and death as GEDCOM dates;
- ``known_link``: a link to another such person or to a person from the
  documents. A documented person is addressed by ANCHORS (mention ids), never
  by ``person.id``: person numbers change with every identity run, mentions do
  not. The first anchor that is still linked to a person wins;
- ``known_spouse``: a couple of two documented persons by the family's word.
  Without it, a second wife named in a single letter is dropped by the filter
  in ``gedcom.export`` that keeps a spouse link only if it is not lost against
  the main one.

``gedcom.export`` adds these people to the tree with the source "Family
testimony" (see :func:`merge`, :func:`indi_lines`, :func:`source_record`).
Their links weigh more than documentary ones: where documents contradict the
family's knowledge, the family's knowledge wins. With empty tables the export
does not change at all.

Privacy: these tables describe real, possibly living people. They live in the
archive database under ``data/`` and must not be published without the
consent of the family.
"""
from __future__ import annotations

import json
import sqlite3
import sys

# GEDCOM ids of people from testimony: far above person.id so they never collide.
KNOWN_BASE = 10_000_000
SOURCE_XREF = "@SKNOWN@"
SOURCE_TITLE = "Family testimony"
RELS = ("spouse", "child", "parent")
# How much a testimony link weighs against document links in gedcom.export
# (parents are ranked by the number of documents that name them).
WEIGHT = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS known_person (
    id         INTEGER PRIMARY KEY,
    given      TEXT NOT NULL, surname TEXT NOT NULL DEFAULT '',
    sex        TEXT,                       -- m | f
    birth      TEXT, death TEXT,           -- GEDCOM DATE: '1931', 'ABT 1950', '12 MAR 1931'
    aka        TEXT NOT NULL DEFAULT '[]', -- JSON [[given, surname], ...]: other names
    note       TEXT, reviewer TEXT,
    decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS known_link (
    known_id       INTEGER NOT NULL REFERENCES known_person(id) ON DELETE CASCADE,
    rel            TEXT NOT NULL,          -- this person IS <rel> OF the target:
                                           -- spouse | child | parent
    target_known   INTEGER REFERENCES known_person(id) ON DELETE CASCADE,
    target_anchors TEXT,                   -- JSON [mention_id, ...]: the first one in person_link
    reviewer       TEXT,
    PRIMARY KEY (known_id, rel, target_known, target_anchors)
);
-- Spouses among documented persons by the family's word (bypasses the spouse
-- strength filter of gedcom.export).
CREATE TABLE IF NOT EXISTS known_spouse (
    anchors_a TEXT NOT NULL,               -- JSON [mention_id, ...]
    anchors_b TEXT NOT NULL,
    reviewer  TEXT,
    PRIMARY KEY (anchors_a, anchors_b)
);
"""
TABLES = ("known_person", "known_link", "known_spouse")


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _have(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN (?,?,?)", TABLES)}


def add(conn: sqlite3.Connection, given: str, surname: str = "", sex: str | None = None,
        birth: str | None = None, death: str | None = None, aka=(), note: str | None = None,
        reviewer: str | None = None) -> int:
    """Add a person (or return the id of the same given + surname + birth)."""
    ensure_schema(conn)
    if sex not in (None, "m", "f"):
        raise ValueError("sex must be 'm', 'f' or empty")
    row = conn.execute("SELECT id FROM known_person WHERE given = ? AND surname = ?"
                       " AND COALESCE(birth, '') = ?", (given, surname, birth or "")).fetchone()
    if row:
        return row[0]
    return conn.execute(
        "INSERT INTO known_person (given, surname, sex, birth, death, aka, note, reviewer)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (given, surname, sex, birth, death,
         json.dumps([list(a) for a in aka], ensure_ascii=False), note, reviewer)).lastrowid


def link(conn: sqlite3.Connection, known_id: int, rel: str, target_known: int | None = None,
         anchors: list[int] | None = None, reviewer: str | None = None) -> None:
    """known_id IS <rel> OF the target (another known person or anchored mentions)."""
    ensure_schema(conn)
    if rel not in RELS:
        raise ValueError(f"rel must be one of {', '.join(RELS)}")
    if (target_known is None) == (not anchors):
        raise ValueError("give exactly one target: another known person or mention anchors")
    ta = json.dumps(list(anchors)) if anchors else None
    # NULLs never collide in a primary key, so duplicates are checked by hand.
    if conn.execute("SELECT 1 FROM known_link WHERE known_id = ? AND rel = ?"
                    " AND target_known IS ? AND target_anchors IS ?",
                    (known_id, rel, target_known, ta)).fetchone():
        return
    conn.execute("INSERT INTO known_link (known_id, rel, target_known, target_anchors, reviewer)"
                 " VALUES (?,?,?,?,?)", (known_id, rel, target_known, ta, reviewer))


def add_spouses(conn: sqlite3.Connection, anchors_a: list[int], anchors_b: list[int],
                reviewer: str | None = None) -> None:
    ensure_schema(conn)
    conn.execute("INSERT OR IGNORE INTO known_spouse (anchors_a, anchors_b, reviewer)"
                 " VALUES (?,?,?)", (json.dumps(list(anchors_a)), json.dumps(list(anchors_b)),
                                     reviewer))


def anchors(conn: sqlite3.Connection) -> set[int]:
    """Every mention that testimony refers to."""
    have = _have(conn)
    sql = {"known_link": "SELECT target_anchors FROM known_link WHERE target_anchors IS NOT NULL",
           "known_spouse": "SELECT anchors_a FROM known_spouse UNION ALL"
                           " SELECT anchors_b FROM known_spouse"}
    return {m for table, query in sql.items() if table in have
            for (ids,) in conn.execute(query) for m in json.loads(ids)}


def _person_of(conn: sqlite3.Connection) -> dict[int, int]:
    try:
        return dict(conn.execute("SELECT mention_id, person_id FROM person_link"))
    except sqlite3.OperationalError:
        return {}


def load(conn: sqlite3.Connection) -> tuple[list[dict], list[tuple]]:
    """People and links. A documented target resolves to the current person.id
    (None: none of its anchors is linked any more). Read-only: without the
    tables, nothing."""
    have = _have(conn)
    if "known_person" not in have:
        return [], []
    pid = _person_of(conn)
    people = [dict(zip(("id", "given", "surname", "sex", "birth", "death", "aka", "note"), r))
              for r in conn.execute("SELECT id, given, surname, sex, birth, death, aka, note"
                                    " FROM known_person ORDER BY id")]
    for p in people:
        p["aka"] = json.loads(p["aka"] or "[]")
    links = []
    if "known_link" in have:
        for k, rel, tk, ta in conn.execute(
                "SELECT known_id, rel, target_known, target_anchors FROM known_link"):
            if tk is not None:
                links.append((k, rel, ("known", tk)))
            else:
                target = next((pid[m] for m in json.loads(ta or "[]") if m in pid), None)
                links.append((k, rel, ("person", target) if target else None))
    return people, links


def spouses(conn: sqlite3.Connection) -> list[tuple[int, int]]:
    """Couples (person.id, person.id) by the family's word."""
    if "known_spouse" not in _have(conn):
        return []
    pid = _person_of(conn)
    out = []
    for a, b in conn.execute("SELECT anchors_a, anchors_b FROM known_spouse"):
        x = next((pid[m] for m in json.loads(a) if m in pid), None)
        y = next((pid[m] for m in json.loads(b) if m in pid), None)
        if x and y and x != y:
            out.append((x, y))
    return out


def gid(known_id: int) -> int:
    """The person number of a known person in the GEDCOM file (I<number>)."""
    return KNOWN_BASE + known_id


def merge(conn: sqlite3.Connection, persons: dict, parents: dict, spouses_: dict) -> dict:
    """Used by gedcom.export: add known people to ``persons`` and their links to
    ``parents`` (child -> Counter of parents) and ``spouses_`` (person -> set).
    Returns {person number: known person}; {} (and nothing changed) when the
    tables are absent or empty."""
    from .identity import _year, given_key
    people, links = load(conn)
    pairs = spouses(conn)
    known: dict[int, dict] = {}
    for kp in people:
        k = gid(kp["id"])
        known[k] = kp
        persons[k] = {"id": k, "given": given_key(kp["given"]) or (kp["given"] or "").lower(),
                      "surname": kp["surname"], "sex": kp["sex"], "father_given": None,
                      "n_mentions": 0, "first_year": None, "last_year": None,
                      "birth_year": _year(kp["birth"]) if kp["birth"] else None}
    for a, b in pairs:
        spouses_[a].add(b)
        spouses_[b].add(a)
    for kid, rel, target in links:
        if target is None:
            continue
        a = gid(kid)
        b = gid(target[1]) if target[0] == "known" else target[1]
        if b not in persons:
            continue
        if rel == "spouse":
            spouses_[a].add(b)
            spouses_[b].add(a)
        elif rel == "child":
            parents[a][b] += WEIGHT
        elif rel == "parent":
            parents[b][a] += WEIGHT
    return known


def indi_lines(kp: dict) -> list[str]:
    """GEDCOM lines of a known person after NAME and SEX (gedcom.export adds FAMC/FAMS)."""
    from .gedcom import _esc, _note
    L: list[str] = []
    for g, s in kp.get("aka") or []:
        L += [f"1 NAME {_esc(g)} /{_esc(s)}/", "2 TYPE aka"]
    for tag, d in (("BIRT", kp.get("birth")), ("DEAT", kp.get("death"))):
        if d:
            L += [f"1 {tag}", f"2 DATE {_esc(d)}"]
    note = ((kp.get("note") or "").strip() + "\n" if kp.get("note") else "") \
        + "Known from family testimony; not named in the archive's documents."
    L += _note(1, note)
    L += [f"1 SOUR {SOURCE_XREF}", "2 PAGE Family testimony"]
    return L


def source_record() -> list[str]:
    return [f"0 {SOURCE_XREF} SOUR", f"1 TITL {SOURCE_TITLE}", "1 AUTH The family",
            "1 NOTE People and links known from the family, not from the archive's documents."]


# ---------- CLI ----------

def _ids(text: str | None) -> list[int]:
    return [int(x) for x in (text or "").replace(" ", "").split(",") if x]


def add_arguments(p) -> None:
    """`metrikon known ...`: record people and links known from family testimony."""
    sub = p.add_subparsers(dest="known_cmd", required=True, metavar="ACTION")
    a = sub.add_parser("add", help="add a person known from the family")
    a.add_argument("given")
    a.add_argument("surname", nargs="?", default="")
    a.add_argument("--sex", choices=("m", "f"))
    a.add_argument("--birth", help="GEDCOM date: 1931, 'ABT 1950', '12 MAR 1931'")
    a.add_argument("--death", help="GEDCOM date")
    a.add_argument("--aka", action="append", default=[],
                   help="another name, 'Given Surname' (repeatable)")
    a.add_argument("--note", help="what the family says (goes into the tree)")
    a.add_argument("--reviewer", help="who recorded it")
    lk = sub.add_parser("link", help="link a known person: ID is <rel> of the target")
    lk.add_argument("id", type=int)
    lk.add_argument("rel", choices=RELS)
    g = lk.add_mutually_exclusive_group(required=True)
    g.add_argument("--known", type=int, help="target: another known person")
    g.add_argument("--mentions", help="target: documented person by mention ids, '12,34'")
    lk.add_argument("--reviewer")
    sp = sub.add_parser("spouses", help="two documented persons are a couple (family's word)")
    sp.add_argument("--a", required=True, help="mention ids of the first person, '12,34'")
    sp.add_argument("--b", required=True, help="mention ids of the second person")
    sp.add_argument("--reviewer")
    sub.add_parser("list", help="list known people and links")
    rm = sub.add_parser("remove", help="remove a known person and their links")
    rm.add_argument("id", type=int)


def cmd_known(args) -> int:
    from . import db
    conn = db.init()
    ensure_schema(conn)
    act = args.known_cmd
    if act == "add":
        aka = [tuple((x.split(None, 1) + [""])[:2]) for x in args.aka]
        i = add(conn, args.given, args.surname, args.sex, args.birth, args.death, aka,
                args.note, args.reviewer)
        conn.commit()
        print(f"known person {i}: {args.given} {args.surname}".rstrip())
    elif act == "link":
        anchors = _ids(args.mentions)
        if args.mentions is not None and not anchors:
            print("--mentions needs mention ids", file=sys.stderr)
            return 2
        link(conn, args.id, args.rel, args.known, anchors or None, args.reviewer)
        conn.commit()
        print(f"linked: {args.id} is {args.rel} of "
              + (f"known {args.known}" if args.known else f"mentions {anchors}"))
    elif act == "spouses":
        add_spouses(conn, _ids(args.a), _ids(args.b), args.reviewer)
        conn.commit()
        print("recorded")
    elif act == "remove":
        n = conn.execute("DELETE FROM known_person WHERE id = ?", (args.id,)).rowcount
        conn.commit()
        print(f"removed {n}")
    else:
        people, links = load(conn)
        names = {p["id"]: f"{p['given']} {p['surname']}".strip() for p in people}
        for p in people:
            life = " – ".join(x for x in (p["birth"], p["death"]) if x)
            print(f"{p['id']:>4}  {names[p['id']]}" + (f"  ({life})" if life else ""))
        for k, rel, target in links:
            t = ("unresolved anchors" if target is None else
                 names.get(target[1], "?") if target[0] == "known" else f"person {target[1]}")
            print(f"      {names.get(k, k)} is {rel} of {t}")
        print(f"people {len(people)}, links {len(links)}, couples {len(spouses(conn))}")
    return 0
