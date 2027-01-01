"""Answers about single values and spellings take effect on what the person saw, and on nothing else.

Invented data, no models. The numbers of ``fact_rejected`` and of lines are given out again when
a sheet is read or segmented anew; an answer must not move to the new owner of its number.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("METRIKON_CONFIG", str(Path(tempfile.gettempdir()) / "metrikon-no-config.toml"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon import db, facts, layers

SHEET = "contracts/1904/000"


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    c = db.init(tmp_path / "a.db")
    c.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages, sha256, bytes)"
              " VALUES ('contracts/1904', 'contracts', '1904.pdf', 'x', 1, 'h', 1)")
    c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?, 'contracts/1904', 0)", (SHEET,))
    for n in range(3):
        c.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
                  " VALUES (?, ?, ?, '[]', '[[0,0],[9,0],[9,9]]', 't')", (f"{SHEET}/l{n}", SHEET, n))
        c.execute("INSERT INTO line_text (line_id, text, engine, routed_by)"
                  " VALUES (?, ?, 't', 'kind')", (f"{SHEET}/l{n}", f"line {n}"))
    for name in ("block_image", "page_image"):          # no scans here
        monkeypatch.setattr(f"metrikon.htr.gt.{name}", lambda *_a, **_k: db.DATA / "x.jpg")
    return c


def reject(c, value, line=0, field="buyer"):
    return c.execute("INSERT INTO fact_rejected (sheet_id, doc_type, field, value, line_id, reason,"
                     " model) VALUES (?, 'land', ?, ?, ?, 'ground', 'm')",
                     (SHEET, field, value, f"{SHEET}/l{line}")).lastrowid


def answer(c, kind, verdict):
    task = c.execute("SELECT MAX(id) FROM review_task WHERE kind = ?", (kind,)).fetchone()[0]
    c.execute("INSERT INTO review_decision (task_id, reviewer, verdict, unsure)"
              " VALUES (?, 'Anna', ?, 0)", (task, json.dumps(verdict)))


def people_facts(c):
    return [r[0] for r in c.execute("SELECT value FROM fact WHERE model = 'human:Anna' ORDER BY id")]


def test_yes_does_not_confirm_another_value_with_the_same_number(conn):
    number = reject(conn, "Piotr Kowal")
    facts.build_check_cards(conn)
    answer(conn, "fact-check", {f"r{number}": "yes"})
    conn.execute("DELETE FROM fact_rejected")           # as `facts --redo` does
    assert reject(conn, "Jan Nowak") == number
    assert facts.apply_check_decisions(conn) == 0 and people_facts(conn) == []


def test_yes_follows_the_value_to_its_new_number_and_is_applied_once(conn):
    number = reject(conn, "Piotr Kowal")
    facts.build_check_cards(conn)
    answer(conn, "fact-check", {f"r{number}": "yes"})
    conn.execute("DELETE FROM fact_rejected")
    reject(conn, "Jan Nowak")
    assert reject(conn, "Piotr Kowal", line=1) != number
    facts.apply_check_decisions(conn)
    facts.apply_check_decisions(conn)
    assert people_facts(conn) == ["Piotr Kowal"]


def test_a_new_value_with_an_old_number_is_asked_about_and_an_old_one_is_not(conn):
    reject(conn, "Piotr Kowal")
    assert facts.build_check_cards(conn) == 1
    conn.execute("DELETE FROM fact_rejected")
    reject(conn, "Jan Nowak")
    reject(conn, "Piotr Kowal", line=1)
    assert facts.build_check_cards(conn) == 1
    card = json.loads(conn.execute("SELECT payload FROM review_task ORDER BY id DESC").fetchone()[0])
    assert ["Jan Nowak" in q["label"] for q in card["fields"]] == [True]
    assert facts.build_check_cards(conn) == 0


@pytest.mark.parametrize("now, norm", [("line 1", "Line one"), ("another text", None)])
def test_a_spelling_goes_only_to_the_text_it_was_made_for(conn, now, norm):
    line = f"{SHEET}/l1"
    conn.execute("INSERT INTO line_norm (line_id, gate, status, src_hash, model)"
                 " VALUES (?, 'double', 'rejected', 'x', 'm')",
                 (line,))
    conn.execute("INSERT INTO review_task (kind, target, payload, leverage) VALUES ('norm-check', 't', ?, 1)",
                 (json.dumps({"lines": [{"line_id": line, "orig": "line 1"}]}),))
    answer(conn, "norm-check", {"lines": [{"line_id": line, "text": "Line one"}]})
    conn.execute("UPDATE line_text SET text = ? WHERE line_id = ?", (now, line))
    layers.apply_norm_decisions(conn)
    assert conn.execute("SELECT norm FROM line_norm WHERE line_id = ?", (line,)).fetchone()[0] == norm


def test_pages_called_different_are_not_asked_about_again(tmp_path):
    from metrikon.review.tasks import build_failed_stitch_tasks
    c = db.init(tmp_path / "b.db")
    c.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages, sha256, bytes)"
              " VALUES ('d', 'f', 'd.pdf', 'x', 2, 'h', 1)")
    for p in ("d/000", "d/001"):
        c.execute("INSERT INTO scan_pass (id, document_id, pdf_page, width, height, dpi, image_path)"
                  " VALUES (?, 'd', ?, 1, 1, 150, 'x.png')", (p, int(p[-1])))
        c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?, 'd', ?)", (p, int(p[-1])))
        c.execute("INSERT INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?, ?)", (p, p))
    c.execute("INSERT INTO stitch_pair (document_id, pass_a, pass_b, n_inliers, inlier_ratio,"
              " overlap_frac, agreement, verdict) VALUES ('d', 'd/000', 'd/001', 9, 0.5, 0.2, 0.5, 'overlap')")
    c.execute("INSERT INTO human_pair (pass_a, pass_b, verdict, reviewer)"
              " VALUES ('d/000', 'd/001', 'different', 'Anna')")
    assert build_failed_stitch_tasks(c) == 0
    c.execute("DELETE FROM human_pair")
    assert build_failed_stitch_tasks(c) == 1
