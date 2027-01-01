"""Applying operator decisions.

While decisions sit in review_decision, they change nothing. This stage
carries them over into the state of the sheets: what a human called one sheet
is stitched, what they called different is taken apart or stays separate.

An operator decision always takes precedence over automation. If the pipeline
is re-run and detection again says "one sheet" where a human said "different",
the human wins. Of two answers that contradict each other the newer one wins.
"""
from __future__ import annotations

import json
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from itertools import combinations

from .assemble import ONE_SHEET, PassGroups, StitchedSheets, assemble, overlaps
from .db import DATA
from .decisions import Decision, effective
from .facts import asked_about, apply_check_decisions, text_hash
from .layers import apply_norm_decisions
from .segment import waiting_orientation_decisions

PAIR_CARDS = ("stitch", "stitch-failed", "duplicate")
MANUAL = ("manual", "manual-stacked")
# In human_pair: the stitched sheet of these passes was sent back. Detection must not glue them
# again; whether they are different sheets nobody has said.
SPLIT = "split"


def _stack(paths) -> "object | None":
    """Stack passes one below the other, without alignment."""
    import cv2
    import numpy as np
    imgs = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
    if any(i is None for i in imgs):
        return None
    w = max(i.shape[1] for i in imgs)
    gap = 16
    h = sum(i.shape[0] for i in imgs) + gap * (len(imgs) - 1)
    out = np.full((h, w, 3), 255, np.uint8)
    y = 0
    for i in imgs:
        out[y:y + i.shape[0], :i.shape[1]] = i
        y += i.shape[0] + gap
    return out


def _glue(sheets: StitchedSheets, passes: list[sqlite3.Row]) -> tuple[str, str] | None:
    """Make one sheet of passes that a person called one sheet: (sheet id, state)."""
    paths = [DATA / r["image_path"] for r in passes if not r["duplicate"]]
    merged, state = assemble(paths), "manual"
    if merged is None:
        # A human confirmed it is one sheet, but the geometry could not be
        # aligned (the overlap is too narrow or the paper is bent). Leaving
        # the sheet torn into two documents is worse than stacking the
        # passes one below the other without alignment: the text is whole,
        # the reading order is right, and the state shows that the seam
        # was not aligned.
        merged, state = _stack(paths), "manual-stacked"
    if merged is None:
        return None
    return sheets.write(passes, merged, "h", state), state


@dataclass(frozen=True)
class PairAnswer:
    at: str
    a: str
    b: str
    verdict: str
    reviewer: str
    note: str | None
    card: str                   # answers that count as one decision


