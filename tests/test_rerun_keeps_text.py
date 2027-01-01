"""Repeating a command must not lose what was read, and ``run`` applies what people decided.

Everything read on a sheet hangs on its ``sheet`` and ``seg_line`` rows with ON DELETE
CASCADE, so a command that deletes and re-inserts such a row wipes transcriptions, human ones
included. These tests go through the real commands on a small invented archive, one
subprocess per command (isolation as in ``test_pipeline_stages.py``). Kraken is not needed:
the tests write the raw JSON it would leave in ``data/seg/json``.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from test_pipeline_stages import count, make_env, query, run_cli, stage_lines

from metrikon import db, remote

LETTER = "letters/nowak-letter"        # three overlapping passes of one tall sheet
RECEIPT = "receipts/kowal-receipt"     # two scans of one receipt, the second one blurred
DEED = "deeds/example-deed"            # one page


# ---------------------------------------------------------------- the archive

def _paper(height: int, seed: int, width: int = 400) -> np.ndarray:
    """A page with ink-like strokes, enough for stitching to match on."""
    rng = np.random.default_rng(seed)
    img = np.full((height, width, 3), 235, np.uint8)
    for _ in range(height // 2):
        x, y = int(rng.integers(10, width - 50)), int(rng.integers(10, height - 10))
        cv2.line(img, (x, y), (x + int(rng.integers(5, 40)), y + int(rng.integers(-8, 8))),
                 (40, 40, 40), int(rng.integers(1, 3)))
    return img


def _scan(folder: Path, n: int, img: np.ndarray) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(folder / f"{n}.png"), img)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    return make_env(tmp_path_factory.mktemp("tools"))


@pytest.fixture(scope="module")
def added(tmp_path_factory, env) -> Path:
    """Documents added, nothing else run. Tests work on copies."""
    root = tmp_path_factory.mktemp("rerun")
    sheet = _paper(900, seed=1)
    for n, top in enumerate((0, 200, 300)):
        _scan(root / "in" / "Letters" / "Nowak letter", n, sheet[top:top + 600])
    receipt = _paper(500, seed=2)
    _scan(root / "in" / "Receipts" / "Kowal receipt", 0, receipt)
    _scan(root / "in" / "Receipts" / "Kowal receipt", 1, cv2.GaussianBlur(receipt, (7, 7), 0))
    _scan(root / "in" / "Deeds" / "Example deed", 0, _paper(500, seed=3))
    proj = root / "project"
    run_cli(env, root, "init", proj)
    run_cli(env, proj, "add", root / "in")
    assert {r["id"] for r in query(proj, "SELECT id FROM document")} == {LETTER, RECEIPT, DEED}
    return proj


@pytest.fixture()
def proj(tmp_path, added) -> Path:
    dst = tmp_path / "project"
    shutil.copytree(added, dst)
    return dst


def execute(proj: Path, sql: str, *params) -> None:
    conn = sqlite3.connect(proj / "data" / "archive.db")
    conn.execute("PRAGMA foreign_keys = ON")
    with conn:
        conn.execute(sql, params)
    conn.close()


def run_python(env, proj: Path, code: str, *args) -> str:
    """Call a function of the package the way the review site does, in its own process."""
    p = subprocess.run([sys.executable, "-c", code, *map(str, args)], cwd=proj, env=env,
                       capture_output=True, text=True, timeout=120, check=False)
    assert p.returncode == 0, p.stderr
    return p.stdout


# ------------------------------------------------------- stand-in for Kraken

def _line(y: int, x0: int = 20, x1: int = 380) -> dict:
    return {"baseline": [[x0, y], [x1, y]], "regions": ["r"],
            "boundary": [[x0, y - 12], [x1, y - 12], [x1, y + 4], [x0, y + 4]]}


def _vertical(x: int) -> dict:
    return {"baseline": [[x, 20], [x + 2, 480]], "regions": ["r"],
            "boundary": [[x - 5, 20], [x + 5, 20], [x + 5, 480], [x - 5, 480]]}


def raw(proj: Path, sheet: str, deg: int = 0) -> Path:
    return proj / "data" / "seg" / "json" / f"{sheet.replace('/', '__')}_{deg}.json"


def kraken(proj: Path, sheet: str, lines: list[dict], deg: int = 0) -> None:
    out = raw(proj, sheet, deg)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "lines": lines,
        "regions": {"text": [{"id": "r", "boundary": [[0, 0], [400, 0], [400, 500], [0, 500]]}]}}))


def segment_everything(env, proj: Path) -> None:
    for r in query(proj, "SELECT id FROM sheet s WHERE NOT EXISTS"
                         " (SELECT 1 FROM sheet_orientation o WHERE o.sheet_id = s.id)"):
        if not raw(proj, r["id"]).exists():
            kraken(proj, r["id"], [_line(60), _line(120), _line(180)])
    run_cli(env, proj, "segment")


# --------------------------------------------------- what was read on a sheet

READ = {"line_text": "line_id", "line_hypothesis": "line_id", "line_norm": "line_id",
        "pseudo_label": "line_id", "fact": "line_id", "person_mention": "line_id"}


def read(proj: Path, *sheets: str) -> None:
    """Every kind of row that hangs on a line, for all lines of these sheets; the first line of
    each sheet was transcribed by a person."""
    for sheet in sheets:
        for n, r in enumerate(query(proj, "SELECT id FROM seg_line WHERE sheet_id = ?"
                                          " ORDER BY ordinal", (sheet,))):
            lid = r["id"]
            execute(proj, "INSERT INTO line_text (line_id, text, engine, routed_by)"
                          " VALUES (?,?,?,'kind')",
                    lid, f"Jan Nowak {n}", "human" if n == 0 else "trocr")
            execute(proj, "INSERT INTO line_hypothesis (line_id, engine, text)"
                          " VALUES (?,'x','Jan')", lid)
            execute(proj, "INSERT INTO line_norm (line_id, norm, status, gate, src_hash, model)"
                          " VALUES (?,'Jan','ok','print','h','m')", lid)
            execute(proj, "INSERT INTO pseudo_label (line_id, text, kind, source)"
                          " VALUES (?,'Jan','latin-cursive','m')", lid)
            execute(proj, "INSERT INTO fact (sheet_id, doc_type, field, value, line_id, grounded,"
                          " model) VALUES (?,'letter','name',?,?,1,'m')", sheet, f"Jan {n}", lid)
            execute(proj, "INSERT INTO person_mention (sheet_id, local_id, name, role, line_id,"
                          " grounded, model) VALUES (?,?,'Jan Nowak','sender',?,1,'m')",
                    sheet, n, lid)


def what_was_read(proj: Path, sheet: str = "%") -> dict[str, list]:
    return {t: [tuple(r) for r in query(
        proj, f"SELECT {c}, t.* FROM {t} t WHERE {c} LIKE ? ORDER BY 1", (f"{sheet}/l%",))]
        for t, c in READ.items()}


def lines_with_text(proj: Path, sheet: str) -> list[str]:
    return [r[0].rsplit("/", 1)[1] for r in query(
        proj, "SELECT line_id FROM line_text WHERE line_id LIKE ? ORDER BY 1", (f"{sheet}/l%",))]


# ------------------------------------------------------- what people decided

def answer(proj: Path, kind: str, target: str, verdict, payload: str = "{}") -> None:
    """A decision as the review site stores it (or as it arrives from another copy)."""
    execute(proj, "INSERT OR IGNORE INTO review_task (kind, target, payload) VALUES (?,?,?)",
            kind, target, payload)
    execute(proj, "INSERT INTO review_decision (task_id, reviewer, verdict, decided_at)"
                  " SELECT id, 'Anna Kowal', ?, strftime('%Y-%m-%d %H:%M:%f','now','localtime')"
                  "   FROM review_task WHERE kind = ? AND target = ?",
            json.dumps(verdict), kind, target)
    execute(proj, "UPDATE review_task SET state = 'done' WHERE kind = ? AND target = ?",
            kind, target)


def passes(doc: str, *pages: int) -> list[str]:
    return [f"{doc}/{p:03d}" for p in pages]


def pair(doc: str, a: int, b: int) -> str:
    return "|".join(passes(doc, a, b))


def detected(proj: Path, doc: str, a: int, b: int, verdict: str, overlap: float,
             agreement: float) -> None:
    pa, pb = passes(doc, a, b)
    execute(proj, "INSERT INTO stitch_pair (document_id, pass_a, pass_b, verdict, n_matches,"
                  " n_inliers, overlap_frac, agreement) VALUES (?,?,?,?,90,80,?,?)",
            doc, pa, pb, verdict, overlap, agreement)


def sheets_of(proj: Path, doc: str) -> dict[str, list[str]]:
    """sheet -> its passes, page numbers only."""
    out: dict[str, list[str]] = {}
    for r in query(proj, "SELECT s.id, p.scan_pass_id AS pass FROM sheet s LEFT JOIN sheet_pass p"
                         " ON p.sheet_id = s.id WHERE s.document_id = ? ORDER BY 1, 2", (doc,)):
        out.setdefault(r["id"].rsplit("/", 1)[1], []).append((r["pass"] or "").rsplit("/", 1)[-1])
    return out


CLASS = {"script": "kurrent", "hand_script": "none", "language": "de",
         "production": "manuscript", "doc_type": "letter"}


# --------------------------------------------------------------- segmentation

def test_segmenting_again_keeps_everything_that_was_read(env, proj):
    segment_everything(env, proj)
    read(proj, f"{DEED}/000", f"{LETTER}/000")
    before = what_was_read(proj)
    assert all(len(rows) == 6 for rows in before.values())

    run_cli(env, proj, "segment")
    run_cli(env, proj, "segment", "--redecide")
    assert what_was_read(proj) == before


def test_only_changed_and_vanished_lines_lose_their_text(env, proj):
    sheet = f"{DEED}/000"
    segment_everything(env, proj)
    read(proj, sheet)
    # Kraken was run anew: line 1 lies elsewhere, line 2 is gone, line 0 is the same.
    kraken(proj, sheet, [_line(60), _line(140)])
    run_cli(env, proj, "segment")
    assert lines_with_text(proj, sheet) == ["l000"]
    assert json.loads(query(proj, "SELECT baseline FROM seg_line WHERE id = ?",
                            (f"{sheet}/l001",))[0][0])[0] == [20, 140]
    assert count(proj, "seg_line", f"sheet_id = '{sheet}'") == 2

    kraken(proj, sheet, [])                                  # nothing is found any more
    run_cli(env, proj, "segment")
    assert count(proj, "seg_line", f"sheet_id = '{sheet}'") == 0


def test_lines_with_text_are_not_segmented_anew_when_the_raw_output_is_gone(env, proj):
    """``data/seg`` is a cache. Kraken run again moves a boundary by a pixel, and that would
    count as another line."""
    segment_everything(env, proj)
    read(proj, f"{DEED}/000")
    before = what_was_read(proj)
    shutil.rmtree(proj / "data" / "seg")
    _fake_kraken(env, lines=[_line(61)])
    try:
        run_cli(env, proj, "segment")
    finally:
        shutil.rmtree(Path(env["METRIKON_TOOLS"]) / ".venv-kraken")
    assert what_was_read(proj) == before


def _fake_kraken(env, lines: list[dict]) -> None:
    """A program that answers every ``-i IN OUT`` with the same lines."""
    exe = Path(env["METRIKON_TOOLS"]) / ".venv-kraken" / "bin" / "kraken"
    exe.parent.mkdir(parents=True)
    out = json.dumps({"lines": lines, "regions": {}})
    exe.write_text(f"#!{sys.executable}\nimport sys\na = sys.argv\n"
                   "for i, x in enumerate(a):\n    if x == '-i':\n"
                   f"        open(a[i + 2], 'w').write({out!r})\n")
    exe.chmod(0o755)


def test_a_carved_document_stays_carved_and_the_rest_keeps_its_text(env, proj):
    sheet = f"{DEED}/000"
    segment_everything(env, proj)
    run_cli(env, proj, "split-sheet", sheet, "--box", "0,150,400,80", "--no-deskew")
    read(proj, sheet)
    before = what_was_read(proj)
    assert lines_with_text(proj, sheet) == ["l000", "l001"]   # l002 went to the new sheet

    kraken(proj, f"{sheet}-d1", [_line(30)])
    run_cli(env, proj, "segment")
    assert what_was_read(proj) == before
    assert count(proj, "seg_line", f"sheet_id = '{sheet}'") == 2
    assert count(proj, "seg_line", f"sheet_id = '{sheet}-d1'") == 1


@pytest.fixture()
def sideways(env, proj) -> str:
    """A sheet lying on its side; the machine cannot tell 90 from 270 and leans to 90."""
    sheet = f"{DEED}/000"
    kraken(proj, sheet, [_vertical(60), _vertical(120)])
    kraken(proj, sheet, [_line(60, 20, 480), _line(120, 20, 480), _line(180, 20, 60)], deg=90)
    kraken(proj, sheet, [_line(300, 20, 480), _line(340, 20, 480)], deg=270)
    segment_everything(env, proj)
    run_cli(env, proj, "queue")
    assert count(proj, "review_task", "kind = 'orientation'") == 1
    assert count(proj, "seg_line", f"sheet_id = '{sheet}'") == 3
    return sheet


def test_turning_a_sheet_drops_its_stale_lines_and_no_others(env, proj, sideways):
    read(proj, sideways, f"{LETTER}/000")
    other = what_was_read(proj, f"{LETTER}/000")
    answer(proj, "orientation", sideways, "270")
    run_cli(env, proj, "apply")
    assert lines_with_text(proj, sideways) == []
    assert [json.loads(r[0])[0][1] for r in query(
        proj, "SELECT baseline FROM seg_line WHERE sheet_id = ? ORDER BY ordinal",
        (sideways,))] == [300, 340]
    assert what_was_read(proj, f"{LETTER}/000") == other

    # The turned sheet is read, and everything is applied once more.
    read(proj, sideways)
    before = what_was_read(proj)
    run_cli(env, proj, "apply")
    assert what_was_read(proj) == before


def test_a_turned_sheet_without_kraken_output_waits_for_segmentation(env, proj, sideways):
    """No Kraken here (the hub): the old lines go, and ``status`` says what is left to do."""
    read(proj, sideways)
    raw(proj, sideways, 270).unlink()
    answer(proj, "orientation", sideways, "270")
    run_cli(env, proj, "apply")
    assert count(proj, "seg_line", f"sheet_id = '{sideways}'") == 0
    st = stage_lines(run_cli(env, proj, "status").stdout)
    assert st["apply"] == "up to date"
    assert st["segment"].startswith("1 sheets to do")


@pytest.fixture()
def hub(tmp_path):
    """One upright sheet with three lines, all transcribed."""
    conn = db.init(tmp_path / "hub.db")
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages, sha256,"
                 " bytes) VALUES ('d','D','d.pdf','d.pdf',1,'0',1)")
    conn.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES ('d/000','d',0)")
    conn.execute("INSERT INTO sheet_orientation (sheet_id, rotate_cw, source, confident,"
                 " image_path) VALUES ('d/000',0,'auto',1,'d.png')")
    for n in range(3):
        conn.execute("INSERT INTO seg_line (id, sheet_id, region_id, ordinal, baseline, boundary,"
                     " engine) VALUES (?, 'd/000', 'd/000/r000', ?, ?, '[]', 'kraken')",
                     (f"d/000/l{n:03d}", n, f"[[0,{n}]]"))
        conn.execute("INSERT INTO line_text (line_id, text, engine, routed_by)"
                     " VALUES (?, 'Nowak', 'human', 'kind')", (f"d/000/l{n:03d}",))
    conn.commit()
    yield conn
    conn.close()


def _import(hub: sqlite3.Connection, folder: Path, **tables: list[dict]) -> dict:
    """What `metrikon import-results` does with the tables a worker sent back."""
    ddl = {t: hub.execute("SELECT sql FROM sqlite_master WHERE name = ?", (t,)).fetchone()[0]
           for t in tables}
    job = folder / "job.json"
    job.write_text(json.dumps({"tables": {t: {"ddl": ddl[t], "rows": rows}
                                          for t, rows in tables.items()}}))
    return remote.import_results(hub, job)


def _hub_line(n: int, y: int, region: str | None = "d/000/r000") -> dict:
    return {"id": f"d/000/l{n:03d}", "sheet_id": "d/000", "region_id": region, "ordinal": n,
            "baseline": f"[[0,{y}]]", "boundary": "[]", "engine": "kraken"}


def test_results_of_a_worker_keep_the_text_of_unchanged_lines(hub, tmp_path):
    # Line 0 belongs to another region now, line 1 moved, line 2 is gone.
    stats = _import(hub, tmp_path, seg_line=[_hub_line(0, 0, "d/000/r001"), _hub_line(1, 9)])
    assert stats["seg_line"] == {"inserted": 1, "removed": 1, "changed": 1}
    assert [r[0] for r in hub.execute("SELECT line_id FROM line_text")] == ["d/000/l000"]
    assert hub.execute("SELECT region_id FROM seg_line WHERE id = 'd/000/l000'"
                       ).fetchone()[0] == "d/000/r001"


def test_a_sheet_turned_during_the_job_keeps_its_lines(hub, tmp_path):
    hub.execute("UPDATE sheet_orientation SET rotate_cw = 180, source = 'human'")
    hub.commit()
    _import(hub, tmp_path,
            sheet_orientation=[{"sheet_id": "d/000", "rotate_cw": 0, "source": "auto",
                                "confident": 1, "metrics": None, "image_path": "d.png"}],
            seg_line=[_hub_line(0, 70)])
    assert hub.execute("SELECT rotate_cw FROM sheet_orientation").fetchone()[0] == 180
    assert hub.execute("SELECT COUNT(*) FROM line_text").fetchone()[0] == 3


# ------------------------------------------------------------------ stitching

def test_applying_again_keeps_a_sheet_stitched_by_a_person(env, proj):
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    assert "sheets stitched:             1" in run_cli(env, proj, "apply").stdout
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    segment_everything(env, proj)
    read(proj, f"{LETTER}/h000")
    before = what_was_read(proj)
    assert len(before["line_text"]) == 3

    assert "sheets stitched:             0" in run_cli(env, proj, "apply").stdout
    run_cli(env, proj, "assemble")
    assert what_was_read(proj) == before


@pytest.mark.parametrize("first, second", [((0, 1), (1, 2)), ((1, 2), (0, 1))])
def test_a_third_pass_confirmed_later_rebuilds_the_sheet(env, proj, first, second):
    answer(proj, "stitch", pair(LETTER, *first), "same_sheet")
    run_cli(env, proj, "apply")
    old = f"h{first[0]:03d}"
    segment_everything(env, proj)
    read(proj, f"{LETTER}/{old}")
    height = cv2.imread(str(proj / "data" / "sheets" / f"{LETTER.replace('/', '__')}__{old}.png")
                        ).shape[0]

    answer(proj, "stitch", pair(LETTER, *second), "same_sheet")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    new = cv2.imread(str(proj / "data" / "sheets" / f"{LETTER.replace('/', '__')}__h000.png"))
    assert new.shape[0] > height
    # What was read on the old image does not apply, and neither does its raw segmentation:
    # without Kraken the new sheet has no lines yet.
    assert lines_with_text(proj, f"{LETTER}/h000") == []
    run_cli(env, proj, "segment")
    assert count(proj, "seg_line", f"sheet_id LIKE '{LETTER}/%'") == 0


PAIR = """
import json, sys
from metrikon import db
from metrikon.apply import pair_sheets
print(json.dumps(pair_sheets(db.init(), sys.argv[1:], "Anna Kowal")))
"""


def test_a_card_about_two_passes_leaves_a_sheet_paired_by_hand_from_three(env, proj):
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    res = json.loads(run_python(env, proj, PAIR, *passes(LETTER, 0, 1, 2)))
    assert res["ok"] and res["passes"] == 3
    segment_everything(env, proj)
    read(proj, res["sheet_id"])
    before = what_was_read(proj)

    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    assert what_was_read(proj) == before
    # Pairing what is already one sheet is not a reason to build it again.
    again = json.loads(run_python(env, proj, PAIR, res["sheet_id"], res["sheet_id"]))
    assert again["ok"] and again["sheet_id"] == res["sheet_id"]
    assert what_was_read(proj) == before


def test_pairing_sheets_of_two_documents_leaves_the_others_alone(env, proj):
    """The joined sheet takes the place of its first pass, not the lowest page number of both
    documents: that place belongs to another sheet."""
    segment_everything(env, proj)
    read(proj, f"{DEED}/000", f"{LETTER}/000", f"{LETTER}/001")
    before = what_was_read(proj, f"{LETTER}/000")
    res = json.loads(run_python(env, proj, PAIR, f"{LETTER}/002", f"{RECEIPT}/000"))
    assert res["ok"] and res["sheet_id"] == f"{LETTER}/h002"
    assert sheets_of(proj, LETTER) == {"000": ["000"], "001": ["001"], "h002": ["002", "000"]}
    assert sheets_of(proj, RECEIPT) == {"001": ["001"]}
    assert what_was_read(proj, f"{LETTER}/000") == before


def test_decisions_about_a_sheet_that_became_part_of_another_do_no_harm(env, proj):
    run_cli(env, proj, "classify")
    segment_everything(env, proj)
    answer(proj, "classify", f"{LETTER}/001", CLASS)
    answer(proj, "orientation", f"{LETTER}/001", "90")
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    assert stage_lines(run_cli(env, proj, "status").stdout)["apply"] == "up to date"


# ----------------------------------------------------------------- duplicates

@pytest.fixture()
def borderline(env, proj) -> str:
    """Two scans of one receipt, not similar enough to fold them without asking. Both read."""
    detected(proj, RECEIPT, 0, 1, "duplicate", overlap=0.98, agreement=0.80)
    segment_everything(env, proj)
    read(proj, *passes(RECEIPT, 0, 1))
    assert stage_lines(run_cli(env, proj, "status").stdout)["dedup"] == "1 duplicates to do"
    assert "duplicate-review cards created: 1" in run_cli(env, proj, "dedup").stdout
    # The card is with the people now; there is nothing left for the machine.
    assert stage_lines(run_cli(env, proj, "status").stdout)["dedup"] == "up to date"
    return pair(RECEIPT, 0, 1)


def test_a_confirmed_duplicate_keeps_the_sharper_scan_and_its_text(env, proj, borderline):
    sharper = what_was_read(proj, f"{RECEIPT}/000")
    answer(proj, "duplicate", borderline, "duplicate")
    run_cli(env, proj, "apply")
    assert "duplicates applied: 1, for review: 0" in run_cli(env, proj, "dedup").stdout
    assert sheets_of(proj, RECEIPT) == {"000": ["000", "001"]}
    assert what_was_read(proj, f"{RECEIPT}/%") == sharper
    assert count(proj, "duplicate_pass", f"pass_id = '{RECEIPT}/001'") == 1
    assert count(proj, "sheet", "stitch_state LIKE 'manual%'") == 0        # nothing was glued


def test_different_pages_of_one_form_both_stay(env, proj, borderline):
    before = what_was_read(proj)
    answer(proj, "duplicate", borderline, "different")
    run_cli(env, proj, "apply")
    assert "duplicates applied: 0, for review: 0" in run_cli(env, proj, "dedup").stdout
    assert sheets_of(proj, RECEIPT) == {"000": ["000"], "001": ["001"]}
    assert what_was_read(proj) == before


def test_a_duplicate_of_a_stitched_pass_joins_that_sheet(env, proj):
    """Answered on a stitching card; the overlap need not be complete there."""
    detected(proj, LETTER, 1, 2, "uncertain", overlap=0.83, agreement=0.6)
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    answer(proj, "stitch", pair(LETTER, 1, 2), "duplicate")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    segment_everything(env, proj)
    read(proj, f"{LETTER}/h000")
    before = what_was_read(proj)
    run_cli(env, proj, "dedup")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    for again in ("apply", "assemble", "dedup"):
        run_cli(env, proj, again)
    assert what_was_read(proj) == before


def test_a_duplicate_folded_into_a_machine_stitched_sheet_does_not_rebuild_it(env, proj):
    detected(proj, LETTER, 0, 1, "overlap", overlap=0.6, agreement=0.9)
    detected(proj, LETTER, 1, 2, "uncertain", overlap=0.83, agreement=0.6)
    run_cli(env, proj, "assemble")
    assert sheets_of(proj, LETTER) == {"s000": ["000", "001"], "002": ["002"]}
    segment_everything(env, proj)
    read(proj, f"{LETTER}/s000")
    before = what_was_read(proj)
    answer(proj, "stitch", pair(LETTER, 1, 2), "duplicate")
    run_cli(env, proj, "run", "--until", "dedup")
    assert sheets_of(proj, LETTER) == {"s000": ["000", "001", "002"]}
    assert "- assemble      up to date" in run_cli(env, proj, "run", "--until", "dedup").stdout
    run_cli(env, proj, "assemble")
    assert what_was_read(proj) == before


def test_three_scans_of_one_page_fold_into_one(env, proj):
    for a, b in ((0, 1), (0, 2), (1, 2)):
        detected(proj, LETTER, a, b, "duplicate", overlap=0.98, agreement=0.95)
    run_cli(env, proj, "dedup")
    assert list(sheets_of(proj, LETTER).values()) == [["000", "001", "002"]]
    assert stage_lines(run_cli(env, proj, "status").stdout)["dedup"] == "up to date"


# ------------------------------------------------- `run` applies what people decided

def test_run_applies_what_people_decided_once(env, proj, sideways):
    for a, b in ((0, 1), (0, 2)):
        detected(proj, LETTER, a, b, "uncertain", overlap=0.5, agreement=0.6)
    run_cli(env, proj, "run")
    assert len(sheets_of(proj, LETTER)) == 3
    assert stage_lines(run_cli(env, proj, "status").stdout)["apply"] == "up to date"
    answer(proj, "classify", sideways, CLASS)
    answer(proj, "orientation", sideways, "270")
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    answer(proj, "stitch", pair(LETTER, 0, 2), "different")

    status = run_cli(env, proj, "status").stdout
    assert stage_lines(status)["apply"] == "4 decisions to do"
    assert "first due: metrikon apply" in status
    out = run_cli(env, proj, "run").stdout
    assert stage_lines(out)["apply"].endswith("(4 decisions)")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    final = query(proj, "SELECT * FROM sheet_class_final WHERE sheet_id = ?", (sideways,))[0]
    assert (final["script"], final["hand_script"], final["origin"]) == ("kurrent", None, "human")
    turned = query(proj, "SELECT * FROM sheet_orientation WHERE sheet_id = ?", (sideways,))[0]
    assert (turned["rotate_cw"], turned["source"]) == (270, "human")
    # The machine stages of the same run worked on the stitched sheet.
    assert count(proj, "sheet_class", f"sheet_id = '{LETTER}/h000'") == 1

    segment_everything(env, proj)
    read(proj, sideways, f"{LETTER}/h000")
    before = what_was_read(proj)
    again = run_cli(env, proj, "run", "--until", "segment").stdout
    assert set(stage_lines(again).values()) == {"up to date"}
    assert "0 stage(s) ran" in again
    assert what_was_read(proj) == before


def test_a_changed_mind_is_applied_again(env, proj):
    run_cli(env, proj, "classify")
    sheet = f"{DEED}/000"
    answer(proj, "classify", sheet, CLASS)
    run_cli(env, proj, "run", "--only", "apply")
    answer(proj, "classify", sheet, dict(CLASS, script="latin-cursive"))
    assert stage_lines(run_cli(env, proj, "status").stdout)["apply"] == "1 decisions to do"
    run_cli(env, proj, "run", "--only", "apply")
    assert query(proj, "SELECT script FROM sheet_class_final WHERE sheet_id = ?",
                 (sheet,))[0][0] == "latin-cursive"


# ------------------------------------------------------------------- identity

@pytest.fixture()
def people(env, proj) -> tuple[int, int]:
    """Two mentions with normalised names, so that no language model is asked."""
    pytest.importorskip("splink")
    segment_everything(env, proj)
    read(proj, f"{DEED}/000", f"{RECEIPT}/000")
    names = [("petro", "Nowak"), ("anna", "Kowal"), ("maria", "Zych")] * 2
    for r, (given, surname) in zip(query(proj, "SELECT id FROM person_mention ORDER BY id"), names):
        execute(proj, "INSERT INTO mention_name (mention_id, given, surname, sex, model)"
                      " VALUES (?,?,?,'m','test')", r["id"], given, surname)
    run_cli(env, proj, "identity")
    assert stage_lines(run_cli(env, proj, "status").stdout)["identity"] == "up to date"
    a = query(proj, "SELECT mention_id FROM mention_name WHERE given = 'petro' ORDER BY 1")[0][0]
    b = query(proj, "SELECT mention_id FROM mention_name WHERE given = 'anna' ORDER BY 1")[0][0]
    assert _person(proj, a) != _person(proj, b)
    return a, b


def _person(proj: Path, mention: int) -> int:
    return query(proj, "SELECT person_id FROM person_link WHERE mention_id = ?", (mention,))[0][0]


def test_run_applies_same_person_decisions(env, proj, people):
    a, b = people
    answer(proj, "same-person", f"{a}-{b}", "same", json.dumps({"mentions": [a, b]}))
    assert stage_lines(run_cli(env, proj, "status").stdout)["identity"].startswith("1 ")
    run_cli(env, proj, "run", "--only", "identity")
    assert _person(proj, a) == _person(proj, b)
    assert "- identity      up to date" in run_cli(env, proj, "run", "--only", "identity").stdout


def test_identity_run_by_hand_counts_as_applied(env, proj, people):
    a, b = people
    answer(proj, "same-person", f"{a}-{b}", "same", json.dumps({"mentions": [a, b]}))
    run_cli(env, proj, "identity")
    assert _person(proj, a) == _person(proj, b)
    assert stage_lines(run_cli(env, proj, "status").stdout)["identity"] == "up to date"


def test_a_mention_that_is_not_a_person_does_not_keep_identity_busy(env, proj, people):
    a, _ = people
    execute(proj, "INSERT INTO mention_fix (mention_id, drop_it, reviewer) VALUES (?,1,'A')", a)
    run_cli(env, proj, "identity")
    assert query(proj, "SELECT 1 FROM person_link WHERE mention_id = ?", (a,)) == []
    assert stage_lines(run_cli(env, proj, "status").stdout)["identity"] == "up to date"
