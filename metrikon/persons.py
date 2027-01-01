"""Person mentions: a person with attributes and relations, not a field.

The flat fact schema (facts.py) yields "field — value" pairs: on a metrical
extract all the children are found, but whose birth date is whose is unknown,
and "father" is not attached to anyone. Identity resolution needs a person
mention: the name as written + role + dates/house number + relations to other
mentions in the same document ("syn Piotra", "żona Pawła").

The schema is a set of Pydantic models; the cloud model receives it as a JSON
schema for structured output, so broken JSON or fields outside the schema are
ruled out (broken JSON is exactly where small local models failed this task).
The hard rule stays: every name and every attribute must be on the page
(facts.ground_near — the line, its neighbours, hyphenation, table cells);
whatever is not found is dropped.
"""
from __future__ import annotations

import itertools
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from .facts import CLOUD_PREFIX, GROUND_MIN, NO_LINES, archive_context, ground_near, sheet_lines, text_hash

Role = Literal["payer", "owner", "seller", "buyer", "party", "plaintiff", "defendant",
               "witness", "neighbour", "heir", "deceased", "guardian", "ward",
               "addressee", "sender", "official", "notary", "priest", "child", "parent",
               "spouse", "godparent", "other"]
AttrKind = Literal["birth_date", "death_date", "marriage_date", "baptism_date", "age",
                   "house_no", "place", "occupation", "status", "amount", "date"]
Rel = Literal["father", "mother", "son", "daughter", "child", "husband", "wife", "widow_of",
              "widower_of", "brother", "sister", "grandson", "granddaughter", "heir_of",
              "guardian_of", "godparent_of", "other"]


class Attr(BaseModel):
    kind: AttrKind
    value: str = Field(description="exactly as written in the text")
    line: int = Field(description="number of the line where the value starts")


class Link(BaseModel):
    rel: Rel = Field(description="this person IS <rel> OF the target person")
    to: int = Field(description="id of the other person in this list")


class Person(BaseModel):
    id: int
    name: str = Field(description="full name exactly as written, in the case used in the text")
    line: int = Field(description="number of the line where the name starts")
    role: Role
    sex: Literal["m", "f", "?"]
    attrs: list[Attr] = []
    links: list[Link] = []


class Doc(BaseModel):
    persons: list[Person]


PROMPT = """This is the text of one document from {context}. It was read by
handwriting recognition, line by line; lines are numbered. Document type: {doc_type}.

List EVERY person named in the text (including officials, notaries, witnesses,
neighbours). For each person:
- name exactly as written (keep the grammatical case and spelling);
- the line where the name starts;
- role in this document;
- attributes that belong to THIS person (dates of birth/death/marriage, house
  number, place of residence, occupation, age), each exactly as written, with
  its line;
- links to other persons of this list, as written or unambiguous from the text.
  Examples in Polish (the same applies to any language): "Jan Nowak syn Piotra"
  -> Jan is "son" of Piotr (Piotr must be listed as a separate person);
  "żona Pawła" -> wife of Paweł; in metrical tables the children are listed
  under their father and mother.
Do not invent persons or values that are not in the text. A person mentioned only
as "syn Piotra" is still a person (Piotr).

Text:
{text}"""


def _schema() -> dict:
    s = Doc.model_json_schema()
    return s


def _model_name(model: str | None) -> str:
    """Cloud model for person extraction, without the "cloud:" prefix.

    Default: the [cloud] vision model, because the page image is sent along.
    """
    from . import cloud
    name = str(model or "")
    if name.startswith(CLOUD_PREFIX):
        name = name[len(CLOUD_PREFIX):]
    return name or cloud.model()


def page_jpeg(conn: sqlite3.Connection, sheet_id: str):
    """The page as a ~1600 px JPEG for a multimodal request (or None)."""
    import cv2
    from .db import DATA
    r = conn.execute("SELECT image_path FROM sheet_orientation WHERE sheet_id = ?",
                     (sheet_id,)).fetchone()
    im = cv2.imread(str(DATA / r[0])) if r else None
    if im is None:
        return None
    k = 1600 / max(im.shape[:2])
    if k < 1:
        im = cv2.resize(im, (int(im.shape[1] * k), int(im.shape[0] * k)))
    out = DATA / "lines" / "ctxpage" / (sheet_id.replace("/", "__") + ".jpg")
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), im, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return out


