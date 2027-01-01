"""Sheets follow the latest answer of the people, and no page is lost on the way.

Merging, splitting, folding and the results of a worker that did not know of any of it, through
the real commands on the small invented archive of ``test_rerun_keeps_text.py``.
"""
# The fixtures env, added and proj are imported, and tests name them as parameters.
# ruff: noqa: F811
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

import cv2
import numpy as np
import pytest
from test_pipeline_stages import count, query, run_cli, stage_lines
from test_rerun_keeps_text import (  # noqa: F401
    CLASS,
    DEED,
    LETTER,
    PAIR,
    RECEIPT,
    _line,
    _paper,
    _scan,
    added,
    answer,
    detected,
    env,
    execute,
    kraken,
    lines_with_text,
    pair,
    passes,
    proj,
    raw,
    read,
    run_python,
    segment_everything,
    sheets_of,
    what_was_read,
)

from metrikon import assemble, remote
from metrikon.facts import _label

SINGLE = {"000": ["000"], "001": ["001"], "002": ["002"]}


def state(env, proj: Path, stage: str) -> str:
    return stage_lines(run_cli(env, proj, "status").stdout)[stage]


def image(proj: Path, sheet: str) -> np.ndarray:
    rel = query(proj, "SELECT image_path FROM sheet WHERE id = ?", (sheet,))[0][0]
    return cv2.imread(str(proj / "data" / rel))


def glued(env, proj: Path, *pairs: tuple[int, int]) -> str:
    """The letter stitched by people and read. Returns the sheet."""
    for a, b in pairs:
        answer(proj, "stitch", pair(LETTER, a, b), "same_sheet")
    run_cli(env, proj, "apply")
    (sheet,) = [s for s in sheets_of(proj, LETTER) if s.startswith("h")]
    segment_everything(env, proj)
    read(proj, f"{LETTER}/{sheet}")
    return f"{LETTER}/{sheet}"


def nothing_left_to_do(env, proj: Path) -> None:
    """The stages about sheets are satisfied, and running them by hand changes nothing."""
    def sheets() -> list[tuple]:
        return [tuple(r) for r in query(proj, "SELECT * FROM sheet ORDER BY id")]

    now = stage_lines(run_cli(env, proj, "status").stdout)
    stages = ("apply", "assemble", "dedup")
    assert {s: now[s] for s in stages} == dict.fromkeys(stages, "up to date")
    before = what_was_read(proj), sheets()
    for stage in stages:
        run_cli(env, proj, stage)
    assert before == (what_was_read(proj), sheets())


# ------------------------------------------------ every pass is on the glued image

LONG = "deeds/long-deed"


@pytest.fixture()
def long_deed(tmp_path, env, proj) -> np.ndarray:
    """A tall deed in three passes that overlap only their neighbours."""
    sheet = _paper(1500, seed=4)
    for n, top in enumerate((0, 450, 900)):
        _scan(tmp_path / "in" / "Deeds" / "Long deed", n, sheet[top:top + 600])
    run_cli(env, proj, "add", tmp_path / "in")
    return sheet


def test_a_pass_that_overlaps_only_its_neighbour_is_on_the_sheet(env, proj, long_deed):
    for a, b in ((0, 1), (1, 2)):
        detected(proj, LONG, a, b, "overlap", overlap=0.25, agreement=0.95)
    run_cli(env, proj, "assemble")
    assert sheets_of(proj, LONG) == {"s000": ["000", "001", "002"]}
    got = image(proj, f"{LONG}/s000")
    assert abs(got.shape[0] - 1500) <= 3 and abs(got.shape[1] - 400) <= 3
    # The last page lies where it belongs: its strokes cover those of the original.
    last = np.s_[1100:1490, 10:390]
    assert np.abs(got[last].astype(int) - long_deed[last]).mean() < 12
    nothing_left_to_do(env, proj)


def test_a_chain_that_bends_the_paper_is_refused():
    page, bent = np.zeros((600, 400, 3), np.uint8), np.eye(3)
    assert assemble._still_flat(bent, page)
    bent[2, 1] = 0.001                                   # the far edge comes out much shorter
    assert not assemble._still_flat(bent, page)


@pytest.fixture()
def stray(tmp_path, env, proj) -> str:
    """Two overlapping passes and one that shows something else."""
    sheet = _paper(900, seed=5)
    for n, img in enumerate((sheet[:600], sheet[300:], _paper(600, seed=6))):
        _scan(tmp_path / "in" / "Deeds" / "Stray deed", n, img)
    run_cli(env, proj, "add", tmp_path / "in")
    return "deeds/stray-deed"


