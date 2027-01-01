"""``metrikon add`` / ``status`` / ``run`` and the stage registry.

CLI behaviour is tested end to end on the synthetic archive, one subprocess
per command with a clean environment (the isolation style of
``test_pipeline_synthetic.py``). ``METRIKON_TOOLS`` points to an empty
temporary folder, so no Kraken virtualenv or model can be found: the
``segment`` stage must report that it needs Kraken, whatever is installed on
the machine running the tests. The registry (``pipeline.register``) is also
tested in-process on a copy of the stage list.

Nothing here needs Kraken, Tesseract, models or the network.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

from metrikon import db, pipeline

REPO = Path(__file__).resolve().parents[1]
GENERATOR = REPO / "examples" / "make_synthetic_archive.py"


# ---------------------------------------------------------------- helpers

def make_env(tools: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    tools.mkdir(parents=True, exist_ok=True)
    env.update(METRIKON_TOOLS=str(tools), METRIKON_NO_PLUGINS="1",
               PYTHONPATH=str(REPO) + os.pathsep + env.get("PYTHONPATH", ""),
               PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8")
    return env


def run_cli(env, cwd: Path, *args, ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, "-m", "metrikon", *map(str, args)], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    if ok:
        assert proc.returncode == 0, (
            f"`metrikon {' '.join(map(str, args))}` exited {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}")
    return proc


def query(proj: Path, sql: str, params=()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(proj / "data" / "archive.db")
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def count(proj: Path, table: str, where: str = "1") -> int:
    return query(proj, f"SELECT COUNT(*) n FROM {table} WHERE {where}")[0]["n"]


def stage_lines(out: str) -> dict[str, str]:
    """``status``: stage -> state text.  ``run``: stage -> the rest of its line."""
    found = {}
    for line in out.splitlines():
        m = re.match(r"^(?:  |[->!] )(\S+)\s+(.*)$", line)
        if m and m.group(1) in {s.name for s in pipeline.STAGES} | {"ext"}:
            found[m.group(1)] = m.group(2)
    return found


def pdf(path: Path, text: str, pages: int = 1) -> Path:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page(width=200, height=300).insert_text((20, 60), f"{text} {i}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(doc.tobytes())
    return path


# --------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def env(tmp_path_factory):
    return make_env(tmp_path_factory.mktemp("tools"))


@pytest.fixture(scope="module")
def archive(tmp_path_factory, env) -> Path:
    z = tmp_path_factory.mktemp("synthetic") / "synthetic-archive.zip"
    gen = subprocess.run([sys.executable, "-W", "ignore", str(GENERATOR), "--out", str(z)],
                         env=env, capture_output=True, text=True, timeout=120, check=False)
    assert gen.returncode == 0, gen.stderr
    return z


@pytest.fixture(scope="module")
def empty_project(tmp_path_factory, env) -> Path:
    proj = tmp_path_factory.mktemp("work") / "empty"
    run_cli(env, proj.parent, "init", proj)
    return proj


@pytest.fixture(scope="module")
def added_project(tmp_path_factory, env, archive) -> Path:
    """A project with the synthetic archive added and nothing else run. Read-only:
    tests that change things work on a copy (``fresh``)."""
    proj = tmp_path_factory.mktemp("work") / "added"
    run_cli(env, proj.parent, "init", proj, "--name", "Synthetic")
    run_cli(env, proj, "add", archive)
    return proj


@pytest.fixture()
def fresh(tmp_path, added_project) -> Path:
    dst = tmp_path / "project"
    shutil.copytree(added_project, dst)
    return dst


# ------------------------------------------------------------------ status

def test_status_of_an_empty_project_suggests_add(env, empty_project):
    out = run_cli(env, empty_project, "status").stdout
    assert f"project   {empty_project.resolve()}" in out
    assert "0 documents, 0 pages, 0 sheets" in out
    assert "next      metrikon add" in out
    assert "metrikon run" not in out
    assert not stage_lines(out)                         # no stage table before there is data


def test_status_after_add_lists_due_stages_and_kraken_as_missing(env, added_project):
    out = run_cli(env, added_project, "status").stdout
    assert "4 documents, 5 pages, 5 sheets" in out
    st = stage_lines(out)
    assert set(st) == {s.name for s in pipeline.STAGES}
    assert st["stitch"] == "1 documents to do"         # only the two-pass letter
    assert st["templates"] == "5 sheets to do"
    assert st["classify"] == "5 sheets to do"
    assert st["segment"].startswith("5 sheets to do  - needs Kraken")
    assert str(Path(env["METRIKON_TOOLS"]) / ".venv-kraken") in st["segment"]
    for name in ("assemble", "dedup", "htr", "layers", "facts", "persons", "identity",
                 "gedcom", "search-index"):
        assert st[name] == "up to date", name
    assert "review    0 open cards" in out
    assert "next      metrikon run   (first due: metrikon stitch --new)" in out


def test_status_does_not_change_anything(env, fresh):
    before = (count(fresh, "sheet"), count(fresh, "scan_pass"), count(fresh, "stitch_pair"))
    run_cli(env, fresh, "status")
    run_cli(env, fresh, "status")
    assert (count(fresh, "sheet"), count(fresh, "scan_pass"),
            count(fresh, "stitch_pair")) == before


# --------------------------------------------------------------------- run

@pytest.fixture(scope="module")
def scenario(tmp_path_factory, env, added_project):
    """dry run, first run, status, second run -- in this order, on one project."""
    proj = tmp_path_factory.mktemp("scenario") / "project"
    shutil.copytree(added_project, proj)
    s = {"proj": proj}
    s["dry"] = run_cli(env, proj, "run", "--dry-run").stdout
    s["after_dry"] = {t: count(proj, t) for t in
                      ("sheet", "stitch_pair", "sheet_class", "sheet_template_desc",
                       "review_task", "sheet_pass")}
    s["sheet_files_after_dry"] = sorted(p.name for p in (proj / "data" / "sheets").glob("*"))
    s["first"] = run_cli(env, proj, "run").stdout
    s["status"] = run_cli(env, proj, "status").stdout
    s["second"] = run_cli(env, proj, "run").stdout
    return s


def test_dry_run_runs_nothing(scenario):
    out = scenario["dry"]
    assert "would run `metrikon stitch --new` (1 documents)" in out
    assert "would run `metrikon templates --verify`" in out
    assert "would run `metrikon classify`" in out
    assert re.search(r"^- segment\s+5 sheets waiting, skipped: needs Kraken", out, re.MULTILINE)
    assert "0 stage(s) ran" in out
    assert "orientation cards" not in out                # the queue was not built either
    assert not any(line.startswith("> ") and "would run" not in line
                   for line in out.splitlines())
    after = scenario["after_dry"]
    assert after == {"sheet": 5, "stitch_pair": 0, "sheet_class": 0,
                     "sheet_template_desc": 0, "review_task": 0, "sheet_pass": 5}
    assert scenario["sheet_files_after_dry"] == []           # no stitched image was written


def test_run_runs_the_due_stages_and_fills_the_queue(scenario):
    out, proj = scenario["first"], scenario["proj"]
    ran = [name for name, rest in stage_lines(out).items()
           if re.search(r"^\S.*\(\d+ \w+\)$", rest) and f"> {name}" in out]
    assert ran == ["stitch", "assemble", "templates", "classify"]
    for name in ran:
        assert re.search(rf"^> {name}\s", out, re.MULTILINE)
    assert "4 stage(s) ran" in out
    assert re.search(r"^- segment\s+4 sheets waiting, skipped: needs Kraken", out, re.MULTILINE)
    assert re.search(r"^- dedup\s+up to date", out, re.MULTILINE)

    # stitch found the overlap, assemble glued it: 5 passes -> 4 sheets
    assert count(proj, "stitch_pair", "verdict = 'overlap'") == 1
    assert count(proj, "sheet") == 4 and count(proj, "sheet_pass") == 5
    assert count(proj, "sheet", "stitch_state = 'confirmed'") == 1
    assert count(proj, "sheet_class") == 4
    assert count(proj, "sheet_template_desc") > 0
    # the queue got its cards and the summary says how many
    open_cards = count(proj, "review_task", "state = 'open'")
    assert open_cards > 0
    assert "open cards in the queue: " + str(open_cards) in out
    assert f"Review: {open_cards} open cards" in out and "metrikon serve" in out


def test_status_after_run_shows_segment_as_the_only_open_stage(scenario):
    st = stage_lines(scenario["status"])
    assert st["segment"].startswith("4 sheets to do  - needs Kraken")
    assert {n for n, v in st.items() if v != "up to date"} == {"segment"}
    assert "next      metrikon run" not in scenario["status"]     # nothing runnable is left
    assert re.search(r"review\s+\d+ open cards  -> metrikon serve", scenario["status"])


def test_second_run_reports_everything_up_to_date_except_segment(scenario):
    out = scenario["second"]
    st = stage_lines(out)
    assert {n for n, v in st.items() if v != "up to date"} == {"segment"}
    assert st["segment"].startswith("4 sheets waiting, skipped: needs Kraken")
    assert "0 stage(s) ran" in out
    assert not re.search(r"^> ", out, re.MULTILINE)
    # no new cards, no duplicates of the old ones
    assert count(scenario["proj"], "review_task", "state = 'open'") == len(
        query(scenario["proj"], "SELECT DISTINCT kind, target FROM review_task"))


def test_run_only_runs_just_that_stage(env, fresh):
    out = run_cli(env, fresh, "run", "--only", "classify").stdout
    assert set(stage_lines(out)) == {"classify"}
    assert re.search(r"^> classify\s", out, re.MULTILINE) and "1 stage(s) ran" in out
    assert count(fresh, "sheet_class") == 5                  # 5 single sheets: stitch never ran
    assert count(fresh, "stitch_pair") == 0
    assert count(fresh, "sheet_template_desc") == 0
    assert count(fresh, "sheet", "stitch_state = 'confirmed'") == 0


def test_run_only_takes_several_stages_and_keeps_pipeline_order(env, fresh):
    out = run_cli(env, fresh, "run", "--only", "classify, templates").stdout
    assert list(stage_lines(out)) == ["templates", "classify"]
    assert "2 stage(s) ran" in out
    again = run_cli(env, fresh, "run", "--only", "templates").stdout
    assert re.search(r"^- templates\s+up to date", again, re.MULTILINE) and "0 stage(s) ran" in again


def test_run_only_a_stage_whose_tools_are_missing_skips_it(env, fresh):
    proc = run_cli(env, fresh, "run", "--only", "segment")
    assert re.search(r"^- segment\s+5 sheets waiting, skipped: needs Kraken", proc.stdout, re.MULTILINE)
    assert "0 stage(s) ran" in proc.stdout and proc.returncode == 0


def test_run_until_stops_after_that_stage(env, fresh):
    out = run_cli(env, fresh, "run", "--until", "templates").stdout
    assert list(stage_lines(out)) == ["apply", "stitch", "assemble", "dedup", "templates"]
    assert "3 stage(s) ran" in out
    assert "classify" not in out
    assert count(fresh, "sheet_template_desc") > 0
    assert count(fresh, "sheet_class") == 0
    assert count(fresh, "sheet") == 4                        # assemble did run
    # a following plain run does the rest
    rest = run_cli(env, fresh, "run").stdout
    assert re.search(r"^> classify\s", rest, re.MULTILINE) and "1 stage(s) ran" in rest
    assert count(fresh, "sheet_class") == 4


@pytest.mark.parametrize("args", [["--only", "nope"], ["--until", "nope"],
                                  ["--only", "classify,nope"], ["--only", "classify",
                                                                "--until", "typo"]])
def test_unknown_stage_name_exits_with_2_and_runs_nothing(env, fresh, args):
    proc = run_cli(env, fresh, "run", *args, ok=False)
    assert proc.returncode == 2
    assert re.search(r"no stage '(nope|typo)'", proc.stdout)
    assert "stitch, assemble, dedup, templates, classify, segment" in proc.stdout
    assert count(fresh, "sheet_class") == 0 and count(fresh, "stitch_pair") == 0


# ---------------------------------------------------------- extension stage

EXT_SCRIPT = """
import json, sys
from metrikon import pipeline
from metrikon.cli import main
spec = json.loads(sys.argv[1])
pipeline.register(pipeline.Stage("ext", "extension stage", spec["argv"],
                  lambda c: spec["left"], "things"), after=spec.get("after"))
