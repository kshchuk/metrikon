"""Two-way sync of human decisions between two COPIES of the database ("hub" and "worker").

Runs on a throw-away database built from fictitious data; never touches the
working one (METRIKON_DB points to a temporary file before anything is
imported). Works under pytest and as a plain script.
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-sync-"))
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from metrikon.db import connect, init  # noqa: E402
from metrikon.sync import export_changes, import_changes  # noqa: E402

DOC = "example-parish/1850"
SHEET = f"{DOC}/000"
LINE = f"{SHEET}/l000"


def _fixture(path: Path) -> None:
    """A minimal archive: one document, one sheet, one line, two open cards."""
    c = init(path)
    c.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint,"
              " n_pdf_pages, sha256, bytes) VALUES (?,?,?,?,?,?,?,?)",
              (DOC, "Example parish", "births-1850.pdf", "births-1850.pdf", 1850, 1,
               "0" * 64, 1))
    c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?,?,0)", (SHEET, DOC))
    c.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
              " VALUES (?,?,0,'[]','[]','test')", (LINE, SHEET))
    # Normally created by the classify stage.
    c.execute("CREATE TABLE IF NOT EXISTS sheet_class (sheet_id TEXT PRIMARY KEY,"
              " script TEXT, language TEXT, production TEXT, doc_type TEXT,"
              " source TEXT NOT NULL DEFAULT 'cheap')")
    c.execute("CREATE TABLE IF NOT EXISTS sheet_class_final (sheet_id TEXT PRIMARY KEY,"
              " script TEXT, language TEXT, production TEXT, doc_type TEXT,"
              " confidence REAL NOT NULL, origin TEXT NOT NULL, conflict TEXT,"
              " hand_script TEXT, note TEXT)")
    c.execute("INSERT INTO sheet_class (sheet_id, script, source) VALUES (?, 'latin-print', 'cheap')",
              (SHEET,))
    c.execute("INSERT INTO review_task (kind, target, payload) VALUES ('transcribe', ?, ?)",
              (LINE, json.dumps({"line_id": LINE})))
    c.execute("INSERT INTO review_task (kind, target, payload) VALUES ('classify', ?, '{}')",
              (SHEET,))
    # An old decision that both copies share (legacy uid).
    tid = c.execute("SELECT id FROM review_task WHERE kind='classify'").fetchone()[0]
    c.execute("INSERT INTO review_decision (task_id, reviewer, verdict, unsure, decided_at)"
              " VALUES (?, 'Anna Kowalska', '{}', 1, '2026-01-01 10:00:00')", (tid,))
    c.commit()
    c.close()


def _decide(c, kind, target, reviewer, verdict, at):
    tid = c.execute("SELECT id FROM review_task WHERE kind=? AND target=?",
                    (kind, target)).fetchone()[0]
    c.execute("INSERT INTO review_decision (task_id, reviewer, verdict, decided_at)"
              " VALUES (?,?,?,?)", (tid, reviewer, json.dumps(verdict, ensure_ascii=False), at))
    c.execute("UPDATE review_task SET state='done' WHERE id=?", (tid,))
    c.commit()


def _uids(c):
    return {r[0] for r in c.execute("SELECT uid FROM review_decision")}


def _top(c, table):
    return c.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]


def test_two_way_sync(tmp_path=None):
    tmp_path = Path(tmp_path or tempfile.mkdtemp(prefix="metrikon-test-sync-"))
    hub_db, worker_db = tmp_path / "hub.db", tmp_path / "worker.db"
    _fixture(hub_db)
    hub = connect(hub_db)                   # migration: legacy uids
    hub.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy(hub_db, worker_db)          # the worker starts from the same snapshot
    worker = connect(worker_db)

    assert _uids(hub) == _uids(worker) and len(_uids(hub)) > 0, \
        "old decisions must get the same uid on both copies"
    wm = {"w.d": _top(worker, "review_decision"), "w.t": _top(worker, "review_task"),
          "h.d": _top(hub, "review_decision"), "h.t": _top(hub, "review_task")}

    # 1. A line transcription made on the worker -> hub.
    _decide(worker, "transcribe", LINE, "Jan Nowak",
            {"text": "Example Village 1850", "line_kind": "latin-cursive"},
            "2026-03-01 22:00:00")
    out = export_changes(worker, wm["w.d"], wm["w.t"])
    assert len(out["decisions"]) == 1
    st = import_changes(hub, out)
    assert st["decisions"] == 1
    assert hub.execute("SELECT state FROM review_task WHERE kind='transcribe' AND target=?",
                       (LINE,)).fetchone()[0] == "done"
    assert hub.execute("SELECT text, engine FROM line_text WHERE line_id=?",
                       (LINE,)).fetchone()[:] == ("Example Village 1850", "human")
    assert import_changes(hub, out)["decisions"] == 0, "re-import must not duplicate"

    # 2. A new card and a decision on the hub -> worker.
    hub.execute("INSERT INTO review_task (kind, target, payload, leverage)"
                " VALUES ('transcribe', 'sync/test/l001', '{}', 1)")
    hub.commit()
    _decide(hub, "transcribe", "sync/test/l001", "Anna Kowalska",
            {"text": "Kowalski", "line_kind": "cyrillic-cursive"}, "2026-03-01 22:01:00")
    back = export_changes(hub, wm["h.d"], wm["h.t"])
    st = import_changes(worker, back)
    assert worker.execute("SELECT COUNT(*) FROM review_task WHERE target='sync/test/l001'"
                          ).fetchone()[0] == 1
    # The worker's own decision comes back as an echo and is not duplicated.
    n_w = worker.execute("SELECT COUNT(*) FROM review_decision").fetchone()[0]
    n_h = hub.execute("SELECT COUNT(*) FROM review_decision").fetchone()[0]
    assert (st["decisions"], n_w - n_h) == (1, 0)

    # 3. Conflict on a classification card: the later decision wins, identically on both sides.
    base = {"hand_script": "none", "language": "pl", "production": "manuscript",
            "doc_type": "other"}
    _decide(hub, "classify", SHEET, "Anna Kowalska", dict(base, script="latin-print"),
            "2026-03-01 22:05:00")      # later, made on the hub
    _decide(worker, "classify", SHEET, "Jan Nowak", dict(base, script="kurrent"),
            "2026-03-01 22:03:00")      # earlier, made on the worker
    a = export_changes(worker, wm["w.d"], wm["w.t"])
    b = export_changes(hub, wm["h.d"], wm["h.t"])
    import_changes(hub, a)
    import_changes(worker, b)

    def fin(c):
        return tuple(c.execute("SELECT script, origin FROM sheet_class_final WHERE sheet_id=?",
                               (SHEET,)).fetchone())

    assert fin(hub) == fin(worker), "both sides must agree on the effective class"
    assert fin(worker) == ("latin-print", "human"), "the later decision must win"
    assert worker.execute(
        "SELECT COUNT(*) FROM review_decision d JOIN review_task t ON t.id = d.task_id"
        " WHERE t.target = ? AND d.decided_at LIKE '2026-03-01 22:0%'",
        (SHEET,)).fetchone()[0] == 2, "both conflicting decisions are kept"
    assert _uids(hub) == _uids(worker), "both sides hold the same set of decisions"
    hub.close()
    worker.close()


if __name__ == "__main__":
    test_two_way_sync()
    print("OK")