class PairAnswers:
    """What people said about pairs of passes: ``newest`` has the answer that counts for every
    pair, the newest one first.

    People speak on cards about a pair, by joining sheets in the gallery (kept in human_pair
    only) and by sending a stitched sheet back.
    """

    def __init__(self, conn: sqlite3.Connection, sheets: StitchedSheets):
        self.conn, self.sheets = conn, sheets
        said = sorted([*self._on_cards(), *self._by_hand(), *self._sent_back()],
                      key=lambda x: (x.at, x.a, x.b), reverse=True)
        newest: dict[tuple[str, str], PairAnswer] = {}
        for x in said:
            newest.setdefault((x.a, x.b), x)
        self.newest = list(newest.values())

    def _on_cards(self) -> list[PairAnswer]:
        """The latest decision for every pair of passes this copy of the archive has."""
        known = {r[0] for r in self.conn.execute("SELECT id FROM scan_pass")}
        out = {}
        for d in effective(self.conn, *PAIR_CARDS):
            a, _, b = d.target.partition("|")
            if a in known and b in known:
                out[a, b] = PairAnswer(self._decided_at(d.target, *PAIR_CARDS), a, b, d.verdict,
                                       d.reviewer, d.note, d.target)
        return list(out.values())

    def _by_hand(self) -> list[PairAnswer]:
        """Rows of human_pair that did not come from a card about the pair."""
        return [PairAnswer(r["applied_at"], r["pass_a"], r["pass_b"], r["verdict"],
                           r["reviewer"], r["note"], f"{r['pass_a']}|{r['pass_b']}")
                for r in self.conn.execute(
            "SELECT h.* FROM human_pair h"
            "  JOIN scan_pass a ON a.id = h.pass_a JOIN scan_pass b ON b.id = h.pass_b"
            " WHERE NOT EXISTS (SELECT 1 FROM review_task t"
            "         JOIN review_decision d ON d.task_id = t.id"
            f"       WHERE t.kind IN ({','.join('?' * len(PAIR_CARDS))})"
            "           AND t.target = h.pass_a || '|' || h.pass_b"
            "           AND d.verdict = '\"' || h.verdict || '\"'"
            "           AND d.reviewer = h.reviewer AND d.note IS h.note)", PAIR_CARDS)]

    def _sent_back(self) -> list[PairAnswer]:
        """"Split it back into separate passes" about stitched sheets that still exist."""
        images = self.sheets.images()
        return [PairAnswer(self._decided_at(d.target, "stitch-bad"), a, b, SPLIT, d.reviewer,
                           d.note, d.target)
                for d in effective(self.conn, "stitch-bad") if d.verdict == "redo"
                for a, b in combinations(images.get(d.target, []), 2)]

    def _decided_at(self, target: str, *kinds: str) -> str:
        return self.conn.execute(
            "SELECT MAX(d.decided_at) FROM review_decision d JOIN review_task t ON t.id = d.task_id"
            f" WHERE t.target = ? AND t.kind IN ({','.join('?' * len(kinds))}) AND d.unsure = 0",
            (target, *kinds)).fetchone()[0]

    def recorded(self) -> dict[tuple[str, str], tuple]:
        return {(r["pass_a"], r["pass_b"]): (r["verdict"], r["reviewer"], r["note"])
                for r in self.conn.execute("SELECT * FROM human_pair")}

    def record(self) -> None:
        """Keep the answers that count in human_pair, where detection and dedup look."""
        recorded = self.recorded()
        for x in self.newest:
            if recorded.get((x.a, x.b)) != (x.verdict, x.reviewer, x.note):
                # A sheet sent back is gone afterwards; only this row says when that was.
                self.conn.execute(
                    "INSERT OR REPLACE INTO human_pair (pass_a, pass_b, verdict, reviewer, note,"
                    " applied_at) VALUES (?,?,?,?,?,?)",
                    (x.a, x.b, x.verdict, x.reviewer, x.note, x.at))

    def ever_joined(self) -> list[tuple[str, ...]]:
        """Pairs that somebody called one sheet at some time, or sent back as one."""
        return [tuple(r[0].split("|")) for r in self.conn.execute(
            "SELECT t.target FROM review_task t JOIN review_decision d ON d.task_id = t.id"
            f" WHERE t.kind IN ({','.join('?' * len(PAIR_CARDS))})"
            f"   AND d.verdict IN ({','.join('?' * len(ONE_SHEET))})",
            (*PAIR_CARDS, *map(json.dumps, ONE_SHEET)))
        ] + [(x.a, x.b) for x in self.newest if x.verdict in (*ONE_SHEET, SPLIT)]


