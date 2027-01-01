"""What people decided on review cards, and up to where a stage has taken it into account.

Decisions are append-only, the latest one on a card counts. They change nothing by themselves:
``apply``, ``dedup`` and ``identity`` carry them over into the state of the archive, and
``metrikon status`` and ``metrikon run`` have to know which ones are still waiting for that.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Decision:
    target: str                 # what the card is about: a sheet, a pair of passes, ...
    verdict: Any
    reviewer: str
    note: str | None


def effective(conn: sqlite3.Connection, *kinds: str) -> list[Decision]:
    """The decision that counts for every card of these kinds, the newest last."""
    rows = conn.execute(f"""
        SELECT t.target, d.verdict, d.reviewer, d.note
          FROM review_task t
          JOIN review_decision d ON d.id = (
              SELECT id FROM review_decision
               WHERE task_id = t.id ORDER BY decided_at DESC, uid DESC LIMIT 1)
         WHERE t.kind IN ({','.join('?' * len(kinds))}) AND d.unsure = 0
         ORDER BY d.decided_at, d.uid""", kinds).fetchall()
    out = []
    for r in rows:
        try:
            out.append(Decision(r["target"], json.loads(r["verdict"]), r["reviewer"], r["note"]))
        except (TypeError, json.JSONDecodeError):
            continue
    return out


@dataclass(frozen=True)
class MentionCard:
    """A card that asks about single mentions. It names them by number (person_mention.id)."""
    kind: str
    target: str
    mentions: frozenset[int]
    decided: bool


def mention_cards(conn: sqlite3.Connection) -> list[MentionCard]:
    out = []
    for kind, target, payload, decided in conn.execute(
            "SELECT kind, target, payload, EXISTS (SELECT 1 FROM review_decision d"
            "  WHERE d.task_id = t.id AND d.unsure = 0) FROM review_task t"
            " WHERE kind IN ('same-person', 'which-person', 'dead-alive', 'surname-check')"
            " ORDER BY id"):
        p = json.loads(payload)
        named = {p.get("mention"), p.get("mention_id"), p.get("dead_mention"),
                 *p.get("mentions", ()), *p.get("later_mentions", ()),
                 *p.get("anchors", {}).values()} - {None}
        if named:
            out.append(MentionCard(kind, target, frozenset(named), bool(decided)))
    return out


class DecisionMark:
    """The last decision a stage has seen, for a stage that rebuilds its result from all of
    them at once and so leaves nothing to compare a single decision with.

    The mark is a row number of this copy of the database, not a time: a decision made earlier
    on another copy arrives here later (sync.py).
    """

    def __init__(self, conn: sqlite3.Connection, stage: str, kinds: tuple[str, ...]):
        self.conn, self.kinds = conn, kinds
        self.key = f"{stage}.seen_decision"

    def latest(self) -> int:
        return self._one("SELECT COALESCE(MAX(d.id), 0)", 0)

    def waiting(self) -> int:
        """Decisions made or received since the mark was set."""
        row = self.conn.execute("SELECT value FROM sync_state WHERE key = ?",
                                (self.key,)).fetchone()
        return self._one("SELECT COUNT(*)", int(row[0]) if row else 0)

    def set(self, decision_id: int) -> None:
        self.conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?,?)",
                          (self.key, str(decision_id)))

    def _one(self, select: str, after: int) -> int:
        return self.conn.execute(
            f"{select} FROM review_decision d JOIN review_task t ON t.id = d.task_id"
            f" WHERE t.kind IN ({','.join('?' * len(self.kinds))}) AND d.unsure = 0 AND d.id > ?",
            (*self.kinds, after)).fetchone()[0]


def identity_mark(conn: sqlite3.Connection) -> DecisionMark:
    """Everything the ``identity`` command applies before it builds the persons."""
    return DecisionMark(conn, "identity", ("same-person", "which-person", "surname-group",
                                           "surname-check", "dead-alive", "doc-year"))
