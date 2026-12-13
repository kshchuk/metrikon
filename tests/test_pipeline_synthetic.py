"""End-to-end test of the early pipeline stages on the synthetic archive.

Follows the README quick start: generate the archive, ``init``, ``ingest``,
``stitch``, ``assemble``, ``templates --verify``, ``classify``, then a minimal
hand-made person graph for ``gedcom``.

Isolation: every command runs as a subprocess (``python -m metrikon.cli ...``)
with ``METRIKON_HOME``, ``METRIKON_DATA``, ``METRIKON_DB`` and ``METRIKON_CONFIG``
pointing into a temporary directory. The paths are module-level constants
computed at import time (config.py, db.py), and other test modules already set
``METRIKON_*`` in ``os.environ`` when pytest imports them, so an in-process
call would silently use whichever values won. A fresh interpreter per command
sees exactly the environment built here and cannot leak into, or be disturbed
by, the rest of the test session. Nothing here needs Kraken, Tesseract, ollama,
models or the network.
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fitz")
pytest.importorskip("cv2")
pytest.importorskip("PIL")

REPO = Path(__file__).resolve().parents[1]
GENERATOR = REPO / "examples" / "make_synthetic_archive.py"

# Document ids / sheet ids produced by ingest for the synthetic archive.
EXTRACT = "metrical-extracts/1898-extract"
RECEIPT_1908 = "receipts/1908-receipt"
RECEIPT_1909 = "receipts/1909-receipt"
LETTER = "letters/letter-manuscript"


# ---------------------------------------------------------------- helpers

def _env(root: Path) -> dict[str, str]:
    """An environment with every METRIKON_* variable replaced by ours."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    (root / "home").mkdir(parents=True, exist_ok=True)
    (root / "metrikon.toml").write_text(
        "# test config: no network lookups, nothing archive-specific\n"
        "[places]\ngeocode = false\n", encoding="utf-8")
    env.update(
        METRIKON_NO_PLUGINS="1",               # plugins installed here change nothing
        METRIKON_HOME=str(root / "home"),      # empty: no gazetteer, no source zips
        METRIKON_DATA=str(root / "data"),
        METRIKON_DB=str(root / "archive.db"),
        METRIKON_CONFIG=str(root / "metrikon.toml"),
        PYTHONPATH=str(REPO) + os.pathsep + env.get("PYTHONPATH", ""),
        PYTHONWARNINGS="ignore",
        PYTHONIOENCODING="utf-8",
    )
    return env


def _cli(env: dict[str, str], cwd: Path, *args: str) -> str:
    """Run one ``metrikon`` command in a fresh interpreter, return its stdout."""
    proc = subprocess.run(
        [sys.executable, "-m", "metrikon.cli", *map(str, args)],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
        check=False)
    assert proc.returncode == 0, (
        f"`metrikon {' '.join(map(str, args))}` exited {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}")
    return proc.stdout


