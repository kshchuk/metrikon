"""Manually joining sheets that stitch detection missed.

Runs on a throw-away database with fictitious, generated scans; never touches
the working one. Works under pytest and as a plain script.
"""
import atexit
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-pair-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from metrikon import db  # noqa: E402
from metrikon.review import app as review  # noqa: E402

H = {review.NAME_HEADER: "tester"}


@pytest.fixture()
def site(tmp_path, monkeypatch):
    """One document with two single-pass sheets that are really one sheet:
    the two scans overlap by a third of their height."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    monkeypatch.setattr(review, "AUTH_MODE", "lan")
    monkeypatch.setattr(review, "LAN_TOKEN", "")
    conn = db.init()

    rng = np.random.default_rng(7)
    page = np.full((900, 600, 3), 235, np.uint8)
    for _ in range(400):                      # ink-like strokes to match on
        x, y = int(rng.integers(20, 560)), int(rng.integers(20, 870))
        cv2.line(page, (x, y), (x + int(rng.integers(5, 40)), y + int(rng.integers(-8, 8))),
                 (40, 40, 40), int(rng.integers(1, 3)))
    doc = f"example-{uuid.uuid4().hex[:8]}"
    # A real data directory already has both (ingest and stitching create them).
    for sub in ("pages", "sheets"):
        (review.DATA / sub).mkdir(parents=True, exist_ok=True)
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages,"
                 " sha256, bytes) VALUES (?, 'Example parish', 'Nowak deed.pdf',"
                 " 'Nowak deed.pdf', 2, ?, 1)", (doc, "0" * 64))
    sheets = []
    for k, (y0, y1) in enumerate(((0, 600), (300, 900))):
        rel = f"pages/{doc}__{k:03d}.png"
        cv2.imwrite(str(review.DATA / rel), page[y0:y1])
        pass_id, sheet_id = f"{doc}/{k:03d}", f"{doc}/s{k:03d}"
        conn.execute("INSERT INTO scan_pass (id, document_id, pdf_page, width, height, dpi,"
                     " image_path) VALUES (?,?,?,600,600,150,?)", (pass_id, doc, k, rel))
        conn.execute("INSERT INTO sheet (id, document_id, ordinal, image_path, stitch_state)"
                     " VALUES (?,?,?,?,'single')", (sheet_id, doc, k, rel))
        conn.execute("INSERT INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?,?)",
                     (sheet_id, pass_id))
        sheets.append(sheet_id)
    conn.commit()
    return TestClient(review.app), conn, sheets


def test_pair_sheets(site):
    cl, c, (a, b) = site
    before = c.execute("SELECT COUNT(*) FROM sheet").fetchone()[0]

    r = cl.post("/api/pair", headers=H, json={"sheet_ids": [a, b], "note": "test"})
    assert r.status_code == 200 and r.json().get("ok"), r.text

    after = c.execute("SELECT COUNT(*) FROM sheet").fetchone()[0]
    new = c.execute("SELECT id, stitch_state, image_path FROM sheet"
                    " WHERE stitch_state LIKE 'manual%' ORDER BY id DESC LIMIT 1").fetchone()
    assert after == before - 1, "one sheet fewer"
    assert new["stitch_state"].startswith("manual")
    assert c.execute("SELECT COUNT(*) FROM sheet_pass WHERE sheet_id=?",
                     (new["id"],)).fetchone()[0] == 2, "the new sheet holds both passes"
    assert (review.DATA / new["image_path"]).exists(), "the image was written"
    assert c.execute("SELECT COUNT(*) FROM scan_pass s LEFT JOIN sheet_pass p"
                     " ON p.scan_pass_id = s.id WHERE p.scan_pass_id IS NULL"
                     ).fetchone()[0] == 0, "no orphaned passes"
    assert c.execute("SELECT COUNT(*) FROM human_pair WHERE reviewer='tester'"
                     ).fetchone()[0] == 1, "the human decision is recorded"

    # The new sheet shows up among the ones stitched by human decision.
    listed = cl.get("/api/sheets?state=manual", headers=H).json()
    assert [s["id"] for s in listed["sheets"]] == [new["id"]]


def test_pair_needs_two_sheets(site):
    cl, _, (a, _b) = site
    assert cl.post("/api/pair", headers=H, json={"sheet_ids": [a]}).status_code == 400


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
