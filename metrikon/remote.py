"""Distribution: data and web on the hub, heavy compute on a worker.

The hub is the single source of truth. It holds the database, the scans and
the web review queue, and that is where people make decisions. The worker
keeps no "working" database of its own: it claims a job from the queue on the
hub, takes a fresh snapshot of the database and data, computes (Kraken, models
on the GPU, a local VLM) and returns only MACHINE layers. Human decisions are
never overwritten on the way back -- not even if someone changed them while
the worker was computing.

Transport is SSH from the worker to the hub only. No new open port: the hub
never connects anywhere, the worker comes for work by itself, so the scheme
works even when the worker sits behind NAT or on a phone hotspot. This also
matters for security: the hub is usually reachable from the internet, and it
must not be able to start anything on the worker.

    on the hub:     metrikon job add segment      -- queue a job
    on the worker:  metrikon worker --loop        -- claim and run jobs

Configuration (``metrikon.toml``)::

    [remote]
    hub = "archivist@hub.example.org"   # or env METRIKON_HUB
    hub_dir = "/srv/metrikon"           # or env METRIKON_HUB_DIR

On a single machine none of this is needed: run the pipeline commands
directly.
"""
from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .config import cfg, path as cfg_path
from .config import CODE
from .db import DATA, ROOT, connect
from .sheetrows import SheetRows

# A host NAME, not an address: a home ISP changes the IP, and a DNS name is
# then the only thing that has to be fixed (and it is usually already fixed for
# the web queue anyway).
HUB = os.environ.get("METRIKON_HUB") or cfg("remote", "hub")
HUB_DIR = os.environ.get("METRIKON_HUB_DIR") or cfg("remote", "hub_dir")
# Python on the hub, relative to HUB_DIR (or absolute).
HUB_PYTHON = os.environ.get("METRIKON_HUB_PYTHON") or cfg("remote", "hub_python", ".venv/bin/python")
# Backwards-compatible aliases.
PI = HUB
PI_DIR = HUB_DIR

WORK = DATA / "remote"
WORK_DB = WORK / "archive.db"
# Data directories the computations need. thumbs is a cache and is not copied.
SYNC_DIRS = ["pages", "sheets", "lines", "seg", "guide", "htr"]


class HubNotConfigured(RuntimeError):
    """Hub/worker mode was requested but no hub is configured."""


def require_hub() -> None:
    if not HUB or not HUB_DIR:
        raise HubNotConfigured(
            "no hub configured: set [remote] hub and hub_dir in metrikon.toml"
            " (or METRIKON_HUB / METRIKON_HUB_DIR). On a single machine run the"
            " pipeline commands directly instead of using the job queue.")


def _ft(name: str) -> str:
    """Output directory of a fine-tuned adapter."""
    return str(cfg_path("models") / "ft" / name)