def test_a_group_with_a_page_that_has_no_place_is_not_glued(env, proj, stray):
    for a, b in ((0, 1), (1, 2)):
        detected(proj, stray, a, b, "overlap", overlap=0.5, agreement=0.95)
    assert "failed: 1" in run_cli(env, proj, "assemble").stdout
    assert sheets_of(proj, stray) == SINGLE
    run_cli(env, proj, "queue")                                     # people are asked instead
    assert count(proj, "review_task", "kind = 'stitch-failed'") == 2


def test_people_get_all_pages_even_if_one_cannot_be_aligned(env, proj, stray):
    for a, b in ((0, 1), (1, 2)):
        answer(proj, "stitch-failed", pair(stray, a, b), "same_manual")
    run_cli(env, proj, "apply")
    (row,) = query(proj, "SELECT id, stitch_state FROM sheet WHERE document_id = ?", (stray,))
    assert row["stitch_state"] == "manual-stacked"
    assert image(proj, row["id"]).shape[0] > 3 * 600                # one below the other
    nothing_left_to_do(env, proj)


# ------------------------------------------------------ the latest answer about a pair

def test_a_changed_mind_gives_the_passes_their_sheets_back(env, proj):
    run_cli(env, proj, "classify")
    answer(proj, "classify", f"{LETTER}/001", CLASS)
    glued(env, proj, (0, 1))
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    assert state(env, proj, "apply") == "1 decisions to do"

    assert "sheets taken apart:          1" in run_cli(env, proj, "apply").stdout
    assert sheets_of(proj, LETTER) == SINGLE
    assert [tuple(r) for r in query(
        proj, "SELECT ordinal, stitch_state, image_path FROM sheet WHERE document_id = ?"
              " ORDER BY 1", (LETTER,))] == [
        (n, "single", f"pages/{p}.png") for n, p in enumerate(passes(LETTER, 0, 1, 2))]
    assert lines_with_text(proj, f"{LETTER}/h000") == []
    # What was decided about the page itself holds again.
    assert query(proj, "SELECT origin FROM sheet_class_final WHERE sheet_id = ?",
                 (f"{LETTER}/001",))[0][0] == "human"
    segment_everything(env, proj)
    read(proj, *passes(LETTER, 0, 1))
    nothing_left_to_do(env, proj)


def test_run_takes_a_sheet_apart_too(env, proj):
    glued(env, proj, (0, 1))
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    run_cli(env, proj, "run", "--until", "dedup")
    # `run` also looks for passes of one sheet, and the second and third overlap.
    assert sheets_of(proj, LETTER) == {"000": ["000"], "s001": ["001", "002"]}
    nothing_left_to_do(env, proj)


def test_the_rest_of_the_group_stays_one_sheet(env, proj):
    glued(env, proj, (0, 1), (1, 2))
    answer(proj, "stitch", pair(LETTER, 1, 2), "different")
    assert state(env, proj, "apply") == "1 decisions to do"
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    assert image(proj, f"{LETTER}/h000").shape[0] < 850             # 900 with the third pass
    assert lines_with_text(proj, f"{LETTER}/h000") == []            # it is another image
    nothing_left_to_do(env, proj)


def test_different_wins_even_if_a_third_pass_links_the_two(env, proj):
    glued(env, proj, (0, 1), (1, 2), (0, 2))
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    run_cli(env, proj, "apply")
    now = list(sheets_of(proj, LETTER).values())
    assert sorted(map(len, now)) == [1, 2] and not any({"000", "001"} <= set(s) for s in now)
    nothing_left_to_do(env, proj)


def test_an_older_different_gives_way_to_newer_answers(env, proj):
    answer(proj, "stitch", pair(LETTER, 0, 2), "different")
    glued(env, proj, (0, 1), (1, 2))
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    nothing_left_to_do(env, proj)


def test_people_split_what_the_machine_stitched(env, proj):
    for a, b in ((0, 1), (1, 2), (0, 2)):
        detected(proj, LETTER, a, b, "overlap", overlap=0.6, agreement=0.9)
    run_cli(env, proj, "assemble")
    assert sheets_of(proj, LETTER) == {"s000": ["000", "001", "002"]}
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    run_cli(env, proj, "run", "--until", "dedup")
    now = list(sheets_of(proj, LETTER).values())
    assert sorted(map(len, now)) == [1, 2] and not any({"000", "001"} <= set(s) for s in now)
    nothing_left_to_do(env, proj)


