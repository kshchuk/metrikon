"""Queue logic of the review site: locking, "don't know", busy vs. empty.

Runs on a throw-away database with fictitious cards; never touches the working
one (METRIKON_DB / METRIKON_DATA point to a temporary directory before anything
is imported, and every test gets its own database file). Works under pytest
and as a plain script.
"""
import atexit
import html
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-queue-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from metrikon import db  # noqa: E402
from metrikon.config import cfg  # noqa: E402
from metrikon.review import app as review  # noqa: E402


@pytest.fixture()
def site(tmp_path, monkeypatch):
    """Open local-network mode without a token, exactly three open cards."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    monkeypatch.setattr(review, "AUTH_MODE", "lan")
    monkeypatch.setattr(review, "LAN_TOKEN", "")
    conn = db.init()
    for i, lev in enumerate((30.0, 20.0, 10.0)):
        payload = {"question": "Is this one sheet captured in two scanner passes?",
                   "document": f"births-{1850 + i}.pdf", "folder": "Example parish",
                   "images": [], "options": [{"value": "same_sheet", "label": "One sheet"},
                                             {"value": "different", "label": "Different"}]}
        conn.execute("INSERT INTO review_task (kind, target, payload, leverage)"
                     " VALUES ('stitch', ?, ?, ?)",
                     (f"example/{i}/000|example/{i}/001", json.dumps(payload), lev))
    conn.commit()
    return TestClient(review.app), conn


def _next(cl, who):
    return cl.get("/api/next", headers={review.NAME_HEADER: who}).json()


def _decide(cl, who, tid, unsure=False):
    return cl.post("/api/decide", headers={review.NAME_HEADER: who},
                   json={"task_id": tid, "verdict": None if unsure else "different",
                         "unsure": unsure}).json()


def test_queue_locking_and_dont_know(site):
    cl, c = site

    # 1. Repeated requests do not eat up the queue.
    a1 = _next(cl, "alice")["task"]["id"]
    a2 = _next(cl, "alice")
    assert a2["task"]["id"] == a1, "a repeated request returns the same card"
    assert a2["task"].get("resumed") is True
    assert c.execute("SELECT COUNT(*) FROM review_task WHERE state='locked'").fetchone()[0] == 1

    # 2. Another reviewer gets another card.
    b1 = _next(cl, "bob")["task"]["id"]
    assert b1 != a1

    # 3. A decision moves the queue on.
    _decide(cl, "alice", a1)
    a3 = _next(cl, "alice")["task"]["id"]
    assert a3 not in (a1, b1)

    # 4. "Don't know" is not shown again to its author but is shown to others.
    _decide(cl, "alice", a3, unsure=True)
    assert c.execute("SELECT state FROM review_task WHERE id=?", (a3,)).fetchone()[0] == "skipped"
    alice_now = _next(cl, "alice")
    assert alice_now.get("task") is None, "alice does not see her own set-aside card"
    assert alice_now.get("mine_skipped") == 1
    _decide(cl, "bob", b1)                       # frees bob
    assert _next(cl, "bob")["task"]["id"] == a3, "bob gets the card alice set aside"

    # 5. "Empty" differs from "taken by others".
    empty = _next(cl, "carol")
    assert empty.get("task") is None
    assert empty.get("busy", 0) >= 1, "carol sees cards in progress, not an empty queue"


def test_decisions_are_appended_never_overwritten(site):
    cl, c = site
    tid = _next(cl, "alice")["task"]["id"]
    _decide(cl, "alice", tid)
    cl.post("/api/decide", headers={review.NAME_HEADER: "alice"},
            json={"task_id": tid, "verdict": "same_sheet"})
    rows = c.execute("SELECT verdict FROM review_decision WHERE task_id=? ORDER BY id",
                     (tid,)).fetchall()
    assert [json.loads(r[0]) for r in rows] == ["different", "same_sheet"]


def test_non_latin_reviewer_name_is_decoded(site):
    from urllib.parse import quote
    cl, c = site
    me = cl.get("/api/me", headers={review.NAME_HEADER: quote("Анна Ковальська")}).json()
    assert me["email"] == "Анна Ковальська"
    assert me["mode"] == "lan" and me["can_ask"] is False


def test_page_carries_archive_name_and_version(site):
    cl, _ = site
    page = cl.get("/").text
    assert html.escape(str(cfg("archive", "name"))) in page
    assert "__ARCHIVE_NAME__" not in page and "__UI_VERSION__" not in page
    assert cl.get("/api/version").json()["ui"] in page


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