def _session(root: Path) -> SimpleNamespace:
    root.mkdir(parents=True, exist_ok=True)
    env = _env(root)
    zip_path = root / "synthetic-archive.zip"
    gen = subprocess.run([sys.executable, "-W", "ignore", str(GENERATOR), "--out", str(zip_path)],
                         cwd=root, env=env, capture_output=True, text=True, timeout=120,
        check=False)
    assert gen.returncode == 0, gen.stderr
    assert zip_path.exists()
    s = SimpleNamespace(root=root, env=env, zip=zip_path, db=root / "archive.db",
                        data=root / "data", out={})

    def run(*args: str) -> str:
        return _cli(env, root, *args)

    def q(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        conn = sqlite3.connect(s.db)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def execute(sql: str, params: tuple = ()) -> None:
        conn = sqlite3.connect(s.db)
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    s.run, s.q, s.execute = run, q, execute
    return s


DOCUMENT_YEAR_DDL = (
    # Same DDL as docyear._ensure(): normally created by the `identity` stage,
    # which the exporter silently relies on (see test_gedcom_without_identity_stage).
    "CREATE TABLE IF NOT EXISTS document_year ("
    " document_id TEXT PRIMARY KEY REFERENCES document(id) ON DELETE CASCADE,"
    " year INTEGER NOT NULL, precision TEXT NOT NULL, source TEXT NOT NULL, note TEXT,"
    " decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")


def _seed_people(s: SimpleNamespace, sheet_id: str, with_document_year: bool = True) -> None:
    """The smallest person graph the GEDCOM exporter will put into a tree:
    a father and a son (a family link is what makes a person 'related'), each
    named on a line of one sheet. Tables read by the exporter: person,
    person_mention, person_link, mention_rel (+ seg_line/line_text for the
    citation text, and document_year)."""
    conn = sqlite3.connect(s.db)
    conn.execute("PRAGMA foreign_keys = ON")
    if with_document_year:
        conn.execute(DOCUMENT_YEAR_DDL)
    with conn:
        for n, txt in enumerate(("Petrus Nowak", "Joannes Nowak")):
            lid = f"{sheet_id}/l{n:03d}"
            conn.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
                         " VALUES (?,?,?,?,?,?)",
                         (lid, sheet_id, n, "[[0,0],[10,0]]", "[[0,0],[10,0],[10,5],[0,5]]", "test"))
            conn.execute("INSERT INTO line_text (line_id, text, engine, routed_by)"
                         " VALUES (?,?,?,'fallback')", (lid, txt, "test"))
        conn.executemany(
            "INSERT INTO person (id, given, surname, sex, n_mentions, first_year, last_year)"
            " VALUES (?,?,?,?,1,1898,1898)",
            [(1, "petrus", "Nowak", "m"), (2, "joannes", "Nowak", "m")])
        conn.executemany(
            "INSERT INTO person_mention (id, sheet_id, doc_type, local_id, name, role, sex,"
            " line_id, grounded, model) VALUES (?,?,?,?,?,?,?,?,1.0,'test')",
            [(1, sheet_id, "metrical-extract", 1, "Petrus Nowak", "father", "m",
              f"{sheet_id}/l000"),
             (2, sheet_id, "metrical-extract", 2, "Joannes Nowak", "child", "m",
              f"{sheet_id}/l001")])
        conn.executemany("INSERT INTO person_link (mention_id, person_id, how) VALUES (?,?,'human')",
                         [(1, 1), (2, 2)])
        # mention 2 IS a son OF mention 1
        conn.execute("INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (2,'son',1)")
    conn.close()


# ---------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def pipeline(tmp_path_factory) -> SimpleNamespace:
    """Build the synthetic archive once and run the stages in README order."""
    s = _session(tmp_path_factory.mktemp("metrikon-e2e"))
    s.out["init"] = s.run("init")
    s.out["ingest"] = s.run("ingest", s.zip)
    s.out["stitch"] = s.run("stitch")
    s.out["assemble"] = s.run("assemble")
    s.out["templates"] = s.run("templates", "--verify")
    s.out["classify"] = s.run("classify")          # cheap layer only, no --vlm
    s.out["stats"] = s.run("stats")
    return s


@pytest.fixture(scope="module")
def gedcom(pipeline) -> str:
    s = pipeline
    sheet = s.q("SELECT s.id FROM sheet s WHERE s.document_id = ?", (EXTRACT,))[0]["id"]
    _seed_people(s, sheet)
    ged = s.root / "export" / "tree.ged"
    s.out["gedcom"] = s.run("gedcom", "--out", ged)
    s.sheet_for_gedcom = sheet
    return ged.read_text(encoding="utf-8")


# ---------------------------------------------------------------- stages

def test_ingest_counts(pipeline):
    s = pipeline
    assert "documents added: 4" in s.out["ingest"]
    assert "pages:            5" in s.out["ingest"]
    assert s.q("SELECT COUNT(*) n FROM document")[0]["n"] == 4
    assert s.q("SELECT COUNT(*) n FROM scan_pass")[0]["n"] == 5
    docs = {r["id"]: r for r in s.q("SELECT * FROM document")}
    assert set(docs) == {EXTRACT, RECEIPT_1908, RECEIPT_1909, LETTER}
    assert docs[EXTRACT]["year_hint"] == 1898
    assert docs[RECEIPT_1908]["year_hint"] == 1908
    assert docs[LETTER]["n_pdf_pages"] == 2
    assert docs[LETTER]["is_manuscript_hint"] == 1
    # CP866 names without the UTF-8 flag are decoded rather than mangled.
    assert docs[EXTRACT]["filename"] == "1898 extract.pdf"
    assert docs[EXTRACT]["folder"] == "Metrical extracts"
    # Page images were rendered.
    for r in s.q("SELECT image_path FROM scan_pass"):
        assert (s.data / r["image_path"]).stat().st_size > 0