def test_a_stitched_pair_that_is_a_duplicate_is_folded(env, proj):
    detected(proj, LETTER, 0, 1, "uncertain", overlap=0.83, agreement=0.6)
    glued(env, proj, (0, 1))
    answer(proj, "stitch", pair(LETTER, 0, 1), "duplicate")
    run_cli(env, proj, "run", "--until", "dedup")
    now = sheets_of(proj, LETTER)
    assert sorted(now.values()) == [["000", "001"], ["002"]]
    assert count(proj, "sheet", f"document_id = '{LETTER}' AND stitch_state = 'single'") == 2
    nothing_left_to_do(env, proj)


def test_a_scan_that_is_no_duplicate_gets_its_sheet_back(env, proj):
    detected(proj, RECEIPT, 0, 1, "duplicate", overlap=0.98, agreement=0.95)
    run_cli(env, proj, "dedup")
    assert sheets_of(proj, RECEIPT) == {"000": ["000", "001"]}
    segment_everything(env, proj)
    read(proj, f"{RECEIPT}/000")
    before = what_was_read(proj)
    answer(proj, "duplicate", pair(RECEIPT, 0, 1), "different")
    assert state(env, proj, "apply") == "1 decisions to do"
    run_cli(env, proj, "apply")
    assert sheets_of(proj, RECEIPT) == {"000": ["000"], "001": ["001"]}
    assert count(proj, "duplicate_pass") == 0
    assert what_was_read(proj) == before                            # its image did not change
    nothing_left_to_do(env, proj)


def test_folding_never_brings_together_what_people_called_different(env, proj):
    for a, b in ((0, 1), (0, 2), (1, 2)):
        detected(proj, LETTER, a, b, "duplicate", overlap=0.98, agreement=0.95)
    answer(proj, "duplicate", pair(LETTER, 0, 1), "different")
    for _ in range(2):
        run_cli(env, proj, "run", "--until", "dedup")
    now = sheets_of(proj, LETTER).values()
    assert len(now) == 2 and not any({"000", "001"} <= set(s) for s in now)
    nothing_left_to_do(env, proj)


def test_a_carved_document_does_not_stand_in_the_way(env, proj):
    """Carved out of a stitched sheet, it got the number of a page that was free then."""
    sheet = glued(env, proj, (1, 2))
    execute(proj, "DELETE FROM seg_line WHERE sheet_id = ?", sheet)
    run_cli(env, proj, "split-sheet", sheet, "--box", "0,150,400,80", "--no-deskew")
    assert query(proj, "SELECT ordinal FROM sheet WHERE id = ?", (f"{sheet}-d1",))[0][0] == 2
    answer(proj, "stitch", pair(LETTER, 1, 2), "different")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {**SINGLE, "h001-d1": [""]}


# --------------------------------------------------------- joined by hand in the gallery

def joined_by_hand(env, proj: Path, *pages: int) -> str:
    res = json.loads(run_python(env, proj, PAIR, *passes(LETTER, *pages)))
    assert res["ok"]
    segment_everything(env, proj)
    read(proj, res["sheet_id"])
    return res["sheet_id"]


def test_a_later_card_splits_what_was_joined_by_hand(env, proj):
    joined_by_hand(env, proj, 0, 1, 2)
    nothing_left_to_do(env, proj)
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    run_cli(env, proj, "apply")
    now = list(sheets_of(proj, LETTER).values())
    assert sorted(map(len, now)) == [1, 2] and not any({"000", "001"} <= set(s) for s in now)
    nothing_left_to_do(env, proj)


def test_joining_by_hand_wins_over_earlier_answers(env, proj):
    for verdict in ("same_sheet", "different"):
        answer(proj, "stitch", pair(LETTER, 0, 1), verdict)
        run_cli(env, proj, "apply")
    joined_by_hand(env, proj, 0, 1)
    before = what_was_read(proj)
    nothing_left_to_do(env, proj)
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}
    assert what_was_read(proj) == before


def test_a_sheet_joined_by_hand_survives_what_0_4_0_wrote_over_it(env, proj):
    """0.4.0 wrote the earlier answer over the record of the joining and left the sheet."""
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    joined_by_hand(env, proj, 0, 1)
    execute(proj, "UPDATE human_pair SET verdict = 'different', note = NULL")
    nothing_left_to_do(env, proj)
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001"], "002": ["002"]}


# ---------------------------------------------------------------- a broken stitch

