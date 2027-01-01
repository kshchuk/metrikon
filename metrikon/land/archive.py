"""Land papers as the archive holds them: facts, people and text of each document."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..facts import DOC_SCHEMA, sheet_lines

LAND_TYPES = sorted(t for t, schema in DOC_SCHEMA.items() if schema == "land")


@dataclass(frozen=True)
class Fact:
    field: str
    value: str
    line: str | None
    grounded: float                     # how much of the value is really in the line


@dataclass(frozen=True)
class Mention:
    """A person on a sheet; ``name`` is normalised, or as written if it never was."""
    written: str
    name: str
    role: str
    line: str | None


@dataclass
class Document:
    id: str
    year: int | None                    # from the file name, or decided later
    decade: bool                        # only the decade of that year is known
    types: set[str] = field(default_factory=set)
    facts: list[Fact] = field(default_factory=list)
    mentions: list[Mention] = field(default_factory=list)
    lines: list[tuple[str, str]] = field(default_factory=list)      # id, text, in reading order

    def values(self, name: str) -> list[Fact]:
        return [f for f in self.facts if f.field == name]


class LandArchive:
    """Reads documents with land facts; the only class here that knows the database."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def documents(self, known: set[str]) -> Iterator[Document]:
        """Documents with land facts that are not in ``known``, in a stable order."""
        names = self._names()
        # The same order as everywhere: the file name, then the decided year (docyear.py).
        for r in self.conn.execute(
                "SELECT d.id, d.year_hint, dy.year, dy.precision FROM document d"
                " LEFT JOIN document_year dy ON dy.document_id = d.id"
                " WHERE d.id IN (SELECT s.document_id FROM fact f JOIN sheet s ON s.id = f.sheet_id"
                f"              WHERE f.doc_type IN ({self._marks()})) ORDER BY d.id",
                LAND_TYPES).fetchall():
            if r[0] in known:
                continue
            doc = Document(r[0], r[1] or r[2], decade=not r[1] and r[3] == "decade")
            for (sheet,) in self.conn.execute(
                    "SELECT s.id FROM sheet s LEFT JOIN sheet_class_final c ON c.sheet_id = s.id"
                    f" WHERE s.document_id = ? AND (c.doc_type IN ({self._marks()}) OR s.id IN"
                    f"   (SELECT sheet_id FROM fact WHERE doc_type IN ({self._marks()})))"
                    " ORDER BY s.ordinal", (doc.id, *LAND_TYPES, *LAND_TYPES)).fetchall():
                self._read_sheet(doc, sheet, names)
            yield doc

    def _read_sheet(self, doc: Document, sheet: str, names: dict[int, str | None]) -> None:
        doc.lines += [(ln["line_id"], ln["text"]) for ln in sheet_lines(self.conn, sheet)]
        for r in self.conn.execute(
                "SELECT f.doc_type, f.field, f.value, f.line_id, f.grounded FROM fact f"
                " LEFT JOIN seg_line l ON l.id = f.line_id"
                f" WHERE f.sheet_id = ? AND f.doc_type IN ({self._marks()})"
                # A fact outlives its line when a sheet is segmented anew; such facts go last.
                " ORDER BY l.ordinal IS NULL, l.ordinal, f.id", (sheet, *LAND_TYPES)):
            doc.types.add(r[0])
            doc.facts.append(Fact(r[1], " ".join(r[2].split()).strip(" ,;:"), r[3], r[4]))
        for mid, written, role, line in self.conn.execute(
                "SELECT pm.id, pm.name, pm.role, pm.line_id FROM person_mention pm"
                " LEFT JOIN seg_line l ON l.id = pm.line_id WHERE pm.sheet_id = ?"
                " ORDER BY l.ordinal IS NULL, l.ordinal, pm.id", (sheet,)):
            name = names.get(mid, written)
            if name is not None:
                doc.mentions.append(Mention(written, name, role, line))

    def _names(self) -> dict[int, str | None]:
        """Normalised names, with what people corrected on top; None = not a person at all."""
        canon = dict(self._rows("surname_canon", "variant, canonical"))
        out: dict[int, str | None] = {}
        surname = dict(self._rows("mention_surname", "mention_id, surname"))
        fixes = {r[0]: r[1:] for r in self._rows(
            "mention_fix", "mention_id, given, surname, drop_it")}
        for mid, g, s in self._rows("mention_name", "mention_id, given, surname"):
            fix_given, fix_surname, drop = fixes.get(mid, (None, None, 0))
            given = g if fix_given is None else fix_given
            seen = set()
            while s in canon and s not in seen:         # A -> B -> C, as in identity.py
                seen.add(s)
                s = canon[s]
            family = surname.get(mid, s) if fix_surname is None else fix_surname
            out[mid] = None if drop else f"{given} {family}".strip() or None
        return out

    def _rows(self, table: str, columns: str) -> list[tuple]:
        """A whole table; [] when the stage that creates it has not run yet."""
        if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                                 (table,)).fetchone():
            return []
        return [tuple(r) for r in self.conn.execute(f"SELECT {columns} FROM {table}")]

    @staticmethod
    def _marks() -> str:
        return ", ".join("?" * len(LAND_TYPES))
