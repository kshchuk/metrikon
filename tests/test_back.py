"""Going back to an earlier card and correcting a decision.

Runs on a throw-away database with fictitious cards; never touches the working
one. Works under pytest and as a plain script.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-back-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from metrikon import db  # noqa: E402
from metrikon.review import app as review  # noqa: E402


@pytest.fixture()
def site(tmp_path, monkeypatch):
    """Open local-network mode, four open classification cards."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    monkeypatch.setattr(review, "AUTH_MODE", "lan")
    monkeypatch.setattr(review, "LAN_TOKEN", "")
    conn = db.init()
    ids = []
    for i in range(4):
        payload = {"question": "What kind of document is this?",
                   "document": f"receipt-{1900 + i}.pdf", "folder": "Example Village",
                   "images": [], "fields": [], "submit": "Confirm"}
        cur = conn.execute("INSERT INTO review_task (kind, target, payload, leverage)"
                           " VALUES ('classify', ?, ?, 1.0)",
                           (f"example-village/{1900 + i}/000", json.dumps(payload)))
        ids.append(cur.lastrowid)
    conn.commit()
    return TestClient(review.app), conn, ids


A = {review.NAME_HEADER: "alice"}
B = {review.NAME_HEADER: "bob"}


def test_back_and_correct(site):
    cl, c, ids = site

    def state(tid):
        return tuple(c.execute("SELECT state, locked_by FROM review_task WHERE id=?",
                               (tid,)).fetchone())

    # Without decisions there is nowhere to go back to.
    assert cl.post("/api/back", headers=A, json={}).json().get("nothing") is True

    # Answer two cards.
    t1 = cl.get("/api/next", headers=A).json()["task"]
    cl.post("/api/decide", headers=A, json={"task_id": t1["id"],
                                            "verdict": {"script": "fraktur"}, "note": "first"})
    t2 = cl.get("/api/next", headers=A).json()["task"]
    cl.post("/api/decide", headers=A, json={"task_id": t2["id"],
                                            "verdict": {"script": "kurrent"}})
    t3 = cl.get("/api/next", headers=A).json()["task"]
    assert "previous" not in t3, "a new card has no previous answer"

    # One step back: the latest answer (t2); the current t3 goes back to open.
    b1 = cl.post("/api/back", headers=A, json={}).json()["task"]
    assert b1["id"] == t2["id"]
    assert b1["previous"]["verdict"] == {"script": "kurrent"}
    assert state(t2["id"]) == ("locked", "alice")
    assert state(t3["id"])[0] == "open"

    # Another step back: t1, and t2 stays done when released, not open.
    b2 = cl.post("/api/back", headers=A,
                 json={"before": b1["previous"]["decision_id"]}).json()["task"]
    assert b2["id"] == t1["id"]
    assert b2["previous"]["note"] == "first"
    assert state(t2["id"])[0] == "done"

    # Nothing further back.
    assert cl.post("/api/back", headers=A, json={
        "before": b2["previous"]["decision_id"]}).json().get("nothing") is True

    # Reloading the page on a card we came back to keeps the answer.
    r = cl.get("/api/next", headers=A).json()["task"]
    assert (r["id"], "previous" in r) == (t1["id"], True)

    # Correction: a new decision is appended, applying takes the latest.
    cl.post("/api/decide", headers=A, json={"task_id": t1["id"],
                                            "verdict": {"script": "latin-cursive"}})
    assert state(t1["id"])[0] == "done"
    last = c.execute("SELECT verdict FROM review_decision WHERE task_id=?"
                     " ORDER BY id DESC LIMIT 1", (t1["id"],)).fetchone()[0]
    assert json.loads(last) == {"script": "latin-cursive"}
    assert c.execute("SELECT COUNT(*) FROM review_decision WHERE task_id=?",
                     (t1["id"],)).fetchone()[0] == 2, "history is kept"

    # After the correction the queue moves on to unreviewed cards.
    n = cl.get("/api/next", headers=A).json()["task"]
    assert n["id"] in (t3["id"], ids[3]) and n["id"] not in (t1["id"], t2["id"])

    # Releasing does not reopen reviewed cards.
    cl.post("/api/release", headers=A)
    assert state(t2["id"])[0] == "done"

    # Somebody else's locked card is not taken away.
    cl.post("/api/back", headers=A, json={})        # alice locks t1 (her latest decision)
    assert cl.post("/api/back", headers=B, json={}).json().get("nothing") is True
    c.execute("UPDATE review_task SET locked_by='bob' WHERE id=?", (t1["id"],))
    c.commit()
    assert cl.post("/api/back", headers=A, json={}).status_code == 409

    # An expired lock on a reviewed card returns it to done.
    c.execute("UPDATE review_task SET locked_until='2000-01-01' WHERE id=?", (t1["id"],))
    c.commit()
    cl.get("/api/next", headers=B)
    assert state(t1["id"])[0] == "done"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