def flagged(proj: Path, sheet: str) -> None:
    """What the gallery does when somebody reports a broken stitch."""
    execute(proj, "UPDATE sheet SET stitch_state = 'proposed' WHERE id = ?"
                  " AND stitch_state = 'confirmed'", sheet)


@pytest.fixture()
def machine_stitched(env, proj) -> str:
    for a, b in ((0, 1), (1, 2), (0, 2)):
        detected(proj, LETTER, a, b, "overlap", overlap=0.6, agreement=0.9)
    run_cli(env, proj, "assemble")
    segment_everything(env, proj)
    read(proj, f"{LETTER}/s000")
    flagged(proj, f"{LETTER}/s000")
    return f"{LETTER}/s000"


def test_a_broken_stitch_is_split_and_stays_split(env, proj, machine_stitched):
    assert state(env, proj, "apply") == "up to date"
    answer(proj, "stitch-bad", machine_stitched, "redo")
    assert state(env, proj, "apply") == "1 decisions to do"
    run_cli(env, proj, "run", "--until", "dedup")
    assert sheets_of(proj, LETTER) == SINGLE
    nothing_left_to_do(env, proj)


def test_a_split_sheet_can_be_stitched_again_later(env, proj, machine_stitched):
    answer(proj, "stitch-bad", machine_stitched, "redo")
    run_cli(env, proj, "apply")
    for a, b in ((0, 1), (1, 2)):
        answer(proj, "stitch-failed", pair(LETTER, a, b), "same_manual")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    nothing_left_to_do(env, proj)

    # Sent back once more under the same name, and joined by hand after that.
    answer(proj, "stitch-bad", f"{LETTER}/h000", "redo")
    run_cli(env, proj, "apply")
    assert sheets_of(proj, LETTER) == SINGLE
    joined_by_hand(env, proj, 0, 1, 2)
    nothing_left_to_do(env, proj)
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}


def test_a_stitch_that_is_fine_after_all_is_confirmed_again(env, proj, machine_stitched):
    before = what_was_read(proj)
    answer(proj, "stitch-bad", machine_stitched, "keep")
    assert state(env, proj, "apply") == "1 decisions to do"
    run_cli(env, proj, "apply")
    assert query(proj, "SELECT stitch_state FROM sheet WHERE id = ?",
                 (machine_stitched,))[0][0] == "confirmed"
    assert what_was_read(proj) == before
    nothing_left_to_do(env, proj)


# ------------------------------------------------- a worker that did not know of it

TABLES = ["sheet", "sheet_orientation", "seg_region", "seg_line", "sheet_template_desc",
          "template_pair", "sheet_template", "sheet_class", "sheet_class_vlm",
          "sheet_class_final", "line_text", "line_hypothesis", "line_norm", "fact", "fact_run",
          "sheet_translation", "review_task"]


@pytest.fixture()
def worker(tmp_path, env, proj) -> Path:
    """A copy of the archive where every machine layer was computed meanwhile."""
    dst = tmp_path / "worker"
    shutil.copytree(proj, dst)
    compute(env, dst)
    return dst


def compute(env, worker: Path) -> None:
    segment_everything(env, worker)
    run_cli(env, worker, "templates", "--verify")
    run_cli(env, worker, "classify")
    for r in query(worker, "SELECT id FROM sheet"):
        sheet, line = r["id"], f"{r['id']}/l000"
        read(worker, sheet)
        execute(worker, "INSERT INTO sheet_class_vlm (sheet_id, model) VALUES (?,'m')", sheet)
        execute(worker, "INSERT INTO fact_run (sheet_id, doc_type, model) VALUES (?,'x','m')",
                sheet)
        execute(worker, "INSERT INTO sheet_translation (sheet_id, status, src_hash, model)"
                        " VALUES (?,'ok','h','m')", sheet)
        execute(worker, "INSERT INTO review_task (kind, target, payload) VALUES ('transcribe',?,?)",
                line, json.dumps({"lines": [{"line_id": line}]}))


def returned(env, hub: Path, worker: Path, tables: list[str]) -> str:
    """The way back of a job: files first, then the tables. Output of the import on the hub."""
    shutil.copytree(worker / "data" / "seg", hub / "data" / "seg", dirs_exist_ok=True)
    job = hub / "data" / "job.json"
    remote.export_results(worker / "data" / "archive.db", tables, 0, job)
    return run_cli(env, hub, "import-results", job).stdout


