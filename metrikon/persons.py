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

import sqlite3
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


def store(conn: sqlite3.Connection, sheet_id: str, doc_type: str, res: dict, model: str) -> int:
    conn.execute("DELETE FROM person_mention WHERE sheet_id = ?", (sheet_id,))
    ids = {}
    for p in res["persons"]:
        cur = conn.execute(
            "INSERT INTO person_mention (sheet_id, doc_type, local_id, name, role, sex,"
            " line_id, grounded, text_hash, model) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (sheet_id, doc_type, p["local"], p["name"], p["role"], p["sex"], p["line_id"],
             p["grounded"], p["text_hash"], model))
        ids[p["local"]] = cur.lastrowid
        conn.executemany(
            "INSERT INTO mention_attr (mention_id, kind, value, line_id, grounded)"
            " VALUES (?,?,?,?,?)",
            [(cur.lastrowid, a["kind"], a["value"], a["line_id"], a["grounded"])
             for a in p["attrs"]])
    for p in res["persons"]:
        conn.executemany(
            "INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (?,?,?)",
            [(ids[p["local"]], r, ids[t]) for r, t in p["links"]])
    rej = res.get("rejected") or {}
    conn.execute(
        "INSERT OR REPLACE INTO person_run (sheet_id, doc_type, n_persons, n_rejected, note,"
        " model) VALUES (?,?,?,?,?,?)",
        (sheet_id, doc_type, len(res["persons"]), sum(rej.values()), res.get("note"), model))
    conn.commit()
    return len(res["persons"])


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
    st = {"sheets": 0, "persons": 0, "rejected": 0, "failed": 0}

    def one(item):
        sid, dt = item
        return sid, dt, extract(db.connect(), sid, dt, name)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (sid, dt, res) in enumerate(ex.map(one, todo), 1):
            st["persons"] += store(conn, sid, dt, res, tag)
            st["rejected"] += sum((res.get("rejected") or {}).values())
            st["failed"] += bool(res.get("note")) and res["note"] != NO_LINES
            st["sheets"] += 1
            if progress and i % 10 == 0:
                progress(f"{i}/{len(todo)} sheets, mentions {st['persons']},"
                         f" rejected {st['rejected']}, failures {st['failed']}")
    return st