def extract(conn: sqlite3.Connection, sheet_id: str, doc_type: str, model: str,
            with_image: bool = True) -> dict:
    """Person mentions of one sheet, already checked for grounding.

    The page image is sent too, because in tables (metrical books, tax books)
    the cells are read as separate lines, and the text alone does not show
    whose date is whose: without the image, dates drifted to the neighbouring
    child.
    """
    from . import cloud
    lines = sheet_lines(conn, sheet_id)
    if not lines:
        return {"persons": [], "note": NO_LINES}
    text = "\n".join(f"{i}. {ln['text']}" for i, ln in enumerate(lines, 1))
    img = page_jpeg(conn, sheet_id) if with_image else None
    prompt = PROMPT.format(context=archive_context(), doc_type=doc_type, text=text)
    if img is not None:
        prompt = ("The image is the page itself: use it to see which value belongs to which "
                  "person (table rows and columns), but take the values from the numbered "
                  "text.\n\n" + prompt)
    raw = cloud.generate_structured(prompt, _model_name(model), _schema(), max_out=8192, image=img)
    if raw is None:
        return {"persons": [], "note": "model: refused"}
    try:
        doc = Doc.model_validate_json(raw)
    except Exception as exc:                 # a schema is no guarantee against a truncated answer
        return {"persons": [], "note": f"off-schema: {str(exc)[:80]}"}
    out, rej = [], {"name": 0, "attr": 0, "link": 0}
    kept = {}
    for p in doc.persons:
        if not (1 <= p.line <= len(lines)):
            rej["name"] += 1
            continue
        g, j = ground_near(p.name, lines, p.line - 1)
        if g < GROUND_MIN:
            rej["name"] += 1
            continue
        attrs = []
        for a in p.attrs:
            if not (1 <= a.line <= len(lines)):
                rej["attr"] += 1
                continue
            ga, ja = ground_near(a.value, lines, a.line - 1)
            if ga < GROUND_MIN:
                rej["attr"] += 1
                continue
            attrs.append({"kind": a.kind, "value": a.value.strip()[:200],
                          "line_id": lines[ja]["line_id"], "grounded": round(ga, 3)})
        kept[p.id] = len(out)
        out.append({"local": p.id, "name": p.name.strip()[:200], "role": p.role, "sex": p.sex,
                    "line_id": lines[j]["line_id"], "grounded": round(g, 3),
                    "text_hash": text_hash(lines[j]["text"]), "attrs": attrs,
                    "links": [(lk.rel, lk.to) for lk in p.links]})
    for o in out:
        good = [(r, t) for r, t in o["links"] if t in kept and t != o["local"]]
        rej["link"] += len(o["links"]) - len(good)
        o["links"] = good
    return {"persons": out, "rejected": rej, "note": None}


def _skeleton(name: str) -> str:
    """A name without what a second reading may change: case, punctuation, spelling variants."""
    from .identity import surname_key
    return surname_key(re.sub(r"[^\w\s]", "", name))


def _alone(mentions: list[tuple[int, dict]], key: Callable[[dict], tuple]) -> dict[tuple, int]:
    """{key: number of the mention} for the keys that only one mention has."""
    counts = Counter(key(m) for _, m in mentions)
    return {key(m): n for n, m in mentions if counts[key(m)] == 1}


def same_mentions(old: list[dict], new: list[dict], unique_texts: set[str]) -> dict[int, int]:
    """Which mentions of a new reading were there before: {index in ``new``: id in ``old``}.

    The same name on the same line, or, where the old line is gone, on the line with the same
    text (``unique_texts``: hashes of the texts that only one line of the sheet has). The role
    tells apart two of one name. Two that fit equally well get no id: people's decisions hang on
    it, and it must not pass to somebody else.
    """
    on_line = [m for m in old if m["line_id"]]
    moved = [m for m in old if not m["line_id"] and m["text_hash"] in unique_texts]
    found: dict[int, int] = {}
    for before, place in ((on_line, "line_id"), (moved, "text_hash")):
        for tie_break in (("role",), ()):
            def key(m: dict, place=place, tie_break=tie_break) -> tuple:
                return (m[place], _skeleton(m["name"]), *(m[t] for t in tie_break))
            was = _alone([(m["id"], m) for m in before if m["id"] not in found.values()], key)
            now = _alone([(i, m) for i, m in enumerate(new) if i not in found], key)
            found |= {now[k]: was[k] for k in was.keys() & now.keys()}
    return found