def test_the_jobs_return_no_table_these_tests_forget():
    assert {t for _, tables, _ in remote.JOBS.values() for t in tables} == set(TABLES)


def test_sheets_merged_and_folded_during_the_job_do_not_come_back(env, proj, worker):
    detected(proj, RECEIPT, 0, 1, "duplicate", overlap=0.98, agreement=0.95)
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    run_cli(env, proj, "run", "--until", "dedup")
    now = {LETTER: {"h000": ["000", "001"], "002": ["002"]}, RECEIPT: {"000": ["000", "001"]}}
    assert {d: sheets_of(proj, d) for d in now} == now

    out = returned(env, proj, worker, TABLES)
    assert {d: sheets_of(proj, d) for d in now} == now
    gone = {f"{LETTER}/000", f"{LETTER}/001", f"{RECEIPT}/001"}
    kept = {r["id"] for r in query(worker, "SELECT id FROM sheet")} - gone
    for table in set(TABLES) - {"sheet", "review_task", "template_pair", "line_text",
                                "line_hypothesis", "line_norm", "sheet_template"}:
        assert {r[0] for r in query(proj, f"SELECT sheet_id FROM {table}")} == kept, table
    for table in ("line_text", "line_hypothesis", "line_norm"):
        assert {r[0].rsplit("/", 1)[0] for r in query(proj, f"SELECT line_id FROM {table}")
                } == kept, table
    assert {r[0].rsplit("/", 1)[0] for r in query(
        proj, "SELECT target FROM review_task WHERE kind = 'transcribe'")} == kept
    assert "'seg_line': 9" in out and "'sheet': 3" in out            # three lines a sheet


def test_what_a_worker_read_on_a_sheet_rebuilt_meanwhile_stays_out(env, tmp_path, proj):
    """The rebuilt sheet has the same id and another image."""
    answer(proj, "stitch", pair(LETTER, 0, 1), "same_sheet")
    run_cli(env, proj, "apply")
    worker = tmp_path / "worker"
    shutil.copytree(proj, worker)
    compute(env, worker)
    answer(proj, "stitch", pair(LETTER, 1, 2), "same_sheet")
    run_cli(env, proj, "apply")

    returned(env, proj, worker, TABLES)
    assert sheets_of(proj, LETTER) == {"h000": ["000", "001", "002"]}
    assert count(proj, "seg_line", f"sheet_id = '{LETTER}/h000'") == 0
    assert count(proj, "line_text", f"line_id LIKE '{LETTER}/%'") == 0
    assert not raw(proj, f"{LETTER}/h000").exists()     # nor does `segment` find the old lines
    assert count(proj, "line_text", f"line_id LIKE '{DEED}/%'") == 3


def test_a_sheet_split_during_the_job_stays_split(env, tmp_path, proj):
    glued(env, proj, (0, 1))
    worker = tmp_path / "worker"
    shutil.copytree(proj, worker)
    answer(proj, "stitch", pair(LETTER, 0, 1), "different")
    run_cli(env, proj, "apply")
    returned(env, proj, worker, remote.JOBS["segment"][1])
    assert sheets_of(proj, LETTER) == SINGLE
    nothing_left_to_do(env, proj)


def test_a_new_sheet_of_the_worker_is_added(env, proj, worker):
    run_cli(env, worker, "split-sheet", f"{DEED}/000", "--box", "0,300,400,80", "--no-deskew")
    kraken(worker, f"{DEED}/000-d1", [_line(30)])
    run_cli(env, worker, "segment")
    out = returned(env, proj, worker, remote.JOBS["segment"][1])
    assert sheets_of(proj, DEED) == {"000": ["000"], "000-d1": [""]}
    assert count(proj, "seg_line", f"sheet_id = '{DEED}/000-d1'") == 1
    assert "note" not in out


def test_old_kraken_output_of_a_rebuilt_sheet_is_not_used(env, proj):
    """A worker gets the new image from the hub, but its own ``data/seg`` still has the lines of
    the old one."""
    sheet = glued(env, proj, (0, 1))
    stale = raw(proj, sheet)
    old = stale.read_bytes()
    answer(proj, "stitch", pair(LETTER, 1, 2), "same_sheet")
    run_cli(env, proj, "apply")
    stale.write_bytes(old)
    os.utime(stale, (1, 1))
    run_cli(env, proj, "segment")
    assert count(proj, "seg_line", f"sheet_id = '{sheet}'") == 0


# ------------------------------------------ answers on norm-check and fact-check cards

