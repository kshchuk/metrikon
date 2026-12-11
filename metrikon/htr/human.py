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
"""
from __future__ import annotations

import json
import sqlite3

HUMAN = "human"
# Reviewer prefixes that are not people: the text keeps the reviewer as engine.
MODEL_REVIEWERS = ("cloud:", "curated:")


def _decisions(conn: sqlite3.Connection, task_id: int | None = None):
    """(reviewer, line_id, text, kind) from the current decisions of transcription cards."""
    rows = conn.execute(
        "SELECT t.id, t.target, t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'transcribe' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    for _tid, target, payload, verdict, reviewer in rows:
        try:
            p, v = json.loads(payload), json.loads(verdict)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(v, dict):
            continue
        if p.get("block"):
            for it in v.get("lines") or []:
                if it.get("line_id"):
                    yield reviewer, it["line_id"], (it.get("text") or "").strip(), it.get("line_kind")
        elif p.get("line_id") or target:
            yield reviewer, p.get("line_id") or target, (v.get("text") or "").strip(), v.get("line_kind")


def apply(conn: sqlite3.Connection, task_id: int | None = None) -> dict:
    """Write decisions (all, or of one card) into line_text. Returns counters."""
    st = {"written": 0, "same": 0, "no_line": 0, "skipped": 0}
    for reviewer, line_id, text, kind in _decisions(conn, task_id):
        if kind is None:
            st["skipped"] += 1
            continue
        if kind == "none":
            text = ""                      # "no text" — an empty line, not a guess
        elif not text:
            st["skipped"] += 1             # empty field = "leave as is" (card hint)
            continue
        engine = reviewer if str(reviewer).startswith(MODEL_REVIEWERS) else HUMAN
        old = conn.execute("SELECT text, engine, kind FROM line_text WHERE line_id = ?",
                           (line_id,)).fetchone()
        if conn.execute("SELECT 1 FROM seg_line WHERE id = ?", (line_id,)).fetchone() is None:
            st["no_line"] += 1             # the line vanished after re-segmentation
            continue
        if old and old[0] == text and old[1] == engine and old[2] == kind:
            st["same"] += 1
            continue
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