sys.exit(main(sys.argv[2:]))
"""


def run_with_extension(env, cwd: Path, spec: dict, *args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", EXT_SCRIPT, json.dumps(spec), *map(str, args)],
                          cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
                          check=False)


def test_extension_stage_sits_after_the_named_one_in_run_and_status(env, fresh):
    spec = {"argv": ["stats"], "left": 2, "after": "classify"}
    dry = run_with_extension(env, fresh, spec, "run", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    names = list(stage_lines(dry.stdout))
    assert names[names.index("classify") + 1] == "ext"
    assert "would run `metrikon stats` (2 things)" in dry.stdout
    status = run_with_extension(env, fresh, spec, "status")
    assert status.returncode == 0, status.stderr
    assert stage_lines(status.stdout)["ext"] == "2 things to do"


def test_extension_stage_really_runs_and_a_failing_one_stops_the_run(env, fresh):
    ok = run_with_extension(env, fresh, {"argv": ["stats"], "left": 1}, "run", "--only", "ext")
    assert ok.returncode == 0, ok.stderr
    assert re.search(r"^> ext\s+extension stage \(1 things\)", ok.stdout, re.MULTILINE)
    assert "1 stage(s) ran" in ok.stdout and "documents" in ok.stdout      # `stats` output

    bad = run_with_extension(env, fresh, {"argv": ["add", "/no/such/path"], "left": 1,
                                          "after": "stitch"}, "run")
    assert bad.returncode == 1
    assert "! ext failed with exit code 1" in bad.stdout
    assert not re.search(r"^> (assemble|templates|classify)", bad.stdout, re.MULTILINE)
    assert count(fresh, "sheet_class") == 0


# ------------------------------------------------- registry (in-process)

@pytest.fixture()
def stages(monkeypatch):
    copy = list(pipeline.STAGES)
    monkeypatch.setattr(pipeline, "STAGES", copy)
    return copy


def names() -> list[str]:
    return [s.name for s in pipeline.STAGES]


def ext(name="ext", left=1, **kw) -> pipeline.Stage:
    return pipeline.Stage(name, f"stage {name}", ["stats"], lambda c: left, "things", **kw)


def test_register_inserts_after_a_named_stage(stages):
    before = names()
    pipeline.register(ext("a"), after="stitch")
    pipeline.register(ext("b"), after="a")
    pipeline.register(ext("c"), after=before[-1])         # after the last one
    i = before.index("stitch") + 1
    assert names() == [*before[:i], "a", "b", *before[i:], "c"]
    assert pipeline.stage("b").title == "stage b"


def test_register_without_after_appends(stages):
    before = names()
    pipeline.register(ext("tail"))
    assert names() == [*before, "tail"]


def test_register_duplicate_name_raises_and_changes_nothing(stages):
    before = names()
    with pytest.raises(ValueError, match="already exists"):
        pipeline.register(ext("classify"))
    pipeline.register(ext("once"))
    with pytest.raises(ValueError, match="'once' already exists"):
        pipeline.register(ext("once"), after="stitch")
    assert names() == [*before, "once"]


def test_register_after_an_unknown_stage_raises(stages):
    before = names()
    with pytest.raises(ValueError, match="no stage 'missing'"):
        pipeline.register(ext("x"), after="missing")
    assert names() == before


def test_stage_lookup_error_lists_the_stages(stages):
    with pytest.raises(KeyError, match="stitch"):
        pipeline.stage("nope")


def test_builtin_stages_are_unique_ordered_and_well_formed():
    ns = [s.name for s in pipeline.STAGES]
    assert len(ns) == len(set(ns))
    assert ns.index("stitch") < ns.index("assemble") < ns.index("templates") \
        < ns.index("classify") < ns.index("segment") < ns.index("htr")
    for s in pipeline.STAGES:
        assert s.argv and callable(s.pending) and s.unit
        assert set(s.needs) <= set(pipeline.NEEDS), s.name


@pytest.fixture()
def conn_with_doc(tmp_path):
    conn = db.init(tmp_path / "x.db")
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages, sha256,"
                 " bytes) VALUES ('f/d','f','d.pdf','d.pdf',1,'abc',1)")
    conn.commit()
    yield conn
    conn.close()


def render(conn) -> str:
    buf = io.StringIO()
    pipeline.print_status(conn, out=buf)
    return buf.getvalue()


def test_status_shows_extension_stage_states(stages, conn_with_doc, monkeypatch):
    pipeline.register(ext("busy", left=3), after="classify")
    pipeline.register(ext("done", left=0), after="busy")

    def broken(conn):
        raise sqlite3.OperationalError("no such table: extension_table")

    pipeline.register(pipeline.Stage("old-db", "needs a new table", ["stats"], broken, "rows"),
                      after="done")
    monkeypatch.setitem(pipeline.NEEDS, "gpu", lambda: "a GPU (not found)")
    pipeline.register(ext("heavy", left=5, needs=("gpu",)), after="old-db")

    text = render(conn_with_doc)
    st = stage_lines(text)
    assert st["busy"] == "3 things to do"
    assert st["done"] == "up to date"
    assert st["old-db"] == "unknown (no such table: extension_table)"
    assert st["heavy"] == "5 things to do  - needs a GPU (not found)"
    order = [line.split()[0] for line in text.splitlines() if line.startswith("  ")]
    assert order.index("busy") == order.index("classify") + 1
    # the first due stage that can run is the suggested next step
    assert "next      metrikon run   (first due: metrikon stats)" in text


def test_status_does_not_suggest_a_non_default_stage(stages, conn_with_doc):
    pipeline.register(ext("manual", left=9, default=False))
    text = render(conn_with_doc)
    assert stage_lines(text)["manual"] == "9 things to do"
    assert "first due" not in text


def test_non_default_stage_is_not_part_of_a_plain_run(stages, conn_with_doc, monkeypatch):
    pipeline.register(ext("manual", left=9, default=False))
    out = io.StringIO()
    rc = pipeline.run(conn_with_doc, dry_run=True, out=out)
    assert rc == 0 and "manual" not in out.getvalue()
    out = io.StringIO()
    pipeline.run(conn_with_doc, only=["manual"], dry_run=True, out=out)
    assert "would run `metrikon stats` (9 things)" in out.getvalue()


def test_run_dry_run_and_unknown_stage_in_process(stages, conn_with_doc):
    out = io.StringIO()
    assert pipeline.run(conn_with_doc, only=["nope"], out=out) == 2
    assert "no stage 'nope'" in out.getvalue()
    out = io.StringIO()
    assert pipeline.run(conn_with_doc, until="nope", dry_run=True, out=out) == 2


def test_missing_needs_collects_messages(monkeypatch):
    monkeypatch.setitem(pipeline.NEEDS, "a", lambda: "tool A")
    monkeypatch.setitem(pipeline.NEEDS, "b", lambda: None)
    st = ext("n", needs=("a", "b", "unregistered"))
    assert pipeline.missing_needs(st) == ["tool A"]


# ------------------------------------------------------------ `add` command

def test_add_cli_reports_and_is_repeat_safe(tmp_path, env, empty_project):
    proj = tmp_path / "proj"
    run_cli(env, tmp_path, "init", proj)
    src = tmp_path / "in"
    pdf(src / "Folder" / "a.pdf", "a", pages=2)
    pdf(src / "Folder" / "b.pdf", "b")
    first = run_cli(env, proj, "add", src).stdout
    assert "documents added: 2" in first and "pages:            3" in first
    assert "next: metrikon run" in first
    again = run_cli(env, proj, "add", src).stdout
    assert "documents added: 0" in again and "already present:  2" in again
    assert "next:" not in again
    assert count(proj, "document") == 2


def test_add_cli_dry_run_and_verbose_and_limit(tmp_path, env):
    proj = tmp_path / "proj"
    run_cli(env, tmp_path, "init", proj)
    src = tmp_path / "in"
    for n in "abc":
        pdf(src / f"{n}.pdf", n)
    dry = run_cli(env, proj, "add", "--dry-run", src).stdout
    assert "documents would add: 3" in dry and "pages:" not in dry
    assert count(proj, "document") == 0
    out = run_cli(env, proj, "add", "-v", "--limit", "2", src).stdout
    assert out.count("added      ") == 2 and "documents added: 2" in out
    assert count(proj, "document") == 2


def test_add_cli_images_modes(tmp_path, env):
    from PIL import Image
    proj = tmp_path / "proj"
    run_cli(env, tmp_path, "init", proj)
    film = tmp_path / "film"
    film.mkdir()
    for i in range(3):
        Image.new("RGB", (30, 30), (i * 50, 10, 10)).save(film / f"f{i}.jpg")
    assert "documents added: 1" in run_cli(env, proj, "add", film).stdout
    assert count(proj, "scan_pass") == 3
    other = tmp_path / "proj2"
    run_cli(env, tmp_path, "init", other)
    assert "documents added: 3" in run_cli(env, other, "add", "--images", "per-file", film).stdout


def test_add_cli_unknown_path_fails_before_adding_anything(tmp_path, env):
    proj = tmp_path / "proj"
    run_cli(env, tmp_path, "init", proj)
    good = pdf(tmp_path / "good.pdf", "good")
    proc = run_cli(env, proj, "add", good, tmp_path / "missing.zip", ok=False)
    assert proc.returncode == 1
    assert "cannot read" in proc.stderr and "missing.zip" in proc.stderr
    assert count(proj, "document") == 0


def test_add_cli_skips_a_broken_pdf_and_reports_it(tmp_path, env):
    proj = tmp_path / "proj"
    run_cli(env, tmp_path, "init", proj)
    src = tmp_path / "in"
    src.mkdir()
    (src / "a-broken.pdf").write_bytes(b"not a pdf")
    pdf(src / "b-good.pdf", "good")
    proc = run_cli(env, proj, "add", src)
    assert "documents added: 1" in proc.stdout
    assert "skipped:          1" in proc.stdout and "a-broken.pdf" in proc.stdout
    assert count(proj, "document") == 1