# Job kind -> (CLI command, machine tables to return, data dirs to return).
# Extra kinds can be declared in metrikon.toml without touching the code:
#
#   [remote.jobs.finetune-mine]
#   args = ["finetune", "--base", "trocr-kurrent", "--out", "models/ft/mine"]
#   tables = []
#   dirs = []
JOBS: dict[str, tuple[list[str], list[str], list[str]]] = {
    # "sheet" goes first: sheets cut out by split-sheet on the hub do not yet
    # exist in the worker's copy, and seg_line would fail on FOREIGN KEY
    # without them.
    "segment": (["segment"], ["sheet", "sheet_orientation", "seg_region", "seg_line"],
                ["seg", "lines"]),
    "segment-redecide": (["segment", "--redecide"],
                         ["sheet", "sheet_orientation", "seg_region", "seg_line"],
                         ["seg", "lines"]),
    "classify-rotated": (["classify", "--vlm-only", "--rotated"],
                         ["sheet_class_vlm", "sheet_class_final"], []),
    "classify-vlm": (["classify", "--vlm", "--vlm-all"],
                     ["sheet_class", "sheet_class_vlm", "sheet_class_final"], []),
    "templates": (["templates", "--verify"],
                  ["sheet_template_desc", "template_pair", "sheet_template"], []),
    "gt": (["gt"], ["review_task"], ["lines"]),
    # Second round of ground truth: half of the lines without a draft. Lines
    # without a draft are the only yardstick shared by all candidate engines,
    # and with a share of 0.2 there were too few of them per class to tell an
    # engine from chance.
    "gt-clean": (["gt", "--per-group", "20", "--no-draft-share", "0.5"],
                 ["review_task"], ["lines"]),
    # Block cards instead of single lines: a dozen adjacent lines of one page
    # per card. Line by line is too slow -- the overhead of getting into the
    # context is larger than the correction itself.
    "gt-blocks": (["blocks", "--groups", "latin-cursive,cyrillic-cursive",
                   "--blocks", "5", "--per-block", "12"],
                  ["review_task"], ["lines"]),
    "bench": (["bench"], [], ["htr"]),
    # Can plain interpolation upscaling rescue low-resolution scans? Measured,
    # not argued about.
    "bench-upscale": (["bench", "--variants", "raw,x2,x2-sharp,x3"], [], ["htr"]),
    # A local VLM through ollama is slow (tens of seconds per line), so first
    # only on raw images; the full run with variants only if it proves itself.
    "bench-vlm": (["bench", "--engines", "qwen3-vl", "--variants", "raw"], [], ["htr"]),
    "bench-small-vlm": (["bench", "--engines", "got-ocr2,florence2"], [], ["htr"]),
    "bench-ft": (["bench", "--engines", "trocr-pl-ft,trocr-kurrent-ft,trocr-ukr-ft",
                  "--variants", "raw"], [], ["htr"]),
    # LoRA fine-tuning on the archive's own ground truth. The held-out lines are
    # unavailable to the model by construction of the split (htr/finetune.py).
    # Epochs are an upper bound: early stopping on the held-out loss picks the
    # optimum, not a guess.
    "finetune-latin": (["finetune", "--base", "trocr-pl-metrical",
                        "--out", _ft("trocr-pl-ft"), "--epochs", "30"], [], ["lines"]),
    # Rank 8, not 16: Kurrent usually has far fewer lines, often from a few
    # hands, and spare capacity goes into memorisation.
    "finetune-kurrent": (["finetune", "--base", "trocr-kurrent",
                          "--out", _ft("trocr-kurrent-ft"),
                          "--group", "kurrent", "--rank", "8",
                          "--epochs", "60"], [], ["lines"]),
    "finetune-cyrillic": (["finetune", "--base", "trocr-ukr-rukopys",
                           "--out", _ft("trocr-ukr-ft"),
                           "--group", "cyrillic", "--rank", "8",
                           "--epochs", "40"], [], ["lines"]),
    # Same, plus model-made labels (pseudo_label) added to the training split.
    # A separate adapter next to the plain one: replace it only if the bench
    # on clean human lines says it is better.
    "finetune-latin-pseudo": (["finetune", "--base", "trocr-pl-metrical",
                               "--out", _ft("trocr-pl-ft-pseudo"),
                               "--epochs", "30", "--pseudo"], [], []),
    # Hyper-parameter search. Nothing is returned: a sweep creates no lines,
    # its summary is in the job log.
    "sweep-latin": (["finetune", "--base", "trocr-pl-metrical",
                     "--out", _ft("trocr-pl-ft"), "--epochs", "30", "--sweep"], [], []),
    "sweep-kurrent": (["finetune", "--base", "trocr-kurrent",
                       "--out", _ft("trocr-kurrent-ft"), "--group", "kurrent",
                       "--epochs", "60", "--sweep"], [], []),
    "sweep-cyrillic": (["finetune", "--base", "trocr-ukr-rukopys",
                        "--out", _ft("trocr-ukr-ft"), "--group", "cyrillic",
                        "--epochs", "40", "--sweep"], [], []),
    # Full run. Resumable: lines already read are skipped, so a run broken by
    # the worker sleeping or by the network is caught up by running it again.
    "htr": (["htr"], ["line_text"], ["htr"]),
    "htr-probe": (["htr", "--limit", "300"], ["line_text"], ["htr"]),
    # Re-read the handwritten classes with fine-tuned models. --redo, because
    # the lines were already read by the old engine and would be skipped.
    "htr-redo-hand": (["htr", "--redo", "--kinds", "latin-cursive,kurrent,cyrillic-cursive"],
                      ["line_text"], ["htr"]),
    # Second hypothesis + agreement estimate. Returns the layer itself and the
    # updated line_text (agreement, second_engine). Where two engines agree
    # the error against ground truth is several times lower than where they
    # disagree, so agreement is a free confidence estimate for later stages.
    "htr-second": (["htr", "--second"], ["line_hypothesis", "line_text"], ["htr"]),
    "htr-second-probe": (["htr", "--second", "--limit", "300"],
                         ["line_hypothesis", "line_text"], ["htr"]),
    "htr-second-hand": (["htr", "--second", "--kinds",
                         "latin-cursive,kurrent,cyrillic-cursive"],
                        ["line_hypothesis", "line_text"], ["htr"]),
    # Which predicts the true CER better: the model's own confidence or the
    # agreement of two engines. Both measured on the same ground-truth lines.
    "confidence": (["confidence", "--kind", "latin-cursive", "--engine", "trocr-pl-ft"],
                   [], ["htr"]),
    # Can the VLM name the class of a SINGLE line? Checked against operator
    # labels before letting the model loose on every line.
    "lineclass": (["lineclass"], [], ["htr"]),
    # Facts. Probe first: a small sample shows whether the model keeps the
    # grounding rule at all and how many fields are rejected -- instead of
    # finding a prompt flaw after hours.
    "facts-probe": (["facts", "--limit", "40"], ["fact", "fact_run"], []),
    "facts": (["facts"], ["fact", "fact_run"], []),
    # After every HTR re-run the line text changes and the grounding silently
    # goes stale. facts without --redo takes only sheets not parsed yet;
    # afterwards facts-reground removes old facts that are no longer in the
    # new text (UNIQUE prevents duplicates of those that matched).
    "facts-redo": (["facts", "--redo"], ["fact", "fact_run"], []),
    "facts-reground": (["facts", "--reground", "--drop"], ["fact"], []),
    # Normalised layer and translation. Probe first again: a few sheets show
    # how many lines the edit limit rejects and whether numbers survive.
    "layers-probe": (["layers", "--limit", "15"], ["line_norm", "sheet_translation"], []),
    "layers": (["layers"], ["line_norm", "sheet_translation"], []),
    # Heavy models are downloaded onto the worker; no hub data needed.
    "download-models": (["models", "--download"], [], []),
    # Cleanup on the worker: base models that lost the bench, sweep directories
    # and caches of stale weight versions. Bases that existing adapters depend
    # on are protected -- without them a fine-tuned model will not load.
    # Order matters: prune first, then push the rest to the hub, otherwise the
    # mirror would receive what was just declared useless.
    "prune-dry": (["models", "--prune"], [], []),
    "prune-models": (["models", "--prune-apply"], [], []),
    "push-models": (["models", "--push-to-hub"], [], []),
}
JOBS.update({kind: (list(spec.get("args", [])), list(spec.get("tables", [])),
                     list(spec.get("dirs", [])))
             for kind, spec in (cfg("remote", "jobs", {}) or {}).items()})