class SheetPlan:
    """What the sheets do not follow yet of the answers about pairs of passes."""

    def __init__(self, conn: sqlite3.Connection, answers: PairAnswers, sheets: StitchedSheets):
        self.conn, self.answers, self.sheets = conn, answers, sheets
        self.original = sheets.originals()

    def groups(self) -> PassGroups:
        groups = PassGroups()
        for x in self.answers.newest:
            a, b = self._originals(x)
            (groups.join if x.verdict in ONE_SHEET else groups.separate)(a, b)
        return groups

    def no_duplicates(self) -> list[str]:
        """Folded scans that people called another page, or a part of the same sheet."""
        out = []
        for x in self.answers.newest:
            a, b = self._originals(x)
            if a == b and x.verdict in ("different", *ONE_SHEET):
                out.append(x.b if x.b != b else x.a)
        return out

    def torn(self) -> dict[str, list[str]]:
        """Stitched sheets with passes that people keep apart: sheet -> its passes."""
        groups = self.groups()
        joined = {frozenset(self.original.get(p, p) for p in pair)
                  for pair in self.answers.ever_joined()}
        out = {}
        for sheet, state, passes in self._stitched():
            pairs = list(combinations(passes, 2))
            # A sheet made by people with no trace of who joined it was joined by hand, and
            # versions up to 0.4.0 wrote an older answer over that. It stays.
            traced = state not in MANUAL or any(frozenset(p) in joined for p in pairs)
            if traced and any(groups.apart(a, b) for a, b in pairs):
                out[sheet] = passes
        return out

    def unstitched(self) -> list[list[str]]:
        """Passes that people want on one sheet and that are not on one. Includes the passes
        that share a sheet with them and that nobody keeps apart."""
        torn, groups = self.torn(), self.groups()
        wanted = groups.sheets()
        for sheet, _, passes in self._stitched():
            together = ([p for p in overlaps(self.conn) if set(p) <= set(passes)]
                        if sheet in torn else zip(passes, passes[1:]))
            for a, b in together:
                groups.join(a, b)
        out = []
        for group in groups.sheets():
            if any(set(w) <= set(group) for w in wanted):
                sheet = self.sheets.holding(group)
                if sheet is None or sheet["id"] in torn:
                    out.append(group)
        return out

    def waiting(self) -> int:
        """Decisions that `metrikon apply` has not carried over yet. It compares them with the
        state of the sheets, so it does not matter how or when they were applied."""
        recorded = self.answers.recorded()
        groups, torn = self.groups(), self.torn().values()
        unstitched = self.unstitched()
        folded = set(self.no_duplicates())
        out = set()
        for x in self.answers.newest:
            pair = set(self._originals(x))
            in_torn = any(pair <= set(t) for t in torn)
            if (recorded.get((x.a, x.b), ("",))[0] != x.verdict
                    or {x.a, x.b} & folded
                    or (in_torn and groups.apart(*self._originals(x)))
                    or (not in_torn and x.verdict in ONE_SHEET
                        and any(pair <= set(g) for g in unstitched))):
                out.add(x.card)
        return len(out)

    def _originals(self, x: PairAnswer) -> tuple[str, str]:
        return self.original.get(x.a, x.a), self.original.get(x.b, x.b)

    def _stitched(self) -> list[tuple[str, str, list[str]]]:
        images = self.sheets.images()
        return [(r["id"], r["stitch_state"], images[r["id"]]) for r in self.conn.execute(
            "SELECT id, stitch_state FROM sheet WHERE stitch_state <> 'single' ORDER BY id")]


def _confirmed_again(conn: sqlite3.Connection) -> list[str]:
    """Stitched sheets that somebody flagged and that were found fine after all."""
    flagged = {r[0] for r in conn.execute("SELECT id FROM sheet WHERE stitch_state = 'proposed'")}
    return [d.target for d in effective(conn, "stitch-bad")
            if d.verdict == "keep" and d.target in flagged]


def waiting(conn: sqlite3.Connection) -> int:
    """Decisions `metrikon apply` has not carried over yet."""
    now = {r["sheet_id"]: dict(r) for r in conn.execute("SELECT * FROM sheet_class_final")}
    classes = sum(now.get(sheet, {}).get("origin") != "human"
                  or any(now[sheet].get(k) != v for k, v in fields.items())
                  for sheet, fields, _ in _class_decisions(conn))
    return (_plan(conn).waiting() + len(_confirmed_again(conn)) + classes
            + waiting_orientation_decisions(conn)
            + sum(len(cards(conn).due()) for cards in CHECK_CARDS))


def _plan(conn: sqlite3.Connection) -> SheetPlan:
    sheets = StitchedSheets(conn)
    return SheetPlan(conn, PairAnswers(conn, sheets), sheets)


