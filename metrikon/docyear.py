"""The year of a document when its file name does not have one.

Where the year for person matching comes from (identity.features → doc_year):
the file name (document.year_hint) → document_year (a person or the text) →
a date from the sheet's facts. In our checks, where the file name has a year
it agrees with the date in the text; disagreements are references to older
events, laws or birth dates. Documents left without a year are usually
letters, sketches and receipts: often only the family knows when they are
from, so they become cards for people.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .config import cfg

YEAR_MIN = int(cfg("archive", "year_min"))
YEAR_MAX = int(cfg("archive", "year_max"))
DECADES = list(range(YEAR_MIN // 10 * 10, YEAR_MAX, 10))


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS document_year ("
                 " document_id TEXT PRIMARY KEY REFERENCES document(id) ON DELETE CASCADE,"
                 " year INTEGER NOT NULL, precision TEXT NOT NULL,"   # year|decade
                 " source TEXT NOT NULL, note TEXT,"
                 " decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")


def years(conn: sqlite3.Connection) -> dict[str, int]:
    _ensure(conn)
    return dict(conn.execute("SELECT document_id, year FROM document_year"))


# Month stems: Polish, German, Ukrainian.
MONTHS = (r"stycz|lut|marc|marz|kwie|maj|czerw|lip|sierp|wrze|pa[źz]dz|listop|grud|jän|jan|feb|"
          r"märz|apr|mai|jun|jul|aug|sep|okt|nov|dez|січ|лют|берез|квіт|трав|черв|лип|серп|"
          r"верес|жовт|листоп|груд")
# "Marca 842.", "dnia 3/5 872", "r. 1872": the year is often written without
# the leading "1".
DATE_RE = re.compile(rf"(?i)(?:\b(?:{MONTHS})\w*\.?\s+|\b(?:dnia|dn\.|roku|r\.|року|дня)\s+"
                     rf"(?:\d{{1,2}}\s*[/.]\s*\d{{1,2}}\s*[/.]?\s*)?|\b\d{{1,2}}\s*/\s*\d{{1,2}}\s+)"
                     rf"(1?[789]\d\d)\b")


def candidates(conn: sqlite3.Connection, did: str) -> list[tuple[int, str]]:
    """(year, line_id) from all sheets of the document — from facts and from the line text."""
    from .identity import _year
    out = []
    for v, lid in conn.execute(
            "SELECT f.value, f.line_id FROM fact f JOIN sheet s ON s.id = f.sheet_id"
            " WHERE s.document_id = ? AND f.field = 'date'", (did,)):
        y = _year(v)
        if y and YEAR_MIN <= y <= YEAR_MAX:
            out.append((y, lid))
    for lid, t in conn.execute(
            "SELECT t.line_id, t.text FROM line_text t JOIN seg_line l ON l.id = t.line_id"
            " JOIN sheet s ON s.id = l.sheet_id WHERE s.document_id = ?", (did,)):
        for m in DATE_RE.finditer(t or ""):
            y = int(m.group(1))
            y = y + 1000 if y < 1000 else y
            if YEAR_MIN <= y <= YEAR_MAX:
                out.append((y, lid))
    return out


def build_cards(conn: sqlite3.Connection) -> int:
    """A "document year" card with all pages of the PDF (the date is often on
    the back) and the lines where a date was found — their years come first
    among the choices."""
    from collections import Counter
    from .htr.gt import block_image, page_image
    from .db import DATA
    _ensure(conn)
    created = 0
    for did, fn, folder in conn.execute(
            "SELECT id, filename, folder FROM document WHERE year_hint IS NULL"
            " AND id NOT IN (SELECT document_id FROM document_year)").fetchall():
        if re.search(r"1[789]\d\d", fn):
            continue
        cands = candidates(conn, did)
        years = [y for y, _ in Counter(y for y, _ in cands).most_common(4)]
        imgs, caps = [], []
        for y in years:
            lid = next(l for yy, l in cands if yy == y)
            try:
                imgs.append(str(block_image(conn, [lid]).relative_to(DATA)))
                caps.append(f"line with a date: read as {y}")
            except Exception:
                pass
        for sid, n in conn.execute("SELECT s.id, s.ordinal FROM sheet s WHERE s.document_id = ?"
                                   " ORDER BY s.ordinal", (did,)).fetchall()[:6]:
            first = conn.execute("SELECT id FROM seg_line WHERE sheet_id = ? ORDER BY ordinal"
                                 " LIMIT 1", (sid,)).fetchone()
            if not first:
                continue
            try:
                imgs.append(str(page_image(conn, [first[0]]).relative_to(DATA)))
                caps.append(f"PDF page {n + 1} (click to enlarge)")
            except Exception:
                pass
        if not imgs:
            continue
        payload = {
            "question": "Roughly when is this document from?",
            "document": fn, "folder": folder, "images": imgs, "captions": caps,
            "hint": ("The file name has no year. Here are all pages of the PDF — the date is "
                     "often on the back or at the bottom. "
                     + (f"The machine found the years {', '.join(map(str, years))} — "
                        "check them against the line. " if years else
                        "The machine found no dates. ")
                     + "If it is not clearly visible, choose a decade."),
            "fields": [{"name": "decade", "label": "Year of the document", "value": "",
                        "choices": [["", "— choose —"]]
                        + [[f"y{y}", f"{y} (from the line)"] for y in years]
                        + [[str(d), f"{d}s"] for d in DECADES]
                        + [["exact", "exact year — in the comment"]]}],
            "submit": "Save", "document_id": did,
        }
        cur = conn.execute("INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                           " VALUES ('doc-year', ?, ?, 35)",
                           (did, json.dumps(payload, ensure_ascii=False)))
        created += cur.rowcount
    conn.commit()
    return created


def apply_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    _ensure(conn)
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer, d.note FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'doc-year' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for payload, verdict, reviewer, note in rows:
        v = json.loads(verdict) if verdict else {}
        dec = v.get("decade") if isinstance(v, dict) else None
        m = re.search(r"\b(1[789]\d\d)\b", note or "")
        if dec and dec.startswith("y") and dec[1:].isdigit():
            year, prec = int(dec[1:]), "year"
        elif dec == "exact" and m:
            year, prec = int(m.group(1)), "year"
        elif dec and dec.isdigit():
            year, prec = int(dec) + 5, "decade"
        else:
            continue
        conn.execute("INSERT OR REPLACE INTO document_year (document_id, year, precision,"
                     " source, note) VALUES (?,?,?,?,?)",
                     (json.loads(payload)["document_id"], year, prec,
                      reviewer if str(reviewer).startswith(("cloud:", "curated:"))
                      else f"human:{reviewer}", note))
        n += 1
    conn.commit()
    return n