def test_two_pass_letter_is_one_sheet(pipeline):
    s = pipeline
    pairs = s.q("SELECT verdict FROM stitch_pair WHERE document_id = ?", (LETTER,))
    assert [p["verdict"] for p in pairs] == ["overlap"]      # confident: no human needed
    assert "passes merged:   2" in s.out["assemble"]

    sheets = s.q("SELECT * FROM sheet WHERE document_id = ?", (LETTER,))
    assert len(sheets) == 1
    sheet = sheets[0]
    assert sheet["stitch_state"] == "confirmed"
    passes = s.q("SELECT scan_pass_id FROM sheet_pass WHERE sheet_id = ? ORDER BY 1", (sheet["id"],))
    assert [p["scan_pass_id"] for p in passes] == [f"{LETTER}/000", f"{LETTER}/001"]
    # The stitched image is wider than either pass.
    import cv2
    stitched = cv2.imread(str(s.data / sheet["image_path"]))
    assert stitched is not None
    widths = [r["width"] for r in s.q("SELECT width FROM scan_pass WHERE document_id = ?", (LETTER,))]
    assert stitched.shape[1] > max(widths)

    # Every other document keeps one sheet per pass: 3 + 1 = 4 sheets, 5 passes.
    assert s.q("SELECT COUNT(*) n FROM sheet")[0]["n"] == 4
    assert s.q("SELECT COUNT(*) n FROM sheet_pass")[0]["n"] == 5


def test_receipts_share_a_form_template(pipeline):
    s = pipeline
    rows = s.q("SELECT sheet_id, template_id FROM sheet_template ORDER BY sheet_id")
    by_sheet = {r["sheet_id"]: r["template_id"] for r in rows}
    assert f"{RECEIPT_1908}/000" in by_sheet and f"{RECEIPT_1909}/000" in by_sheet
    assert by_sheet[f"{RECEIPT_1908}/000"] == by_sheet[f"{RECEIPT_1909}/000"]
    # Only the two receipts form a cluster; the other forms are not folded into it.
    cluster = by_sheet[f"{RECEIPT_1908}/000"]
    assert sorted(k for k, v in by_sheet.items() if v == cluster) == [
        f"{RECEIPT_1908}/000", f"{RECEIPT_1909}/000"]
    assert "form clusters: 1 over 2 sheets" in s.out["templates"]
    pair = s.q("SELECT verdict FROM template_pair")
    assert len(pair) == 1


def test_classify_writes_a_row_per_sheet(pipeline):
    s = pipeline
    sheets = {r["id"] for r in s.q("SELECT id FROM sheet")}
    classes = {r["sheet_id"]: r for r in s.q("SELECT * FROM sheet_class")}
    assert set(classes) == sheets and len(classes) == 4
    assert all(c["source"] == "cheap" for c in classes.values())
    assert "classified by the cheap layer: 4" in s.out["classify"]
    # Document type comes from the file / folder name.
    assert classes[f"{RECEIPT_1908}/000"]["doc_type"] == "receipt"
    assert classes[f"{RECEIPT_1909}/000"]["doc_type"] == "receipt"
    letter_sheet = s.q("SELECT id FROM sheet WHERE document_id = ?", (LETTER,))[0]["id"]
    assert classes[letter_sheet]["doc_type"] == "letter"
    # The merged view has a row for each sheet as well.
    assert s.q("SELECT COUNT(*) n FROM sheet_class_final")[0]["n"] == 4


def test_stats_report(pipeline):
    out = pipeline.out["stats"]
    assert re.search(r"documents\s+4", out)
    assert re.search(r"passes\s+5", out)
    assert re.search(r"sheets\s+4", out)


