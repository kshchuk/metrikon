"""Two-way sync of human decisions: a worker's local copy <-> the hub.

Why. A reviewer may work on a local mirror of the review queue (on the
worker) when the network is poor or absent, while others review on the hub
through the public site. Both copies must see each other's decisions.

What is synced. Only what people create, and the cards they answer:
- review_task -- by (kind, target); missing cards are created;
- review_decision -- by global uid (see db.migrate); the insert is idempotent,
  so a repeated transfer after a dropped connection duplicates nothing.
Derived state (card state, human classes, orientation) is RECOMPUTED by each
side from the synced decisions, never copied -- that way the two copies
cannot drift apart.

Who is "last". Both sides pick the effective decision by the time it was
made (decided_at), not by local id: a hub decision imported on the worker
gets a larger id there even though it was made earlier.

Conflicts. If two people answered the same card on different sides, both
decisions are kept and the later one wins. For transcription cards this is
even useful: two independent readings of one line show how well readers agree.

Transport. Always initiated by the worker (the hub cannot reach it): one SSH
call delivers the worker's changes and fetches the hub's. The worker keeps
the counters of what was transferred.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime

from .db import DATA, connect


# ---------------------------------------------------------------- both sides

def _get(conn, key: str, default: int = 0) -> int:
    r = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return int(r[0]) if r else default


def _set(conn, key: str, value: int) -> None:
    conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, str(value)))


def export_changes(conn: sqlite3.Connection, since_decision: int, since_task: int) -> dict:
    top_d = conn.execute("SELECT COALESCE(MAX(id), 0) FROM review_decision").fetchone()[0]
    top_t = conn.execute("SELECT COALESCE(MAX(id), 0) FROM review_task").fetchone()[0]
    decisions = [dict(r) for r in conn.execute(
        "SELECT d.uid, t.kind, t.target, d.reviewer, d.verdict, d.unsure, d.note, d.decided_at"
        "  FROM review_decision d JOIN review_task t ON t.id = d.task_id"
        " WHERE d.id > ? AND d.id <= ? ORDER BY d.id", (since_decision, top_d))]
    tasks = {(r["kind"], r["target"]): dict(r) for r in conn.execute(
        "SELECT kind, target, payload, leverage, created_at FROM review_task"
        " WHERE id > ? AND id <= ?", (since_task, top_t))}
    # A card that was answered must exist on the other side -- add it even if old.
    for d in decisions:
        key = (d["kind"], d["target"])
        if key not in tasks:
            r = conn.execute("SELECT kind, target, payload, leverage, created_at FROM review_task"
                             " WHERE kind = ? AND target = ?", key).fetchone()
            if r:
                tasks[key] = dict(r)
    return {"tasks": list(tasks.values()), "decisions": decisions,
            "max_decision": top_d, "max_task": top_t}


def import_changes(conn: sqlite3.Connection, payload: dict) -> dict:
    """Merge the other side's changes and recompute derived state."""
    from .apply import apply_check_cards, apply_class_decisions

    stats = {"tasks": 0, "decisions": 0}
    affected: dict[int, tuple[str, str]] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for t in payload.get("tasks", []):
            cur = conn.execute(
                "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage, created_at)"
                " VALUES (:kind, :target, :payload, :leverage, :created_at)", t)
            stats["tasks"] += cur.rowcount
        for d in payload.get("decisions", []):
            row = conn.execute("SELECT id FROM review_task WHERE kind = ? AND target = ?",
                               (d["kind"], d["target"])).fetchone()
            if row is None:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO review_decision (task_id, uid, reviewer, verdict, unsure,"
                " note, decided_at) VALUES (?,?,?,?,?,?,?)",
                (row[0], d["uid"], d["reviewer"], d["verdict"], d["unsure"], d["note"],
                 d["decided_at"]))
            if cur.rowcount:
                stats["decisions"] += 1
                affected[row[0]] = (d["kind"], d["target"])
        # Card state follows the effective decision. A card locked by someone
        # here is left alone: when the lock expires it becomes resolved anyway.
        for tid in affected:
            conn.execute(
                "UPDATE review_task SET state = CASE (SELECT unsure FROM review_decision x"
                "   WHERE x.task_id = review_task.id ORDER BY x.decided_at DESC, x.uid DESC LIMIT 1)"
                "   WHEN 0 THEN 'done' WHEN 1 THEN 'skipped' ELSE state END"
                " WHERE id = ? AND state <> 'locked'", (tid,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    kinds = {k for k, _ in affected.values()}
    for kind, target in affected.values():
        if kind == "classify":
            apply_class_decisions(conn, target)
    if "transcribe" in kinds:
        from .htr.human import apply as apply_human
        apply_human(conn)
    if "orientation" in kinds:
        from .segment import apply_orientation_decisions
        apply_orientation_decisions(conn)
    if kinds & {"norm-check", "fact-check"}:
        apply_check_cards(conn)
    stats["kinds"] = sorted(kinds)
    return stats


# ---------------------------------------------------------------- worker side

def sync_once(progress=print) -> dict:
    from . import remote

    remote.require_hub()
    conn = connect()
    sent_d, sent_t = _get(conn, "hub.sent_decision"), _get(conn, "hub.sent_task")
    recv_d, recv_t = _get(conn, "hub.recv_decision"), _get(conn, "hub.recv_task")
    out = export_changes(conn, sent_d, sent_t)
    tmp = DATA / "remote"
    tmp.mkdir(parents=True, exist_ok=True)
    push = tmp / "sync-push.json"
    push.write_text(json.dumps(out, ensure_ascii=False))
    remote._rsync(str(push), f"{remote.HUB}:{remote.HUB_DIR}/data/sync-in.json")
    remote._hub_cli(f"sync-import data/sync-in.json --since-decision {recv_d}"
                    f" --since-task {recv_t} --out data/sync-out.json")
    # The hub accepted our changes -- only now record that.
    _set(conn, "hub.sent_decision", out["max_decision"])
    _set(conn, "hub.sent_task", out["max_task"])
    conn.commit()
    pull = tmp / "sync-pull.json"
    remote._rsync(f"{remote.HUB}:{remote.HUB_DIR}/data/sync-out.json", str(pull))
    back = json.loads(pull.read_text())
    st = import_changes(conn, back)
    _set(conn, "hub.recv_decision", back["max_decision"])
    _set(conn, "hub.recv_task", back["max_task"])
    # Hub decisions just inserted here will travel back as an "echo" next
    # time. Harmless: the insert by uid is idempotent and the echo happens once.
    conn.commit()
    return {"sent": {"tasks": len(out["tasks"]), "decisions": len(out["decisions"])},
            "received": st}


def sync_loop(interval: int, progress=print) -> int:
    from .remote import HubNotConfigured, require_hub
    try:
        require_hub()
    except HubNotConfigured as exc:
        progress(str(exc))
        return 2
    while True:
        try:
            st = sync_once(progress)
            if st["sent"]["decisions"] or st["received"]["decisions"] or st["received"]["tasks"]:
                progress(f"[{datetime.now():%H:%M:%S}] {st}")
        except Exception as exc:   # no network -- fine, try again later
            progress(f"[{datetime.now():%H:%M:%S}] hub unreachable: {type(exc).__name__}: "
                     f"{str(exc)[:160]}")
        time.sleep(interval)