def apply_decisions(conn: sqlite3.Connection, progress=None) -> dict:
    """Carry over what people said about passes and stitched sheets."""
    conn.execute("""CREATE TABLE IF NOT EXISTS human_pair (
        pass_a   TEXT NOT NULL, pass_b TEXT NOT NULL,
        verdict  TEXT NOT NULL,
        reviewer TEXT NOT NULL,
        note     TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (pass_a, pass_b))""")
    sheets = StitchedSheets(conn)
    for p in _plan(conn).no_duplicates():
        sheets.unfold(p)
    plan = _plan(conn)
    plan.answers.record()
    conn.executemany("UPDATE sheet SET stitch_state = 'confirmed' WHERE id = ?",
                     [(s,) for s in _confirmed_again(conn)])
    conn.commit()

    stats = {"same": 0, "different": 0, "sheets_built": 0, "taken_apart": len(plan.torn()),
             "failed": []}
    for x in plan.answers.newest:
        stats["different" if x.verdict in ("different", SPLIT) else "same"] += 1
    groups = plan.unstitched()
    for i, group in enumerate(groups):
        glued = _glue(sheets, sheets.with_duplicates(group))
        if glued is None:
            stats["failed"].append(group)
            continue
        sheet_id, state = glued
        if state == "manual-stacked":
            stats["stacked"] = stats.get("stacked", 0) + 1
        stats["sheets_built"] += 1
        conn.commit()
        if progress:
            progress(i + 1, len(groups), sheet_id)
    for sheet_id in _plan(conn).torn():
        sheets.take_apart(sheet_id)
    conn.commit()
    return stats


class CheckCards(ABC):
    """Answers on check cards of one kind that did not take effect yet.

    The review site has an answer carried over at once. One from another copy of the archive
    arrives without that (sync.py), and a worker can return the layer as it was before the
    answer (remote.py).
    """

    kind: str

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def due(self) -> list[int]:
        """Cards whose answer would change something."""
        out = []
        for d in effective(self.conn, self.kind):
            task, payload = self.conn.execute(
                "SELECT id, payload FROM review_task WHERE kind = ? AND target = ?",
                (self.kind, d.target)).fetchone()
            if isinstance(d.verdict, dict) and self._changes(d, json.loads(payload)):
                out.append(task)
        return out

    @abstractmethod
    def carry_over(self, task_id: int) -> int:
        """Returns how many lines or facts changed."""

    @abstractmethod
    def _changes(self, answer: Decision, card: dict) -> bool:
        ...


class NormCards(CheckCards):
    kind = "norm-check"

    def carry_over(self, task_id: int) -> int:
        return apply_norm_decisions(self.conn, task_id)

    def _changes(self, answer: Decision, card: dict) -> bool:
        seen = {ln["line_id"]: ln["orig"] for ln in card.get("lines") or []}
        for it in answer.verdict.get("lines") or []:
            text = (it.get("text") or "").strip()
            now = self.conn.execute(
                "SELECT t.text, n.norm, n.status, n.src_hash FROM line_norm n"
                "  JOIN line_text t ON t.line_id = n.line_id WHERE n.line_id = ?",
                (it.get("line_id"),)).fetchone()
            if (text and now and now["text"] == seen.get(it["line_id"])
                    and tuple(now)[1:] != (text, "ok", text_hash(now["text"]))):
                return True
        return False


class FactCards(CheckCards):
    kind = "fact-check"

    def carry_over(self, task_id: int) -> int:
        return apply_check_decisions(self.conn, task_id)

    def _changes(self, answer: Decision, card: dict) -> bool:
        said, questions = answer.verdict, card.get("fields") or []
        other = [q["name"] for q in questions if said.get(q["name"]) == "other"]
        # How such a value is really written is in the note: see apply_check_decisions.
        note = (answer.note or "").strip()
        parts = [x.strip() for x in note.split(",")] if len(other) > 1 else [note]
        written = dict(zip(other, parts)) if len(parts) == len(other) else {}
        for q in questions:
            if said.get(q["name"]) != "yes" and not written.get(q["name"]):
                continue
            row = asked_about(self.conn, answer.target.rpartition("#")[0], q)
            if row and not self.conn.execute(
                    "SELECT 1 FROM fact WHERE sheet_id = ? AND field = ? AND value = ?"
                    " AND line_id = ?", (row["sheet_id"], row["field"],
                                         written.get(q["name"]) or row["value"],
                                         row["line_id"])).fetchone():
                return True
        return False


CHECK_CARDS = (NormCards, FactCards)


def apply_check_cards(conn: sqlite3.Connection) -> dict[str, int]:
    """Answers about normalised lines and extracted values: kind of card -> what changed."""
    out = {}
    for cards in (c(conn) for c in CHECK_CARDS):
        out[cards.kind] = sum(map(cards.carry_over, cards.due()))
    return out


