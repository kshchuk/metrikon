"""The pipeline as data: which stages exist, what is left for each, and
running whatever is due (``metrikon status`` and ``metrikon run``).

A stage is a CLI command plus a cheap SQL question "how much work is left?".
``run`` asks every stage in order and runs those with work left and their
tools present; a stage with nothing to do or with missing tools is reported
and skipped, never silently. Every stage is resumable, so ``run`` can be
interrupted and repeated at any time: it continues where it stopped.

Human decisions are never waited for here. Stages that need a person put
cards into the review queue; ``run`` fills the queue at the end and says how
many cards are open. The next ``run`` applies what people decided: the stage
``apply`` comes first, so that the machine stages build on it, and ``identity``
is due again when there are newer decisions about persons.

Extensions (another source of page candidates, books, exports) add a stage
with :func:`register` instead of editing this list.
"""
from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import DATA, PROJECT, cfg, path


@dataclass
class Stage:
    name: str
    title: str
    argv: list[str]                                   # CLI arguments that run it
    pending: Callable[[sqlite3.Connection], int]      # units of work left
    unit: str = "items"
    needs: tuple[str, ...] = ()                       # see NEEDS
    job: str | None = None                            # compute_job kind (hub + worker)
    default: bool = True                              # part of a plain `run`
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------ helpers

def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table','view')"
                        " AND name = ?", (table,)).fetchone() is not None


def _n(conn: sqlite3.Connection, sql: str, *args) -> int:
    return int(conn.execute(sql, args).fetchone()[0] or 0)


def _missing(conn, base_sql: str, table: str, cond: str) -> int:
    """Rows of ``base_sql`` (aliased ``b``) with no row in ``table`` matching ``cond``."""
    if not _has(conn, table):
        return _n(conn, f"SELECT COUNT(*) FROM ({base_sql}) b")
    return _n(conn, f"SELECT COUNT(*) FROM ({base_sql}) b"
                    f" WHERE NOT EXISTS (SELECT 1 FROM {table} t WHERE {cond})")


SHEETS = "SELECT id FROM sheet"
TEXT_SHEETS = "SELECT DISTINCT l.sheet_id AS id FROM seg_line l JOIN line_text t ON t.line_id = l.id"


def _apply_pending(conn) -> int:
    from .apply import waiting
    return waiting(conn)


def _assemble_pending(conn) -> int:
    from .assemble import StitchedSheets, _groups
    sheets = StitchedSheets(conn)
    n = 0
    for groups in _groups(conn).values():
        for g in groups:
            human = conn.execute(
                "SELECT 1 FROM sheet_pass p JOIN sheet s ON s.id = p.sheet_id"
                f" WHERE p.scan_pass_id IN ({','.join('?' * len(g))})"
                " AND s.stitch_state IN ('manual','manual-stacked')", g).fetchone()
            n += not human and not sheets.holding(g, exactly=True)
    return n


def _dedup_pending(conn) -> int:
    """Pairs to fold, and pairs to ask about that have no card yet."""
    from .dedup import pending
    asked = {r[0] for r in conn.execute("SELECT target FROM review_task WHERE kind = 'duplicate'")}
    return sum(d["action"] == "auto" or f"{d['pass_a']}|{d['pass_b']}" not in asked
               for d in pending(conn))


def _segment_pending(conn) -> int:
    from .segment import not_segmented
    return (_missing(conn, SHEETS, "sheet_orientation", "t.sheet_id = b.id")
            + len(not_segmented(conn)))


def _identity_pending(conn) -> int:
    """Mentions without a person, and decisions newer than the persons."""
    from .decisions import identity_mark
    mentions = "SELECT id FROM person_mention"
    if not _n(conn, f"SELECT COUNT(*) FROM ({mentions})"):
        return 0
    if _has(conn, "mention_fix"):           # "this is not a person": stays without one
        mentions += " WHERE id NOT IN (SELECT mention_id FROM mention_fix WHERE drop_it = 1)"
    return (_missing(conn, mentions, "person_link", "t.mention_id = b.id")
            + identity_mark(conn).waiting())