# Jobs that need no data from the hub.
NO_PULL = {"download-models"}

# The hub holds the canonical checkout of the code; a worker that is a pure
# executor mirrors it, so that a job is never computed by older code than the
# hub expects. Data, models and environments are not part of this. config/
# goes too: router.toml decides which engine reads which line, and a full HTR
# run without it fails. Off by default ([remote] pull_code): rsync --delete
# would overwrite a worker that is also a development checkout.
CODE_ITEMS = ["metrikon", "tests", "deploy", "docs", "config",
              "pyproject.toml", "README.md"]
CODE_FILES = {"pyproject.toml", "README.md"}
CODE_PULL_EVERY = 300
PULL_CODE = bool(cfg("remote", "pull_code", False))
AGENTS = ["org.metrikon.mirror", "org.metrikon.sync"]

# Rows on the hub that a returned result must never touch: human decisions.
PROTECT = {
    "sheet_class_final": "origin = 'human'",
    "sheet_class": "source = 'human'",
    "sheet_orientation": "source = 'human'",
    # Text transcribed by a person (htr/human.py) or curated by hand: the
    # worker's snapshot must not bring back a machine reading in its place.
    "line_text": "(engine = 'human' OR engine LIKE 'curated:%')",
}
# Tables where recomputing a sheet replaces ALL of its rows (otherwise stale
# leftovers remain), except those that did not change: text hangs on them (sheetrows.py).
REPLACE_BY_SHEET = {"seg_line", "seg_region"}
# Purely machine layers that the worker returns whole: the worker's copy is the
# complete truth, so the hub table is replaced, not appended to. Otherwise
# rows that dropped out of the normalisation gates would stay on the hub
# forever, and facts that facts-reground deleted on the worker would stay
# "valid" on the hub.
REPLACE_ALL = {"line_norm", "sheet_translation", "fact"}


def worker_name() -> str:
    return cfg("remote", "worker_name", "") or socket.gethostname()


# ---------------------------------------------------------------- shared

def _ssh(cmd: str, check: bool = True, capture: bool = True,
         timeout: int = 120) -> str:
    """SSH with an OVERALL timeout, not just a connect timeout.

    ConnectTimeout only guards the handshake. If the connection is established
    and then freezes -- routine on a mobile link -- subprocess.run would wait
    forever. Progress pushes are called synchronously from the loop that reads
    the job output, so one hung SSH would silence progress FOREVER: training
    would carry on while the hub showed an old epoch and declared the worker
    dead.

    ServerAlive* kills half-dead connections from the client side; timeout is
    the last resort when even that does not fire.
    """
    require_hub()
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
                            HUB, cmd],
                           capture_output=capture, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ssh {cmd!r}: hung for more than {timeout} s") from exc
    if check and r.returncode != 0:
        raise RuntimeError(f"ssh {cmd!r}: {(r.stderr or '')[-800:]}")
    return r.stdout if capture else ""


def _hub_cli(args: str) -> str:
    return _ssh(f"cd {shlex.quote(HUB_DIR)} && {shlex.quote(HUB_PYTHON)}"
                f" -m metrikon.cli {args}")


_pi_cli = _hub_cli   # backwards-compatible alias