def test_gedcom_export(pipeline, gedcom):
    lines = gedcom.splitlines()
    # Header: GEDCOM 5.5.1, lineage-linked, UTF-8, closed by a trailer.
    assert lines[0] == "0 HEAD"
    head = lines[:lines.index("1 CHAR UTF-8") + 1]
    assert "1 GEDC" in head and "2 VERS 5.5.1" in head and "2 FORM LINEAGE-LINKED" in head
    assert "1 SOUR METRIKON" in head
    assert lines[-1] == "0 TRLR"

    indi = [l for l in lines if re.fullmatch(r"0 @I\d+@ INDI", l)]
    assert indi == ["0 @I1@ INDI", "0 @I2@ INDI"]
    assert "1 NAME Petrus /Nowak/" in lines
    assert "1 NAME Joannes /Nowak/" in lines
    assert "1 SEX M" in lines

    # The father and son are joined by a family record.
    assert sum(1 for l in lines if re.fullmatch(r"0 @F\d+@ FAM", l)) == 1
    assert "1 HUSB @I1@" in lines and "1 CHIL @I2@" in lines
    assert "1 FAMC @F1@" in lines and "1 FAMS @F1@" in lines

    # A source for the document and a citation that points at the sheet/line.
    sour = [l for l in lines if re.fullmatch(r"0 @S\d+@ SOUR", l)]
    assert sour == ["0 @S1@ SOUR"]
    assert "1 TITL 1898 extract.pdf" in lines
    sheet = pipeline.sheet_for_gedcom
    assert sheet == f"{EXTRACT}/000"
    cites = [i for i, l in enumerate(lines) if l == "1 SOUR @S1@"]
    assert len(cites) == 2                                   # one per person
    for i in cites:
        assert lines[i + 1].startswith("2 PAGE ")
        assert f"{sheet}/l00" in lines[i + 1]                # line id inside the sheet
    assert any(f"Archive id: {EXTRACT}" in l for l in lines)

    # Structural sanity: levels never jump by more than one, tags are well-formed,
    # and every pointer that is used is also defined.
    prev = 0
    defined, used = set(), set()
    for l in lines:
        m = re.fullmatch(r"(\d+) (?:(@[^@]+@) )?([A-Z_0-9]+)(?: (.*))?", l)
        assert m, f"malformed GEDCOM line: {l!r}"
        lvl = int(m.group(1))
        assert lvl <= prev + 1, f"level jump at {l!r}"
        prev = lvl
        if m.group(2):
            defined.add(m.group(2))
        elif m.group(4) and re.fullmatch(r"@[^@]+@", m.group(4)):
            used.add(m.group(4))
    assert used <= defined, used - defined


# ---------------------------------------------------------------- idempotency

@pytest.fixture()
def reingested(tmp_path) -> SimpleNamespace:
    """A private session: ingest, add a child row, ingest the same zip again."""
    s = _session(tmp_path / "reingest")
    s.run("init")
    s.run("ingest", s.zip)
    sheet = f"{EXTRACT}/000"
    s.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
              " VALUES (?,?,0,'[[0,0],[10,0]]','[[0,0],[10,0],[10,5],[0,5]]','test')",
              (f"{sheet}/l000", sheet))
    s.sheet = sheet
    s.before = s.q("SELECT COUNT(*) n FROM seg_line WHERE sheet_id = ?", (sheet,))[0]["n"]
    s.out["again"] = s.run("ingest", s.zip)
    return s


def test_reingest_keeps_child_rows(reingested):
    s = reingested
    assert s.before == 1                                  # the row was really there
    # Same archive again: still 4 documents and 5 passes ...
    assert s.q("SELECT COUNT(*) n FROM document")[0]["n"] == 4
    assert s.q("SELECT COUNT(*) n FROM scan_pass")[0]["n"] == 5
    # ... and the seg_line row hanging off the sheet must survive.
    kept = s.q("SELECT id FROM seg_line WHERE sheet_id = ?", (s.sheet,))
    assert [r["id"] for r in kept] == [f"{s.sheet}/l000"]


# document_year lives in schema.sql, so `gedcom` works without the identity stage.
def test_gedcom_without_identity_stage(tmp_path):
    s = _session(tmp_path / "noid")
    s.run("init")
    s.run("ingest", s.zip)
    _seed_people(s, f"{EXTRACT}/000", with_document_year=False)
    s.run("gedcom", "--out", s.root / "tree.ged")
    assert (s.root / "tree.ged").read_text(encoding="utf-8").startswith("0 HEAD")