def pair_sheets(conn: sqlite3.Connection, sheet_ids: list[str],
                reviewer: str, note: str | None = None) -> dict:
    """The operator manually indicated that these sheets are one. Stitch them.

    Needed because detection produces false negatives: a sheet it did not
    recognise as multi-pass stays single and never reaches the queue. A person
    looking at the gallery notices this at once, and there has to be a way to
    say so.
    """
    if len(sheet_ids) < 2:
        return {"ok": False, "error": "at least two sheets are required"}

    sheets = StitchedSheets(conn)
    rows = sheets.whole([r[0] for r in conn.execute(
        f"SELECT scan_pass_id FROM sheet_pass WHERE sheet_id IN ({','.join('?' * len(sheet_ids))})",
        sheet_ids)])
    passes = [r["id"] for r in rows if not r["duplicate"]]
    if len(passes) < 2:
        return {"ok": False, "error": "sheets not found"}

    conn.execute("""CREATE TABLE IF NOT EXISTS human_pair (
        pass_a TEXT NOT NULL, pass_b TEXT NOT NULL, verdict TEXT NOT NULL,
        reviewer TEXT NOT NULL, note TEXT,
        applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
        PRIMARY KEY (pass_a, pass_b))""")
    for a, b in combinations(sorted(passes), 2):
        # The note tells this row from the answer of the same person on a card about the pair.
        conn.execute(
            "INSERT OR REPLACE INTO human_pair (pass_a, pass_b, verdict, reviewer, note,"
            " applied_at)"
            " VALUES (?,?,'same_sheet',?,?,strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
            (a, b, reviewer, note or "joined by hand"))

    sheet = sheets.holding(passes)
    if sheet is None:
        try:
            glued = _glue(sheets, rows)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        if glued is None:
            conn.commit()
            return {"ok": False, "error": "could not compose the image"}
        sheet = conn.execute("SELECT id, stitch_state, image_path FROM sheet WHERE id = ?",
                             (glued[0],)).fetchone()
    conn.commit()
    return {"ok": True, "sheet_id": sheet["id"], "state": sheet["stitch_state"],
            "passes": len(rows), "image_path": sheet["image_path"]}


def _class_decisions(conn: sqlite3.Connection) -> list[tuple[str, dict, str]]:
    """(sheet, class, reviewer) from the cards of sheets that still exist: a sheet may have
    been stitched into another one since."""
    sheets = {r[0] for r in conn.execute("SELECT id FROM sheet")}
    out = []
    for d in effective(conn, "classify"):
        if not isinstance(d.verdict, dict) or d.target not in sheets:
            continue
        fields = {k: d.verdict.get(k) for k in
                  ("script", "hand_script", "language", "production", "doc_type")}
        if fields["hand_script"] == "none":
            fields["hand_script"] = None
        out.append((d.target, fields, d.reviewer))
    return out


def apply_class_decisions(conn: sqlite3.Connection,
                          sheet_id: str | None = None) -> dict:
    """Carry operator-confirmed classes over into the final table.

    A human label becomes source 'human' and is never recomputed by any layer
    again: neither the cheap one nor the vision one.
    """
    cols = {x[1] for x in conn.execute("PRAGMA table_info(sheet_class_final)")}
    for col in ("hand_script", "note"):
        if col not in cols:
            conn.execute(f"ALTER TABLE sheet_class_final ADD COLUMN {col} TEXT")
    applied = 0
    for sheet, fields, reviewer in _class_decisions(conn):
        if sheet_id not in (None, sheet):
            continue
        conn.execute(
            "INSERT OR REPLACE INTO sheet_class_final (sheet_id, script, hand_script,"
            " language, production, doc_type, confidence, origin, conflict, note)"
            " VALUES (?,?,?,?,?,?,1.0,'human',NULL,?)",
            (sheet, *fields.values(), f"confirmed by {reviewer}"))
        conn.execute(
            "UPDATE sheet_class SET source='human' WHERE sheet_id=?", (sheet,))
        applied += 1
    conn.commit()
    return {"applied": applied}
