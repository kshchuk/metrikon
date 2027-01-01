"""Human transcriptions — into the main layer (line_text).

If answers on transcription cards went only into ground truth (bench) and
training, the main layer would keep the machine text: a class transcribed by
people in full would still be read in the archive with the model's errors,
and facts and translations would be built from that machine text.

So the current decision on a card overwrites the line: the human's text
becomes the main one, the line kind is the one the human named, and the
previous reading goes to line_hypothesis (nothing is lost). The 'human'
engine is untouchable: it is never re-read by the cloud model (cloud.run*),
by `htr --redo`, or by importing results from a worker (remote.PROTECT).

Answers given by a model reviewer (``cloud:<model>``, e.g. on evaluation
cards when the operator chose to accept them as truth) and curated
transcriptions (``curated:<source>``) are written the same way, but under
the reviewer's own engine name — so it is always visible where a human
wrote and where a model did.

A transcription goes only to the line it was typed for. Line ids are numbers
on a sheet, and after the sheet is segmented anew a number can belong to
another line, so the card's own memory of the line decides (CardLines).
What finds no line is reported and stays in review_decision.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

import cv2

from ..db import DATA
from ..lines import cut_line, line_box, same_picture

HUMAN = "human"
# Reviewer prefixes that are not people: the text keeps the reviewer as engine.
MODEL_REVIEWERS = ("cloud:", "curated:")


@dataclass(frozen=True)
class Transcription:
    card: int                   # review_task.id
    reviewer: str
    line_id: str                # the number the line had when the card was made
    box: list[int] | None       # where it lay (gt._add_card); older cards do not say
    crop: str | None            # its picture, as the person saw it
    text: str
    kind: str | None


class CardLines:
    """Finds the line of today that a card was made for."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._page: dict = {}           # the sheet image cut last

    def find(self, t: Transcription) -> str | None:
        """Its id now, or None if no line of the sheet is certainly the same one."""
        lines = {r["id"]: line_box(r["boundary"]) for r in self.conn.execute(
            "SELECT id, boundary FROM seg_line WHERE sheet_id = ?",
            (t.line_id.rpartition("/")[0],))}
        if not t.box and not t.crop:    # not a card of gt.py: it knows nothing but the number
            return t.line_id if t.line_id in lines else None
        seen = None if t.box else cv2.imread(str(DATA / t.crop), cv2.IMREAD_COLOR)

        def same(line_id: str) -> bool:
            if t.box:
                return lines[line_id] == t.box
            return lines[line_id] is not None and same_picture(seen, self._cut(line_id))
        if t.line_id in lines and same(t.line_id):
            return t.line_id
        found = [i for i in lines if same(i)]
        return found[0] if len(found) == 1 else None

    def _cut(self, line_id: str):
        try:
            return cut_line(self.conn, line_id, self._page)
        except FileNotFoundError:       # the page is not on this computer
            return None


def _transcriptions(conn: sqlite3.Connection, task_id: int | None = None) -> Iterator[Transcription]:
    """What the current decisions on transcription cards say, line by line, the newest first."""
    rows = conn.execute(
        "SELECT t.id, t.target, t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'transcribe' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else "")
        + " ORDER BY d.decided_at DESC, d.id DESC",
        (task_id,) if task_id is not None else ()).fetchall()
    for card, target, payload, verdict, reviewer in rows:
        try:
            p, v = json.loads(payload), json.loads(verdict)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(v, dict):
            continue
        if p.get("block"):
            shown = {ln["line_id"]: ln for ln in p.get("lines") or []}
            answers = [(it["line_id"], shown.get(it["line_id"], {}), it)
                       for it in v.get("lines") or [] if it.get("line_id")]
        else:
            picture = {"box": p.get("box"), "crop": (p.get("images") or [None])[0]}
            answers = [(p.get("line_id") or target, picture, v)]
        for line_id, seen, it in answers:
            yield Transcription(card, reviewer, line_id, seen.get("box"), seen.get("crop"),
                                (it.get("text") or "").strip(), it.get("line_kind"))


def _read_as(conn: sqlite3.Connection, line_id: str) -> tuple[str, str, str | None] | None:
    row = conn.execute("SELECT text, engine, kind FROM line_text WHERE line_id = ?",
                       (line_id,)).fetchone()
    return tuple(row) if row else None


def apply(conn: sqlite3.Connection, task_id: int | None = None) -> dict:
    """Write decisions (all, or of one card) into line_text. Returns counters, and in
    ``lost_cards`` the cards with a line that is not on its sheet any more."""
    st = {"written": 0, "same": 0, "no_line": 0, "skipped": 0, "lost_cards": []}
    lines = CardLines(conn)
    settled: set[str] = set()                # a line transcribed twice: the newest text counts
    for t in _transcriptions(conn, task_id):
        text, kind = t.text, t.kind
        if kind is None:
            st["skipped"] += 1
            continue
        if kind == "none":
            text = ""                      # "no text" — an empty line, not a guess
        elif not text:
            st["skipped"] += 1             # empty field = "leave as is" (card hint)
            continue
        engine = t.reviewer if str(t.reviewer).startswith(MODEL_REVIEWERS) else HUMAN
        new = (text, engine, kind)
        # A line that moves loses its text (sheetrows.py): what is there already is in its place.
        line_id = t.line_id if _read_as(conn, t.line_id) == new else lines.find(t)
        if line_id is None:
            st["no_line"] += 1
            if t.card not in st["lost_cards"]:
                st["lost_cards"].append(t.card)
            continue
        old = _read_as(conn, line_id)
        if line_id in settled or old == new:
            settled.add(line_id)
            st["same"] += 1
            continue
        settled.add(line_id)
        if old and old[1] != engine and (old[0] or "").strip():
            conn.execute("INSERT OR REPLACE INTO line_hypothesis"
                         " (line_id, engine, lang, text, chars) VALUES (?,?,NULL,?,?)",
                         (line_id, old[1], old[0], len(old[0])))
        conn.execute(
            "INSERT INTO line_text (line_id, text, engine, lang, kind, routed_by, chars,"
            " agreement, second_engine) VALUES (?, ?, ?, NULL, ?, 'kind', ?, NULL, ?)"
            " ON CONFLICT(line_id) DO UPDATE SET text = excluded.text, engine = excluded.engine,"
            " kind = excluded.kind, routed_by = 'kind', chars = excluded.chars,"
            " agreement = NULL, second_engine = excluded.second_engine",
            (line_id, text, engine, kind, len(text),
             old[1] if old and old[1] != engine else None))
        st["written"] += 1
    conn.commit()
    return st