@pytest.fixture()
def checks(env, proj) -> str:
    """A sheet whose lines 1 and 2 have a rejected normalisation and a rejected value each, and
    the cards about them, as `layers --cards` and `fact-cards` make them."""
    sheet, place = f"{DEED}/000", _label("place")
    segment_everything(env, proj)
    read(proj, sheet)
    execute(proj, "UPDATE line_norm SET norm = NULL, status = 'rejected' WHERE line_id <> ?",
            f"{sheet}/l000")
    for n in (1, 2):
        execute(proj, "INSERT INTO fact_rejected (id, sheet_id, doc_type, field, value, line_id,"
                      " reason, model) VALUES (?,?,'deed','place',?,?,'ground','m')",
                n, sheet, f"Village {n}", f"{sheet}/l00{n}")
    execute(proj, "INSERT INTO review_task (kind, target, payload) VALUES ('norm-check',?,?)",
            f"{sheet}#{sheet}/l001", json.dumps({"lines": [
                {"line_id": f"{sheet}/l00{n}", "orig": f"Jan Nowak {n}"} for n in (1, 2)]}))
    execute(proj, "INSERT INTO review_task (kind, target, payload) VALUES ('fact-check',?,?)",
            f"{sheet}#1", json.dumps({"fields": [
                {"name": f"r{n}", "rej": n, "label": f"{place}: “Village {n}” — frame {n}"}
                for n in (1, 2)]}))
    return sheet


def checked(proj: Path, sheet: str) -> None:
    answer(proj, "norm-check", f"{sheet}#{sheet}/l001", {"lines": [
        {"line_id": f"{sheet}/l001", "text": "Jan Nowak, one"}, {"line_id": f"{sheet}/l002",
                                                                 "text": ""}]})
    answer(proj, "fact-check", f"{sheet}#1", {"r1": "yes", "r2": "no"})


def results(proj: Path) -> tuple[list, list]:
    return ([tuple(r) for r in query(proj, "SELECT line_id, norm, model FROM line_norm"
                                           " WHERE model LIKE 'human:%'")],
            [tuple(r) for r in query(proj, "SELECT value, line_id, model FROM fact"
                                           " WHERE model LIKE 'human:%'")])


def expected(sheet: str) -> tuple[list, list]:
    return ([(f"{sheet}/l001", "Jan Nowak, one", "human:Anna Kowal")],
            [("Village 1", f"{sheet}/l001", "human:Anna Kowal")])


def test_run_applies_answers_about_normalisations_and_facts(env, proj, checks):
    assert state(env, proj, "apply") == "up to date"
    checked(proj, checks)
    assert state(env, proj, "apply") == "2 decisions to do"
    run_cli(env, proj, "run", "--only", "apply")
    assert results(proj) == expected(checks)
    before = what_was_read(proj)
    nothing_left_to_do(env, proj)
    assert what_was_read(proj) == before


def test_such_answers_from_another_copy_take_effect_at_once(env, tmp_path, proj, checks):
    other = tmp_path / "other"
    shutil.copytree(proj, other)
    checked(other, checks)
    from metrikon.sync import export_changes
    conn = sqlite3.connect(other / "data" / "archive.db")
    conn.row_factory = sqlite3.Row
    (proj / "data" / "in.json").write_text(json.dumps(export_changes(conn, 0, 0)))
    conn.close()
    run_cli(env, proj, "sync-import", "data/in.json", "--since-decision", 0, "--since-task", 0,
            "--out", "data/out.json")
    assert results(proj) == expected(checks)
    assert state(env, proj, "apply") == "up to date"


def test_such_answers_given_during_a_job_are_not_lost(env, tmp_path, proj, checks):
    """The worker returns these two layers whole, as they were before the answers."""
    worker = tmp_path / "worker"
    shutil.copytree(proj, worker)
    checked(proj, checks)
    run_cli(env, proj, "apply")
    returned(env, proj, worker, ["line_norm", "fact"])
    assert results(proj) == expected(checks)


def test_an_answer_does_not_move_to_another_line_or_value(env, proj, checks):
    """Row numbers and line ids are used again when a sheet is read anew."""
    checked(proj, checks)
    execute(proj, "UPDATE fact_rejected SET value = 'Other ' || id")
    execute(proj, "UPDATE line_text SET text = 'Piotr Kowal' WHERE line_id = ?", f"{checks}/l001")
    assert state(env, proj, "apply") == "up to date"
    run_cli(env, proj, "apply")
    assert results(proj) == ([], [])