class SheetMentions:
    """Mentions of a sheet, replaced by a new reading without changing who an id means.

    What people decided refers to mentions by id: ``identity_override``, corrections, cards and
    the anchors of family testimony. A mention that is found again keeps its id and all of
    that. One that is not found although people decided about it stays as it is: a model that
    overlooked somebody must not undo a decision. The caller reports it.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def replace(self, sheet_id: str, doc_type: str, persons: list[dict],
                model: str) -> list[dict]:
        """Returns the mentions that stay although they were not found again."""
        old = [dict(r) for r in self.conn.execute(
            "SELECT id, name, role, sex, line_id, text_hash FROM person_mention"
            " WHERE sheet_id = ? ORDER BY id", (sheet_id,))]
        before = self._content(sheet_id)
        found = same_mentions(old, persons, self._unique_texts(sheet_id))
        referred, decided = self._references()
        lost = [m for m in old if m["id"] not in found.values()]
        kept = [m for m in lost if m["id"] in decided]
        self._delete("person_mention", "id", [m["id"] for m in lost if m["id"] not in decided])
        top = self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM person_mention").fetchone()[0]
        # SQLite gives the highest ids out again once they are free.
        unused = itertools.count(max(referred | {top} | {m["id"] for m in old}) + 1)
        ids = [found[i] if i in found else next(unused) for i in range(len(persons))]
        names = {m["id"]: (m["name"], m["sex"]) for m in old}
        self._delete("mention_name", "mention_id",              # to be normalised anew
                     [i for i, p in zip(ids, persons)
                      if i in names and names[i] != (p["name"], p["sex"])])
        for table in ("mention_attr", "mention_rel"):
            self._delete(table, "mention_id", list(found.values()))
        self._write(sheet_id, doc_type, dict(zip(ids, persons)), model)
        if self._content(sheet_id) != before:                   # the persons are stale now
            self.conn.execute("DELETE FROM person_link WHERE mention_id IN"
                              " (SELECT id FROM person_mention WHERE sheet_id = ?)", (sheet_id,))
        return kept

    def _write(self, sheet_id: str, doc_type: str, persons: dict[int, dict], model: str) -> None:
        for i, p in persons.items():
            self.conn.execute(
                "INSERT INTO person_mention (id, sheet_id, doc_type, local_id, name, role, sex,"
                " line_id, grounded, text_hash, model) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET doc_type = excluded.doc_type,"
                " local_id = excluded.local_id, name = excluded.name, role = excluded.role,"
                " sex = excluded.sex, line_id = excluded.line_id, grounded = excluded.grounded,"
                " text_hash = excluded.text_hash, model = excluded.model",
                (i, sheet_id, doc_type, p["local"], p["name"], p["role"], p["sex"],
                 p["line_id"], p["grounded"], p["text_hash"], model))
            self.conn.executemany(
                "INSERT INTO mention_attr (mention_id, kind, value, line_id, grounded)"
                " VALUES (?,?,?,?,?)",
                [(i, a["kind"], a["value"], a["line_id"], a["grounded"]) for a in p["attrs"]])
        of_local = {p["local"]: i for i, p in persons.items()}
        self.conn.executemany(
            "INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (?,?,?)",
            [(i, r, of_local[t]) for i, p in persons.items() for r, t in p["links"]])

    def _delete(self, table: str, column: str, ids: list[int]) -> None:
        self.conn.executemany(f"DELETE FROM {table} WHERE {column} = ?", [(i,) for i in ids])

    def _content(self, sheet_id: str) -> list[list[tuple]]:
        """What identity resolution builds the persons from."""
        return [[tuple(r) for r in self.conn.execute(
            f"SELECT {columns} FROM person_mention m {join} WHERE m.sheet_id = ? ORDER BY 1, 2, 3",
            (sheet_id,))] for columns, join in (
                ("m.id, m.name, m.role, m.sex", ""),
                ("a.mention_id, a.kind, a.value", "JOIN mention_attr a ON a.mention_id = m.id"),
                ("r.mention_id, r.rel, r.target_id", "JOIN mention_rel r ON r.mention_id = m.id"))]

    def _unique_texts(self, sheet_id: str) -> set[str]:
        texts = Counter(text_hash(ln["text"]) for ln in sheet_lines(self.conn, sheet_id))
        return {h for h, n in texts.items() if n == 1}

    def _references(self) -> tuple[set[int], set[int]]:
        """Mention ids that anything refers to, and those that people decided about."""
        from . import family_known, identity
        from .decisions import mention_cards
        identity._ensure_mention_surname(self.conn)
        decided = family_known.anchors(self.conn) | {i for (i,) in self.conn.execute(
            "SELECT mention_a FROM identity_override UNION SELECT mention_b FROM identity_override"
            " UNION SELECT mention_id FROM mention_surname UNION SELECT mention_id FROM mention_fix")}
        referred = set(decided)
        for card in mention_cards(self.conn):
            referred |= card.mentions
            if card.decided:
                decided |= card.mentions
        return referred, decided


def store(conn: sqlite3.Connection, sheet_id: str, doc_type: str, res: dict,
          model: str) -> list[dict]:
    """Write the reading of a sheet. Returns the mentions that stay although they were not found
    again, because people decided about them."""
    rej = res.get("rejected") or {}
    if res.get("note") not in (None, NO_LINES):
        # The model gave no usable answer: what an earlier run read stays.
        conn.execute("INSERT OR IGNORE INTO person_run (sheet_id, doc_type, note, model)"
                     " VALUES (?,?,?,?)", (sheet_id, doc_type, res["note"], model))
        conn.commit()
        return []
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")     # no decision may arrive between looking and writing
    kept = SheetMentions(conn).replace(sheet_id, doc_type, res["persons"], model)
    note = res.get("note")
    if kept:
        note = "not found again, kept: " + ", ".join(str(m["id"]) for m in kept)
    conn.execute(
        "INSERT OR REPLACE INTO person_run (sheet_id, doc_type, n_persons, n_rejected, note,"
        " model) VALUES (?,?,?,?,?,?)",
        (sheet_id, doc_type, len(res["persons"]), sum(rej.values()), note, model))
    conn.commit()
    return kept


SKIP_TYPES = {"map-sketch", "song", "prayer", "photo"}


def run(conn: sqlite3.Connection, model: str | None = None, limit: int | None = None,
        redo: bool = False, only: list[str] | None = None, progress=None,
        workers: int = 4) -> dict:
    """All sheets with text except types without persons; in parallel, writing here.

    model — a cloud model name (with or without the "cloud:" prefix); empty
    means the [cloud] vision model.
    """
    from concurrent.futures import ThreadPoolExecutor
    from . import cloud, db
    if not cloud.enabled():
        raise RuntimeError("person extraction needs a cloud vision model with structured"
                           " output: set [cloud] base_url and model")
    name = _model_name(model)
    tag = CLOUD_PREFIX + name
    done = set() if redo else {r[0] for r in conn.execute("SELECT sheet_id FROM person_run")}
    rows = conn.execute(
        "SELECT s.id, COALESCE(f.doc_type, 'unknown') FROM sheet s"
        " LEFT JOIN sheet_class_final f ON f.sheet_id = s.id ORDER BY s.id").fetchall()
    todo = [(sid, dt) for sid, dt in rows if dt not in SKIP_TYPES and sid not in done
            and (not only or sid in only)]
    if limit:
        todo = todo[:limit]
    st = {"sheets": 0, "persons": 0, "rejected": 0, "failed": 0, "kept": []}

    def one(item):
        sid, dt = item
        return sid, dt, extract(db.connect(), sid, dt, name)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (sid, dt, res) in enumerate(ex.map(one, todo), 1):
            st["kept"] += [(m["id"], m["name"], sid) for m in store(conn, sid, dt, res, tag)]
            st["persons"] += len(res["persons"])
            st["rejected"] += sum((res.get("rejected") or {}).values())
            st["failed"] += bool(res.get("note")) and res["note"] != NO_LINES
            st["sheets"] += 1
            if progress and i % 10 == 0:
                progress(f"{i}/{len(todo)} sheets, mentions {st['persons']},"
                         f" rejected {st['rejected']}, failures {st['failed']}")
    return st