def _gedcom_pending(conn) -> int:
    out = DATA / "export" / "archive.ged"
    if not _has(conn, "person") or not _n(conn, "SELECT COUNT(*) FROM person"):
        return 0
    from .db import DB_PATH
    return int(not out.exists() or out.stat().st_mtime < Path(DB_PATH).stat().st_mtime)


def _search_pending(conn) -> int:
    if not _n(conn, "SELECT COUNT(*) FROM line_text"):
        return 0
    if not _has(conn, "archive_fts"):
        return 1
    return int(_n(conn, "SELECT COUNT(*) FROM archive_fts") == 0)


# ------------------------------------------------------------ the stages

STAGES: list[Stage] = [
    Stage("apply", "what people decided in the review", ["apply"], _apply_pending, "decisions"),
    Stage("stitch", "find scans made in several passes", ["stitch", "--new"],
          lambda c: _n(c, "SELECT COUNT(*) FROM document d WHERE n_pdf_pages > 1"
                          " AND NOT EXISTS (SELECT 1 FROM stitch_pair p"
                          " WHERE p.document_id = d.id)"), "documents"),
    Stage("assemble", "stitch confirmed passes into sheets", ["assemble"],
          _assemble_pending, "groups"),
    Stage("dedup", "fold duplicate scans", ["dedup"], _dedup_pending, "duplicates"),
    Stage("templates", "cluster printed forms", ["templates", "--verify"],
          lambda c: _missing(c, SHEETS, "sheet_template_desc", "t.sheet_id = b.id"),
          "sheets", job="templates"),
    Stage("classify", "script, language, document type", ["classify"],
          lambda c: _missing(c, SHEETS, "sheet_class", "t.sheet_id = b.id"), "sheets"),
    Stage("segment", "orientation and text lines (Kraken)", ["segment"], _segment_pending,
          "sheets", needs=("kraken",), job="segment"),
    Stage("htr", "read every line with its engine", ["htr"],
          lambda c: _missing(c, "SELECT id FROM seg_line", "line_text", "t.line_id = b.id"),
          "lines", needs=("router",), job="htr"),
    Stage("layers", "normalised text and translation", ["layers"],
          lambda c: _missing(c, "SELECT line_id AS id FROM line_text", "line_norm",
                             "t.line_id = b.id"), "lines", needs=("cloud",)),
    Stage("facts", "structured facts grounded in lines", ["facts"],
          lambda c: _missing(c, TEXT_SHEETS, "fact_run", "t.sheet_id = b.id"),
          "sheets", needs=("cloud",)),
    Stage("persons", "person mentions, roles and relations", ["persons"],
          lambda c: _missing(c, TEXT_SHEETS, "person_run", "t.sheet_id = b.id"),
          "sheets", needs=("cloud",)),
    Stage("identity", "mentions -> persons", ["identity", "--cards"], _identity_pending,
          "mentions and decisions", needs=("identity",)),
    Stage("gedcom", "family tree export (GEDCOM 5.5.1)", ["gedcom"], _gedcom_pending,
          "exports"),
    Stage("search-index", "full-text search over all layers",
          ["search-index", "--no-embed"], _search_pending, "indexes"),
]


def register(stage: Stage, after: str | None = None) -> None:
    """Add a stage (an extension), after the named one or at the end."""
    if any(s.name == stage.name for s in STAGES):
        raise ValueError(f"stage {stage.name!r} already exists")
    if after is None:
        STAGES.append(stage)
        return
    i = next((k for k, s in enumerate(STAGES) if s.name == after), None)
    if i is None:
        raise ValueError(f"no stage {after!r}")
    STAGES.insert(i + 1, stage)


def stage(name: str) -> Stage:
    for s in STAGES:
        if s.name == name:
            return s
    raise KeyError(f"no stage {name!r}; stages: {', '.join(s.name for s in STAGES)}")


# ------------------------------------------------------------ tools

def _need_kraken() -> str | None:
    exe = path("venv_kraken") / "bin" / "kraken"
    return None if exe.exists() else (f"Kraken ({exe} missing; see docs/TRAINING.md,"
                                      " then `metrikon models --download`)")


def _need_router() -> str | None:
    r = path("router")
    return None if r.exists() else f"a routing table ({r}; created by `metrikon init`)"