def _rsync(src: str, dst: str, attempts: int = 5) -> None:
    """Transfer with retries: the worker is often on a flaky or mobile link.

    Without retries one minute without network could cost a whole computation:
    a job computed to the end and then failed on RETURNING the results when
    SSH to the hub dropped -- the work was done and thrown away.

    --partial keeps what was half-transferred, so a retry catches up instead of
    starting over. The pause grows: a mobile network usually comes back within
    minutes, not seconds.
    """
    if src.startswith(f"{HUB}:") or dst.startswith(f"{HUB}:"):
        require_hub()
    last = ""
    for i in range(attempts):
        # --timeout: rsync gives up by itself if no DATA flows for that many
        # seconds. That, not an overall limit: an honest transfer of several GB
        # takes an hour and must not be cut, while a hung one moves no bytes at
        # all and would otherwise wait forever (the same bug as in _ssh).
        r = subprocess.run(["rsync", "-a", "--partial", "--timeout=180", "-e",
                            "ssh -o BatchMode=yes -o ConnectTimeout=30"
                            " -o ServerAliveInterval=15 -o ServerAliveCountMax=4",
                            src, dst],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return
        last = r.stderr[-800:]
        if i < attempts - 1:
            time.sleep(min(20 * 2 ** i, 300))
    raise RuntimeError(f"rsync {src} -> {dst} ({attempts} attempts): {last}")


def snapshot(dst: Path) -> None:
    """Consistent copy of the database without stopping the web queue (SQLite backup API)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    src = connect()
    out = sqlite3.connect(tmp)
    src.backup(out)
    out.close()
    src.close()
    tmp.replace(dst)


# ---------------------------------------------------------------- queue (on the hub)

def job_add(conn: sqlite3.Connection, kind: str, note: str | None = None,
            priority: int = 0) -> int:
    if kind not in JOBS:
        raise KeyError(f"unknown job kind: {kind}; available: {', '.join(JOBS)}")
    cur = conn.execute("INSERT INTO compute_job (kind, note, priority)"
                       " VALUES (?, ?, ?)", (kind, note, priority))
    conn.commit()
    return cur.lastrowid


def worker_ping(conn: sqlite3.Connection, worker: str) -> None:
    """Worker heartbeat. Called from job_claim: the worker calls claim every
    time, even when the queue is empty, so no other request is needed."""
    conn.execute("INSERT INTO worker_seen (worker, seen_at)"
                 " VALUES (?, datetime('now','localtime'))"
                 " ON CONFLICT(worker) DO UPDATE SET seen_at = excluded.seen_at", (worker,))
    conn.commit()


def job_progress(conn: sqlite3.Connection, job_id: int, text: str,
                 worker: str | None = None) -> str:
    """Store progress and RETURN 'ABORT' if the owner cancelled the job.

    Cancellation travels exactly this way because there is no other: the hub
    cannot start a command on the worker and must not -- it is exposed to the
    internet. So the worker asks every twenty seconds whether it is still
    wanted.
    """
    conn.execute("UPDATE compute_job SET progress = ?,"
                 " progress_at = datetime('now','localtime') WHERE id = ?",
                 (text[:500], job_id))
    if worker:
        worker_ping(conn, worker)
    conn.commit()
    try:
        r = conn.execute("SELECT value FROM setting WHERE key = 'compute_abort'").fetchone()
    except sqlite3.OperationalError:
        return ""
    return "ABORT" if r and r[0] in ("1", str(job_id)) else ""


def paused(conn: sqlite3.Connection) -> bool:
    try:
        r = conn.execute("SELECT value FROM setting WHERE key = 'compute_paused'").fetchone()
    except sqlite3.OperationalError:      # database of an older version
        return False
    return bool(r and r[0] == "1")


def job_claim(conn: sqlite3.Connection, worker: str) -> dict | None:
    # Heartbeat BEFORE the pause check: a paused worker must still look alive,
    # otherwise the interface would show it as gone.
    worker_ping(conn, worker)
    # Pause only stops HANDING OUT new jobs. What is already running finishes:
    # killing a multi-hour fine-tune with one click would be too easy, and
    # restoring it would not.
    if paused(conn):
        return None
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT * FROM compute_job WHERE state = 'queued'"
                       # Higher = earlier; equal priority = by time, i.e. a
                       # plain FIFO queue.
                       " ORDER BY priority DESC, id LIMIT 1").fetchone()
    if row is None:
        conn.execute("COMMIT")
        return None
    conn.execute("UPDATE compute_job SET state='running', worker=?,"
                 " started_at=datetime('now','localtime') WHERE id=?", (worker, row["id"]))
    conn.execute("COMMIT")
    return dict(row)


def job_finish(conn: sqlite3.Connection, job_id: int, state: str, log: str = "") -> None:
    if state == "queued":
        # Stopped by the owner: back to the queue with the same priority. The
        # log is kept -- it shows how far the job got.
        conn.execute("UPDATE compute_job SET state='queued', worker=NULL, started_at=NULL,"
                     " finished_at=NULL, progress='stopped by owner, waiting in queue',"
                     " log=? WHERE id=?", (log[-20000:], job_id))
        conn.commit()
        return
    conn.execute("UPDATE compute_job SET state=?, log=?, finished_at=datetime('now','localtime')"
                 " WHERE id=?", (state, log[-20000:], job_id))
    conn.commit()


# ---------------------------------------------------------------- returning results

def _blob_out(value):
    """JSON has no bytes (sheet_template_desc.vec)."""
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    raise TypeError(f"{type(value).__name__} in a result table")


def _blob_in(obj: dict):
    return base64.b64decode(obj["base64"]) if list(obj) == ["base64"] else obj


def export_results(db_path: Path, tables: list[str], since_task_id: int, out: Path) -> dict:
    """Machine tables of the working copy -> JSON to import on the hub."""
    from .assemble import StitchedSheets
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    # Which passes the images were made of that the results are about: see SheetsHere.
    payload: dict = {"passes": StitchedSheets(c).images(), "tables": {}}
    for t in tables:
        ddl = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                        (t,)).fetchone()
        if ddl is None:
            continue
        if t == "review_task":
            # Only cards created by this job; the state of the queue on the hub
            # belongs to people.
            rows = c.execute("SELECT kind, target, payload, leverage FROM review_task"
                             " WHERE id > ?", (since_task_id,)).fetchall()
        else:
            rows = c.execute(f"SELECT * FROM {t}").fetchall()
        payload["tables"][t] = {"ddl": ddl["sql"], "rows": [dict(r) for r in rows]}
    out.write_text(json.dumps(payload, ensure_ascii=False, default=_blob_out))
    return {t: len(v["rows"]) for t, v in payload["tables"].items()}


class SheetsHere:
    """Which sheets of a worker's copy are still the same sheets here.

    While a worker computes, people merge, fold and split sheets. A sheet is another one now if
    its passes are on another sheet, or if the sheet with its id shows other passes. What the
    worker sends about it has no place here; a sheet whose passes are on none is new.
    """

    def __init__(self, conn: sqlite3.Connection, passes: dict[str, list[str]]):
        from .assemble import StitchedSheets
        self.conn, self.passes = conn, passes
        self.images = StitchedSheets(conn).images()
        self.placed = {r[0] for r in conn.execute("SELECT scan_pass_id FROM sheet_pass")}

    def replaced(self, sheet: str) -> bool:
        if sheet in self.images:
            return self.passes.get(sheet, self.images[sheet]) != self.images[sheet]
        # A page that was never stitched has the id of its pass.
        return bool(self.placed.intersection(self.passes.get(sheet) or [sheet]))

    def add(self, rows: list[dict]) -> int:
        """Insert the new sheets. Never REPLACE: that would cascade-delete everything that
        depends on a sheet."""
        added = 0
        for r in rows:
            if r["id"] in self.images or self.replaced(r["id"]):
                continue
            try:
                self.conn.execute(f"INSERT INTO sheet ({', '.join(r)})"
                                  f" VALUES ({', '.join(':' + c for c in r)})", r)
            except sqlite3.IntegrityError:      # its document or its place is gone
                continue
            self.images[r["id"]] = self.passes.get(r["id"], [])
            added += 1
        return added

    def fitting(self, table: str, rows: list[dict]) -> list[dict]:
        """Rows whose sheet, line or other parent is the same one here."""
        if table == "sheet":
            return [r for r in rows if r["id"] in self.images and not self.replaced(r["id"])]
        if table == "review_task":
            lines = self._ids("seg_line", "id")
            return [r for r in rows if self._lines_asked_about(r["payload"]) <= lines]
        for fk in self.conn.execute(f"PRAGMA foreign_key_list({table})").fetchall():
            col, here = fk["from"], self._ids(fk["table"], fk["to"] or "id")
            rows = [r for r in rows if r.get(col) is None or r[col] in here]
        return rows

    def _ids(self, parent: str, column: str) -> set:
        here = {r[0] for r in self.conn.execute(f"SELECT {column} FROM {parent}")}
        if parent == "sheet":
            return {s for s in here if not self.replaced(s)}
        if parent == "seg_line":                # an id is {sheet}/l{number}
            return {i for i in here if not self.replaced(i.rsplit("/", 1)[0])}
        return here

    @staticmethod
    def _lines_asked_about(payload: str) -> set[str]:
        card = json.loads(payload)
        return {x["line_id"] for x in [card, *(card.get("lines") or [])] if x.get("line_id")}


def import_results(conn: sqlite3.Connection, path: Path) -> dict:
    """On the hub: merge machine layers without touching human decisions. Rows about sheets that
    people merged, folded or split during the job are left out and counted under ``skipped``."""
    from .apply import apply_check_cards
    from .segment import drop_raw
    data = json.loads(path.read_text(), object_hook=_blob_in)
    rotations = {r["sheet_id"]: r["rotate_cw"]
                 for r in data["tables"].get("sheet_orientation", {}).get("rows", [])}
    stats: dict = {}
    skipped: dict[str, int] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        here = SheetsHere(conn, data.get("passes", {}))
        for t, block in data["tables"].items():
            rows = block["rows"]
            conn.execute(block["ddl"].replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1))
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
            for col in (rows[0].keys() if rows else []):
                if col not in have:
                    conn.execute(f"ALTER TABLE {t} ADD COLUMN {col}")
            if t == "sheet":
                stats[t] = {"inserted": here.add(rows)}
            sent, rows = len(rows), here.fitting(t, rows)
            if sent > len(rows):
                skipped[t] = sent - len(rows)
            if t == "sheet":
                continue
            if t == "review_task":
                cur = conn.executemany(
                    "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                    " VALUES (:kind, :target, :payload, :leverage)", rows)
                stats[t] = {"inserted": cur.rowcount}
                continue
            pk = [r[1] for r in sorted(conn.execute(f"PRAGMA table_info({t})"),
                                       key=lambda r: r[5]) if r[5]]
            protected: set = set()
            if t in PROTECT and pk:
                protected = {tuple(r) for r in conn.execute(
                    f"SELECT {', '.join(pk)} FROM {t} WHERE {PROTECT[t]}")}
            if t in REPLACE_ALL:
                conn.execute(f"DELETE FROM {t}")
            if t in REPLACE_BY_SHEET:
                # Lines are coordinates in the upright image. A sheet that a person
                # turned while the worker was computing keeps its own.
                turned = {sheet for sheet, deg in conn.execute(
                    "SELECT sheet_id, rotate_cw FROM sheet_orientation")
                    if rotations.get(sheet, deg) != deg}
                stats[t] = SheetRows(conn, t).replace(
                    [r for r in rows if r["sheet_id"] not in turned])
                continue
            keep = [r for r in rows if not pk or tuple(r[k] for k in pk) not in protected]
            if keep:
                cols = list(keep[0].keys())
                conn.executemany(
                    f"INSERT OR REPLACE INTO {t} ({', '.join(cols)})"
                    f" VALUES ({', '.join(':' + c for c in cols)})", keep)
            stats[t] = {"written": len(keep), "protected_skipped": len(rows) - len(keep)}
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    if "seg_line" in data["tables"]:
        for sheet in data.get("passes", {}):
            if sheet in here.images and here.replaced(sheet):
                drop_raw(sheet)         # the files came back before the tables
    if REPLACE_ALL & set(data["tables"]):
        apply_check_cards(conn)         # answers given during the job went with the old rows
    if skipped:
        stats["skipped"] = skipped
        stats["note"] = ("rows about sheets that were merged, folded or split here during the"
                         " job were left out")
    return stats


# ---------------------------------------------------------------- worker side

def pull(progress=print) -> int:
    """Fresh copy of the database and data from the hub. Returns max(review_task.id) of the copy."""
    WORK.mkdir(parents=True, exist_ok=True)
    progress("snapshot of the hub database...")
    _hub_cli("snapshot data/remote-snapshot.db")
    _rsync(f"{HUB}:{HUB_DIR}/data/remote-snapshot.db", str(WORK_DB))
    for p in (WORK_DB.with_name(WORK_DB.name + "-wal"), WORK_DB.with_name(WORK_DB.name + "-shm")):
        p.unlink(missing_ok=True)
    for d in SYNC_DIRS:
        progress(f"data: {d}...")
        (DATA / d).mkdir(parents=True, exist_ok=True)
        _rsync(f"{HUB}:{HUB_DIR}/data/{d}/", str(DATA / d) + "/")
    c = sqlite3.connect(WORK_DB)
    top = c.execute("SELECT COALESCE(MAX(id), 0) FROM review_task").fetchone()[0]
    c.close()
    return top


def pull_code(progress=print) -> bool:
    """Mirror the code from the hub. True if anything changed."""
    require_hub()
    changed = False
    for item in CODE_ITEMS:
        is_dir = item not in CODE_FILES
        src = f"{HUB}:{HUB_DIR}/{item}" + ("/" if is_dir else "")
        # The routing table and gazetteer belong to the project; the rest is code.
        base = ROOT if item == "config" else CODE
        dst = str(base / item) + ("/" if is_dir else "")
        args = ["rsync", "-a", "-i", "--exclude", "__pycache__",
                "-e", "ssh -o BatchMode=yes -o ConnectTimeout=20"]
        if is_dir:
            args.append("--delete")
            (base / item).mkdir(exist_ok=True)
        r = subprocess.run(args + [src, dst], capture_output=True, text=True)
        if r.returncode not in (0, 23):        # 23: the file does not exist on the hub yet
            raise RuntimeError(f"code {item}: {r.stderr[-300:]}")
        if any(line[:1] in (">", "c") or line.startswith("*deleting")
               for line in r.stdout.splitlines()):
            changed = True
    if changed:
        progress("code updated from the hub")
    return changed


def restart_agents() -> None:
    """Restart the companion services (mirror, sync) so they run the new code.

    Only for launchd (macOS workers, deploy/worker/*.plist). Elsewhere the
    worker simply exits and its supervisor (systemd, a shell loop) restarts
    the services it manages.
    """
    if not shutil.which("launchctl"):
        return
    uid = os.getuid()
    for label in AGENTS:
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"],
                       capture_output=True)


class PullFailed(RuntimeError):
    """Data from the hub did not arrive -- the computation never started."""


# How many times in a row a job may fail to pull its data before it is
# declared failed. Worker networks drop regularly, and such jobs computed
# nothing yet received "failed" and had to be restarted by hand. Endless
# requeueing is not an option either: with rsync broken for good the job
# would go round in circles unnoticed.
PULL_RETRIES = 3

# Progress lines starting with this prefix mark a stage change and are always
# pushed to the hub, regardless of the rate limit.
STAGE = "compute: "


def run_job(job: dict, progress=print, abort: list | None = None) -> tuple[str, str]:
    args, tables, dirs = JOBS[job["kind"]]
    if job["kind"] in NO_PULL:
        env = dict(os.environ)
        r = subprocess.run([sys.executable, "-m", "metrikon.cli", *args], cwd=ROOT, env=env,
                           capture_output=True, text=True)
        return ("done" if r.returncode == 0 else "failed"), (r.stdout + "\n" + r.stderr)[-20000:]
    try:
        top = pull(progress)
    except Exception as exc:
        raise PullFailed(f"{type(exc).__name__}: {exc}") from exc
    progress(STAGE + " ".join(args))
    # PYTHONUNBUFFERED: otherwise prints without flush=True (e.g. "weights not
    # here, fetching from the hub") sit in a buffer, and the job shows only its
    # stage line for an hour while it is actually downloading gigabytes.
    env = dict(os.environ, METRIKON_DB=str(WORK_DB), PYTHONUNBUFFERED="1")
    # Streamed, not capture_output: a full run takes hours, and captured output
    # would only arrive at the end. The owner would stare at a frozen screen,
    # and the heartbeat, refreshed only by job claim, would show the worker as
    # dead the whole time.
    proc = subprocess.Popen([sys.executable, "-m", "metrikon.cli", *args], cwd=ROOT,
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    out: list[str] = []
    stop = _heartbeat(progress, proc, abort)
    try:
        for line in proc.stdout:
            out.append(line)
            line = line.rstrip()
            if line:
                progress(line)
            if abort and abort[0]:
                break
    finally:
        stop()
    if abort and abort[0]:
        progress("cancelled by owner - stopping the computation")
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        # Stopped by the owner is not a failure: the job goes back to the queue
        # (the button also pauses the queue, so it will not restart at once).
        # Whatever was computed before the stop is returned to the hub: runs
        # that can resume (layers, HTR, sweeps) then do not start over.
        log = "".join(out)[-20000:] + "\nstopped by owner - returning to the queue"
        try:
            log += _return_results(job, tables, dirs, top, progress)
        except Exception as exc:
            log += f"\npartial result not returned: {exc}"
        return "queued", log[-20000:]
    proc.wait()
    log = "".join(out)[-20000:]
    if proc.returncode != 0:
        # A negative code means killed by a signal (-9: most likely the OS
        # reclaimed memory). Without this line such a failure looked like a
        # normal exit in the middle of an epoch.
        return "failed", log + f"\nprocess exited with code {proc.returncode}"
    # The computation is already done, so a network failure here must not eat
    # the log: a two-day sweep otherwise arrives on the hub as a single rsync
    # error line without its summary.
    try:
        log += _return_results(job, tables, dirs, top, progress)
    except Exception as exc:
        return "failed", (log + "\n\ncomputation finished, but returning the results"
                          f" to the hub failed: {exc}")[-20000:]
    return "done", log


def _return_results(job: dict, tables: list[str], dirs: list[str], top: int,
                    progress=print) -> str:
    """Files and machine tables of the working copy -> hub. Returns lines for the log."""
    log = ""
    for d in dirs:
        progress(f"returning files: {d}...")
        _rsync(str(DATA / d) + "/", f"{HUB}:{HUB_DIR}/data/{d}/")
    if tables:
        out = WORK / f"job-{job['id']}.json"
        counts = export_results(WORK_DB, tables, top, out)
        progress(f"returning tables: {counts}")
        _rsync(str(out), f"{HUB}:{HUB_DIR}/data/remote-job-{job['id']}.json")
        res = _hub_cli(f"import-results data/remote-job-{job['id']}.json")
        log += "\nimport on hub: " + res.strip()
        # The worker's local copy gets the machine layers too (see sync.py).
        log += "\nimport locally: " + str(import_results(connect(), out))
    return log


def _finish_remote(job_id: int, state: str, log: str, progress=print) -> None:
    """Report the job to the hub. Without network: wait and retry, never lose the result."""
    tmp = WORK / f"job-{job_id}.log"
    WORK.mkdir(parents=True, exist_ok=True)
    tmp.write_text(log)
    while True:
        try:
            _rsync(str(tmp), f"{HUB}:{HUB_DIR}/data/remote-job-{job_id}.log")
            _hub_cli(f"job finish {job_id} {state} --log-file data/remote-job-{job_id}.log")
            return
        except Exception as exc:
            progress(f"report for #{job_id} not delivered ({str(exc)[:100]}), retry in 60 s")
            time.sleep(60)


HEARTBEAT_S = 60


def _heartbeat(progress, proc, abort):
    """Heartbeat during a silent computation. Returns a stop function.

    The worker heartbeat and the cancel flag used to travel only together with
    a progress line. A second HTR pass is silent for minutes between batches,
    and then the interface showed the worker as last seen many minutes ago
    while the Stop button waited for the next line. Now the last line is
    repeated once a minute, and if a cancel arrived the process is terminated
    without waiting for output.
    """
    import threading
    halt = threading.Event()
    beat = getattr(progress, "beat", None)
    if beat is None:
        return halt.set

    def run():
        while not halt.wait(HEARTBEAT_S):
            beat()
            if abort and abort[0] and proc.poll() is None:
                proc.terminate()
                return
    threading.Thread(target=run, daemon=True).start()
    return halt.set


def _reporting_progress(job_id: int, progress, abort: list, every: int = 20):
    """Wrapper around progress: prints as usual and pushes the line to the hub.

    Every push is an SSH call, hence the interval: otherwise an engine that
    reports every line would cause a connection storm. Delivery failures are
    silent -- progress is for display only and must not fail the job.
    """
    last = [0.0]
    last_text = [""]
    name = worker_name()

    def send(text: str) -> None:
        last[0] = time.time()
        try:
            # The same call refreshes the worker heartbeat (otherwise a long job
            # never calls job claim and the worker looks dead) and brings back
            # the cancel flag: the hub cannot kill a process on the worker (and
            # must not -- it is exposed to the internet), so the only way is
            # for the worker to ask whether it is still wanted.
            r = _hub_cli(f"job progress {job_id} {shlex.quote(text[:500])}"
                         f" --worker {shlex.quote(name)}")
            if "ABORT" in (r or ""):
                abort[0] = True
        except Exception:
            pass

    def beat() -> None:
        if last_text[0] and time.time() - last[0] >= every:
            send(last_text[0])

    def out(*a):
        progress(*a)
        text = " ".join(str(x) for x in a).strip()
        if text:
            last_text[0] = text
        # A stage change ("compute: ...") is always sent: otherwise it drowned
        # in the 20-second interval after "snapshot", and the hub kept showing
        # the snapshot step long after the computation had started.
        if not text or (time.time() - last[0] < every and not text.startswith(STAGE)):
            return
        send(text)
    out.beat = beat
    return out


def worker(loop: bool, interval: int, progress=print) -> int:
    try:
        require_hub()
    except HubNotConfigured as exc:
        progress(str(exc))
        return 2
    name = worker_name()
    last_code = 0.0
    recovered = False
    pull_fails: dict[int, int] = {}
    while True:
        if not recovered:
            # After a crash or reboot of the worker, jobs may remain "running"
            # under this worker's name forever. Put them back in the queue.
            try:
                out = _hub_cli(f"job requeue {shlex.quote(name)}").strip().splitlines()
                recovered = True
                if out and out[-1] not in ("0", ""):
                    progress(f"stale jobs returned to the queue: {out[-1]}")
            except Exception as exc:
                # The exception name alone says nothing: the worker would log
                # "RuntimeError" for an hour while the cause (host key,
                # network) stayed invisible.
                progress(f"hub unreachable ({type(exc).__name__}: {str(exc)[-200:]}),"
                         f" waiting {interval} s")
                time.sleep(interval)
                continue
        if PULL_CODE and loop and time.time() - last_code >= CODE_PULL_EVERY:
            last_code = time.time()
            try:
                if pull_code(progress):
                    # Mirror and sync restart with the new code; the worker
                    # itself exits and its supervisor (launchd KeepAlive,
                    # systemd Restart=) brings it back with the new code.
                    restart_agents()
                    return 0
            except Exception as exc:
                progress(f"code not pulled: {type(exc).__name__}: {str(exc)[:160]}")
        # Take the last line: libraries like to print warnings to stdout.
        try:
            lines = [x for x in _hub_cli(f"job claim {shlex.quote(name)}").splitlines()
                     if x.strip()]
        except Exception as exc:   # network gone -- normal on a mobile link
            progress(f"[{datetime.now():%H:%M}] hub unreachable: {str(exc)[-120:]}")
            if not loop:
                return 1
            time.sleep(interval)
            continue
        raw = lines[-1] if lines else ""
        job = json.loads(raw) if raw.startswith("{") else None
        if job:
            progress(f"[{datetime.now():%H:%M}] job #{job['id']} {job['kind']}")
            # Code is pulled every CODE_PULL_EVERY seconds, so between an edit on
            # the hub and the pull there is a window in which a job would run on
            # old code. The quiet case is the worst: a bench computed with an old
            # formula, unnoticed. So check once more right before computing.
            try:
                if PULL_CODE and loop and pull_code(progress):
                    progress("  code changed - returning the job to the queue")
                    _hub_cli(f"job requeue {shlex.quote(name)}")
                    restart_agents()
                    return 0
            except Exception as exc:
                progress(f"  code check failed: {type(exc).__name__}")
            try:
                abort = [False]
                state, log = run_job(job, _reporting_progress(job["id"], progress, abort),
                                     abort)
            except PullFailed as exc:
                n = pull_fails[job["id"]] = pull_fails.get(job["id"], 0) + 1
                if n < PULL_RETRIES:
                    progress(f"  data not pulled ({str(exc)[-120:]}); returning to the queue,"
                             f" attempt {n}/{PULL_RETRIES}")
                    while True:      # can only requeue once the hub is visible again
                        try:
                            _hub_cli(f"job requeue {shlex.quote(name)}")
                            break
                        except Exception:
                            time.sleep(interval)
                    time.sleep(interval)
                    continue
                state, log = "failed", f"data not pulled {n} times in a row: {exc}"
            except Exception as exc:  # network, rsync, import -- the job must not hang in "running"
                state, log = "failed", f"{type(exc).__name__}: {exc}"
            _finish_remote(job["id"], state, log, progress)
            progress(f"  -> {state}")
            continue
        if not loop:
            return 0
        time.sleep(interval)
