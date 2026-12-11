"""Browsing and correcting sheet labels outside the queue.

Runs on a throw-away database with fictitious sheets; never touches the working
one. Works under pytest and as a plain script.
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-classes-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from metrikon import db  # noqa: E402
from metrikon.review import app as review  # noqa: E402

REVIEWER = "Анна Ковальська"      # non-Latin on purpose: headers are latin-1
H = {review.NAME_HEADER: quote(REVIEWER)}

# (filename, folder, script, hand_script, language, production, doc_type, origin, conf)
SHEETS = [
    ("Example Village receipt 1905.pdf", "Receipts", "latin-print", "latin-cursive",
     "pl", "hybrid", "receipt", "both", 0.9),
    ("Example Village summons 1912.pdf", "Court", "fraktur", "kurrent",
     "de", "hybrid", "summons", "vlm", 0.4),
    ("Nowak letter 1921.pdf", "Letters", "kurrent", "kurrent",
     "de", "manuscript", "letter", "cheap", 0.5),
    ("Tax booklet 1930.pdf", "Taxes", "latin-print", None,
     "pl", "printed-form", "tax-book", "human", 1.0),
    ("Kowalska contract 1898.pdf", "Contracts", "kurrent", "kurrent",
     "de", "manuscript", "contract", "both", 0.8),
]


@pytest.fixture()
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    monkeypatch.setattr(review, "AUTH_MODE", "lan")
    monkeypatch.setattr(review, "LAN_TOKEN", "")
    conn = db.init()
    # Normally created by the classify stage (metrikon/classify.py).
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class (
        sheet_id TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script TEXT, script_conf REAL, language TEXT, language_conf REAL,
        production TEXT, production_conf REAL, doc_type TEXT, doc_type_conf REAL,
        source TEXT NOT NULL DEFAULT 'cheap', needs_vlm INTEGER NOT NULL DEFAULT 0,
        raw TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class_vlm (
        sheet_id TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script TEXT, language TEXT, production TEXT, has_handwriting INTEGER,
        legible INTEGER, note TEXT, model TEXT NOT NULL, raw TEXT,
        seconds REAL, prompt TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS sheet_class_final (
        sheet_id TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
        script TEXT, language TEXT, production TEXT, doc_type TEXT,
        confidence REAL NOT NULL, origin TEXT NOT NULL, conflict TEXT,
        hand_script TEXT, note TEXT)""")
    for i, (fn, folder, script, hand, lang, prod, dtype, origin, conf) in enumerate(SHEETS):
        doc = f"example/{i}"
        sid = f"{doc}/000"
        conn.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint,"
                     " n_pdf_pages, sha256, bytes) VALUES (?,?,?,?,?,1,?,1)",
                     (doc, folder, fn, fn, int(fn[-8:-4]), "0" * 64))
        conn.execute("INSERT INTO sheet (id, document_id, ordinal, image_path)"
                     " VALUES (?,?,0,?)", (sid, doc, f"sheets/example__{i}__000.png"))
        conn.execute("INSERT INTO sheet_class (sheet_id, script, language, production,"
                     " doc_type, source) VALUES (?,?,?,?,?,'cheap')",
                     (sid, script, lang, prod, dtype))
        conn.execute("INSERT INTO sheet_class_final (sheet_id, script, hand_script, language,"
                     " production, doc_type, confidence, origin) VALUES (?,?,?,?,?,?,?,?)",
                     (sid, script, hand, lang, prod, dtype, conf, origin))
    conn.commit()
    return TestClient(review.app), conn


def test_browse_filters(site):
    cl, c = site
    d = cl.get("/api/classes", headers=H).json()
    assert d["total"] == len(SHEETS)
    assert sum(d["counts"]["origin"].values()) == len(SHEETS)

    a = cl.get("/api/classes?origin=auto&script=kurrent", headers=H).json()
    want = c.execute("SELECT COUNT(*) FROM sheet_class_final"
                     " WHERE origin<>'human' AND script='kurrent'").fetchone()[0]
    assert a["total"] == want == 2

    n = cl.get("/api/classes?hand_script=none", headers=H).json()["total"]
    assert n == c.execute("SELECT COUNT(*) FROM sheet_class_final"
                          " WHERE hand_script IS NULL").fetchone()[0] == 1

    qd = cl.get("/api/classes?q=" + quote("Example Village"), headers=H).json()
    assert qd["total"] == 2
    assert all("Example Village" in s["filename"] for s in qd["sheets"])


def test_correct_outside_queue(site):
    cl, c = site
    # An automatically labelled sheet without a card in the queue.
    sid = c.execute("""SELECT f.sheet_id FROM sheet_class_final f WHERE f.origin<>'human'
        AND NOT EXISTS (SELECT 1 FROM review_task t
                        WHERE t.kind='classify' AND t.target=f.sheet_id)
        ORDER BY f.sheet_id LIMIT 1""").fetchone()[0]
    g = cl.get("/api/class/" + sid, headers=H).json()
    assert len(g["payload"]["fields"]) == 5
    assert g["history"] == []

    open_before = c.execute("SELECT COUNT(*) FROM review_task WHERE state='open'").fetchone()[0]
    verdict = {f["name"]: f["value"] or "unknown" for f in g["payload"]["fields"]}
    verdict["doc_type"] = "letter"
    r = cl.post("/api/class/" + sid, headers=H, json={"verdict": verdict, "note": "test"})
    assert r.status_code == 200

    f = c.execute("SELECT origin, doc_type, note FROM sheet_class_final WHERE sheet_id=?",
                  (sid,)).fetchone()
    assert (f["origin"], f["doc_type"]) == ("human", "letter"), "applied at once"
    assert REVIEWER in f["note"], "signed with the reviewer's name"
    assert c.execute("SELECT COUNT(*) FROM review_task WHERE state='open'").fetchone()[0] \
        == open_before, "no new cards appeared in the queue"

    g2 = cl.get("/api/class/" + sid, headers=H).json()
    assert (len(g2["history"]), g2["history"][0]["reviewer"]) == (1, REVIEWER)

    bad = dict(verdict, script="nonsense")
    assert cl.post("/api/class/" + sid, headers=H, json={"verdict": bad}).status_code == 400
    assert cl.get("/api/class/no/such/sheet", headers=H).status_code == 404


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