def _need_cloud() -> str | None:
    return None if cfg("cloud", "base_url", "") else (
        "a language model ([cloud] base_url in metrikon.toml)")


def _need_identity() -> str | None:
    import importlib.util
    return None if importlib.util.find_spec("splink") else (
        "the identity extra (pip install 'metrikon[identity]')")


NEEDS: dict[str, Callable[[], str | None]] = {
    "kraken": _need_kraken, "router": _need_router, "cloud": _need_cloud,
    "identity": _need_identity,
}


def missing_needs(st: Stage) -> list[str]:
    out = []
    for need in st.needs:
        check = NEEDS.get(need)
        msg = check() if check else None
        if msg:
            out.append(msg)
    return out


# ------------------------------------------------------------ status / run

def open_cards(conn) -> int:
    return _n(conn, "SELECT COUNT(*) FROM review_task WHERE state IN ('open','locked')")


def overview(conn) -> list[dict]:
    rows = []
    for st in STAGES:
        try:
            left = st.pending(conn)
            err = None
        except sqlite3.Error as exc:            # an older database without a table
            left, err = None, str(exc)
        rows.append({"stage": st, "left": left, "missing": missing_needs(st), "error": err})
    return rows


def print_status(conn, out=sys.stdout) -> int:
    def say(s=""):
        print(s, file=out)
    say(f"project   {PROJECT}  ({cfg('archive', 'name')})")
    docs = _n(conn, "SELECT COUNT(*) FROM document")
    say(f"scans     {docs} documents, {_n(conn, 'SELECT COUNT(*) FROM scan_pass')} pages,"
        f" {_n(conn, 'SELECT COUNT(*) FROM sheet')} sheets")
    if not docs:
        say("\nnext      metrikon add <folder | zip | PDF | images>")
        return 0
    say("")
    nxt = None
    for r in overview(conn):
        st, left = r["stage"], r["left"]
        if r["error"]:
            state = f"unknown ({r['error']})"
        elif left == 0:
            state = "up to date"
        else:
            state = f"{left} {st.unit} to do"
            if r["missing"]:
                state += f"  - needs {'; '.join(r['missing'])}"
            elif nxt is None and st.default:
                nxt = st
        say(f"  {st.name:<13} {state}")
    cards = open_cards(conn)
    say(f"\nreview    {cards} open cards" + ("  -> metrikon serve" if cards else ""))
    if nxt:
        say(f"next      metrikon run   (first due: metrikon {' '.join(nxt.argv)})")
    return 0


def run(conn, *, until: str | None = None, only: list[str] | None = None,
        dry_run: bool = False, queue_heavy: bool = False, out=sys.stdout) -> int:
    """Run every due stage in order. Returns a process exit code."""
    from .cli import main as cli_main

    def say(s=""):
        print(s, file=out, flush=True)

    names = {s.name for s in STAGES}
    for n in (only or []) + ([until] if until else []):
        if n not in names:
            say(f"no stage {n!r}; stages: {', '.join(s.name for s in STAGES)}")
            return 2
    ran = 0
    for st in STAGES:
        if only and st.name not in only:
            continue
        if not only and not st.default:
            continue
        left = st.pending(conn)
        if left == 0:
            say(f"- {st.name:<13} up to date")
        else:
            missing = missing_needs(st)
            if missing:
                say(f"- {st.name:<13} {left} {st.unit} waiting, skipped: needs {'; '.join(missing)}")
            elif dry_run:
                say(f"> {st.name:<13} would run `metrikon {' '.join(st.argv)}` ({left} {st.unit})")
            elif queue_heavy and st.job:
                from .remote import job_add
                say(f"> {st.name:<13} queued for the worker: {job_add(conn, st.job, 'run')}")
            else:
                say(f"> {st.name:<13} {st.title} ({left} {st.unit})")
                rc = cli_main(list(st.argv))
                if rc:
                    say(f"! {st.name} failed with exit code {rc}; fix it and run again")
                    return rc
                ran += 1
        if until and st.name == until:
            break
    if not dry_run:
        cli_main(["queue"])
    cards = open_cards(conn)
    say(f"\n{ran} stage(s) ran. Review: {cards} open cards"
        + ("  -> metrikon serve" if cards else "") + ". Run again after reviewing.")
    return 0
