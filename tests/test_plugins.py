"""Plugins: the ``metrikon.plugins`` entry-point group (metrikon/plugins.py).

End to end, a fake plugin is installed the way pip would leave it: a module
plus a ``*.dist-info`` folder with ``entry_points.txt``, in a folder on
``PYTHONPATH``. No real third-party package is involved. Each command runs in
a subprocess with a clean environment, on a project with one small PDF.

In process, the loader is tested with fake entry points and fresh copies of
the stage registry.

Nothing here needs Kraken, Tesseract, models or the network.
"""
from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pymupdf
import pytest

from metrikon import doctor, pipeline, plugins

REPO = Path(__file__).resolve().parents[1]

GOOD = """
from metrikon import pipeline


def cmd_fake(args):
    print(f"fake ran (times={args.times})")
    return 0


def _pending(conn):
    return conn.execute("SELECT COUNT(*) FROM document").fetchone()[0]


def register(subparsers):
    p = subparsers.add_parser("fake-cmd", help="a command of the fake plugin")
    p.add_argument("--times", type=int, default=1)
    p.set_defaults(fn=cmd_fake)
    pipeline.NEEDS["fake-tool"] = lambda: None
    # pipeline.register raises on a second call: the loader must call this once
    pipeline.register(pipeline.Stage("fake", "the fake plugin's stage", ["fake-cmd"],
                                     _pending, "documents", needs=("fake-tool",)),
                      after="classify")
"""

HALF = """
from metrikon import pipeline


def register(subparsers):
    subparsers.add_parser("half-cmd").set_defaults(fn=lambda a: 0)
    pipeline.NEEDS["half-tool"] = lambda: None
    pipeline.register(pipeline.Stage("half", "half registered", ["half-cmd"],
                                     lambda c: 1, "things"))
    raise RuntimeError("half-way\\nthrough")
"""

BAD_IMPORT = """
import metrikon_no_such_module_for_tests  # noqa: F401


def register(subparsers):
    pass
"""

TAKEN = """
def register(subparsers):
    subparsers.add_parser("status").set_defaults(fn=lambda a: 99)
"""


# ---------------------------------------------------------------- helpers

def install(site: Path, dist: str, module: str, source: str, entry: str) -> None:
    """Install ``module`` as distribution ``dist`` with one metrikon.plugins entry."""
    site.mkdir(parents=True, exist_ok=True)
    (site / f"{module}.py").write_text(textwrap.dedent(source), encoding="utf-8")
    info = site / f"{dist}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0\n",
                                   encoding="utf-8")
    (info / "entry_points.txt").write_text(
        f"[metrikon.plugins]\n{entry} = {module}:register\n", encoding="utf-8")


def make_env(tools: Path, site: Path | None, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    tools.mkdir(parents=True, exist_ok=True)
    path = [str(REPO)] + ([str(site)] if site else []) + [env.get("PYTHONPATH", "")]
    env.update(METRIKON_TOOLS=str(tools), PYTHONPATH=os.pathsep.join(path),
               PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8", **extra)
    return env


def cli(env, cwd: Path, *args, ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, "-m", "metrikon", *map(str, args)], cwd=cwd,
                          env=env, capture_output=True, text=True, timeout=120, check=False)
    if ok:
        assert proc.returncode == 0, (
            f"`metrikon {' '.join(map(str, args))}` exited {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}")
    return proc


def status_rows(out: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in
            re.finditer(r"^  (\S+)\s+(.*)$", out, re.MULTILINE)]


def warnings_in(stderr: str) -> list[str]:
    return [ln for ln in stderr.splitlines() if ln.startswith("metrikon: plugin ")]


# --------------------------------------------------------------- fixtures

@pytest.fixture(scope="module")
def sites(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("sites")
    good, mixed = root / "good", root / "mixed"
    install(good, "fakeplug", "fakeplug", GOOD, "fake")
    install(mixed, "fakeplug", "fakeplug", GOOD, "fake")
    install(mixed, "halfplug", "halfplug", HALF, "half")
    install(mixed, "badplug", "badplug", BAD_IMPORT, "bad")
    install(mixed, "takenplug", "takenplug", TAKEN, "taken")
    return {"good": good, "mixed": mixed}


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    """A project with one small PDF added, made without any plugin."""
    work = tmp_path_factory.mktemp("work")
    env = make_env(work / "tools", None)
    proj = work / "proj"
    cli(env, work, "init", proj, "--name", "Plugins")
    doc = pymupdf.open()
    doc.new_page(width=200, height=300).insert_text((20, 60), "page")
    (work / "page.pdf").write_bytes(doc.tobytes())
    cli(env, proj, "add", work / "page.pdf")
    return proj


@pytest.fixture()
def fresh(tmp_path, project) -> Path:
    dst = tmp_path / "proj"
    shutil.copytree(project, dst)
    return dst


def env_for(tmp_path: Path, site: Path | None, **extra: str) -> dict[str, str]:
    return make_env(tmp_path / "tools", site, **extra)


# ---------------------------------------------------------- end to end

def test_plugin_stage_appears_in_status_after_the_named_stage(tmp_path, sites, project):
    proc = cli(env_for(tmp_path, sites["good"]), project, "status")
    rows = status_rows(proc.stdout)
    names = [n for n, _ in rows]
    assert names[names.index("classify") + 1] == "fake"
    assert dict(rows)["fake"] == "1 documents to do"
    assert warnings_in(proc.stderr) == []


def test_plugin_command_dispatches_and_is_listed_in_help(tmp_path, sites, project):
    env = env_for(tmp_path, sites["good"])
    assert "fake ran (times=3)" in cli(env, project, "fake-cmd", "--times", "3").stdout
    helptext = cli(env, project, "--help").stdout
    assert re.search(r"^\s+fake-cmd\s+a command of the fake plugin", helptext, re.MULTILINE)


def test_run_only_reaches_the_plugin_stage(tmp_path, sites, fresh):
    env = env_for(tmp_path, sites["good"])
    dry = cli(env, fresh, "run", "--only", "fake", "--dry-run")
    assert "would run `metrikon fake-cmd` (1 documents)" in dry.stdout
    # `run` builds the command line again for the stage: the command must be there,
    # and the plugin's register() must not run a second time (it would raise).
    proc = cli(env, fresh, "run", "--only", "fake")
    assert re.search(r"^> fake\s+the fake plugin's stage \(1 documents\)", proc.stdout,
                     re.MULTILINE)
    assert "fake ran (times=1)" in proc.stdout
    assert "1 stage(s) ran" in proc.stdout
    assert warnings_in(proc.stderr) == []


def test_broken_plugins_only_warn_once_and_leave_nothing_behind(tmp_path, sites, fresh):
    env = env_for(tmp_path, sites["mixed"])
    proc = cli(env, fresh, "status")
    warned = warnings_in(proc.stderr)
    assert len(warned) == 3, proc.stderr
    assert any("'half' (halfplug:register)" in w and "RuntimeError: half-way through" in w
               for w in warned)
    assert any("'bad' (badplug:register)" in w and "ModuleNotFoundError" in w for w in warned)
    assert any("'taken' (takenplug:register)" in w and "conflicting subparser" in w
               for w in warned)
    names = [n for n, _ in status_rows(proc.stdout)]
    assert "fake" in names and "half" not in names                     # taken back
    assert "half-cmd" in cli(env, fresh, "half-cmd", ok=False).stderr  # invalid choice

    run = cli(env, fresh, "run", "--only", "fake")                     # several main() calls
    assert "fake ran" in run.stdout
    assert len(warnings_in(run.stderr)) == 3                           # once per process

    unknown = cli(env, fresh, "run", "--only", "half", ok=False)
    assert unknown.returncode == 2 and "no stage 'half'" in unknown.stdout


def test_doctor_lists_plugins(tmp_path, sites, project):
    proc = cli(env_for(tmp_path, sites["mixed"]), project, "doctor", ok=False)
    lines = proc.stdout.splitlines()
    fake = next(ln for ln in lines if "plugin fake" in ln)
    assert fake.split()[0] == "ok"
    assert "fakeplug:register (fakeplug 1.0); commands fake-cmd; stages fake" in fake
    half = lines.index(next(ln for ln in lines if "plugin half" in ln))
    assert lines[half].split()[0] == "warn" and "RuntimeError: half-way through" in lines[half]
    assert "fix: fix or uninstall halfplug" in lines[half + 1]
    for name in ("bad", "taken"):
        assert next(ln for ln in lines if f"plugin {name}" in ln).split()[0] == "warn"


def test_no_plugins_env_loads_none(tmp_path, sites, project):
    env = env_for(tmp_path, sites["mixed"], METRIKON_NO_PLUGINS="1")
    proc = cli(env, project, "status")
    assert "fake" not in [n for n, _ in status_rows(proc.stdout)]
    assert warnings_in(proc.stderr) == []
    doc = cli(env, project, "doctor", ok=False).stdout
    assert re.search(r"skip\s+plugins\s+disabled by METRIKON_NO_PLUGINS \(4 installed\)", doc)


def test_without_plugins_doctor_says_none(tmp_path, project):
    doc = cli(env_for(tmp_path, None), project, "doctor", ok=False).stdout
    assert re.search(r"skip\s+plugins\s+none installed", doc)


# ------------------------------------------------------------ in process

class EP:
    """Stands in for importlib.metadata.EntryPoint."""

    def __init__(self, name, register, dist=None):
        self.name, self.value, self.dist = name, f"{name}_mod:register", dist
        self._register = register

    def load(self):
        if isinstance(self._register, BaseException):
            raise self._register
        return self._register


@pytest.fixture()
def fresh_state(monkeypatch):
    """No plugin loaded yet, private copies of the stage registry and the needs."""
    monkeypatch.setattr(plugins, "_loaded", None)
    monkeypatch.delenv(plugins.DISABLE_ENV, raising=False)
    monkeypatch.setattr(pipeline, "STAGES", list(pipeline.STAGES))
    monkeypatch.setattr(pipeline, "NEEDS", dict(pipeline.NEEDS))

    def use(*eps):
        monkeypatch.setattr(plugins, "_entry_points", lambda: sorted(eps, key=lambda e: e.name))
    return use


def parser() -> tuple[argparse.ArgumentParser, argparse.Action]:
    p = argparse.ArgumentParser(prog="metrikon")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND", prog="metrikon")
    sub.add_parser("status", help="built in").set_defaults(fn="builtin-status")
    return p, sub


def stage_names() -> list[str]:
    return [s.name for s in pipeline.STAGES]


def test_register_runs_once_and_commands_reach_every_later_parser(fresh_state):
    calls = []

    def register(sub):
        calls.append(sub)
        sub.add_parser("x-cmd", help="from x", aliases=["x"]).set_defaults(fn="x")
        pipeline.register(pipeline.Stage("x", "x stage", ["x-cmd"], lambda c: 0), after="htr")

    fresh_state(EP("x", register))
    p1, sub1 = parser()
    [pl] = plugins.load(sub1)
    p2, sub2 = parser()
    assert plugins.load(sub2) == [pl]
    assert len(calls) == 1
    assert pl.ok and pl.stages == ["x"] and set(pl.commands) == {"x-cmd", "x"}
    for p in (p1, p2):
        assert p.parse_args(["x-cmd"]).fn == "x"
        assert p.parse_args(["x"]).fn == "x"
        assert p.parse_args(["status"]).fn == "builtin-status"
        assert re.search(r"^\s+x-cmd \(x\)\s+from x", p.format_help(), re.MULTILINE)
    assert stage_names().count("x") == 1
    assert stage_names()[stage_names().index("htr") + 1] == "x"


def test_first_load_without_a_parser_still_gives_later_parsers_the_commands(fresh_state):
    fresh_state(EP("x", lambda sub: sub.add_parser("x-cmd").set_defaults(fn="x")))
    [pl] = plugins.load()                       # e.g. doctor.run() outside the CLI
    assert pl.ok and set(pl.commands) == {"x-cmd"}
    p, sub = parser()
    plugins.load(sub)
    assert p.parse_args(["x-cmd"]).fn == "x"
    assert p.parse_args(["x-cmd"]).cmd == "x-cmd"


def test_failing_plugin_is_taken_back_and_warned_about_once(fresh_state, capsys):
    stages, needs = stage_names(), dict(pipeline.NEEDS)

    def half(sub):
        sub.add_parser("h-cmd", help="half").set_defaults(fn="h")
        pipeline.NEEDS["h-tool"] = lambda: None
        pipeline.register(pipeline.Stage("h", "h", ["h-cmd"], lambda c: 1))
        raise ValueError("broken\non two lines")

    def good(sub):
        sub.add_parser("g-cmd", help="good").set_defaults(fn="g")

    fresh_state(EP("h", half), EP("g", good), EP("i", ImportError("no module 'deps'")))
    sub = parser()[1]
    help_before = len(sub._choices_actions)
    loaded = {pl.name: pl for pl in plugins.load(sub)}
    assert loaded["g"].ok
    assert loaded["h"].error == "ValueError: broken on two lines"
    assert loaded["h"].trace[-2:] == ["ValueError: broken", "on two lines"]   # -v shows it
    assert loaded["i"].error == "ImportError: no module 'deps'"
    assert loaded["h"].commands == {} and loaded["h"].stages == []
    assert stage_names() == stages and pipeline.NEEDS == needs
    assert "h-cmd" not in sub.choices
    assert len(sub._choices_actions) == help_before + 1           # only g-cmd
    err = capsys.readouterr().err.splitlines()
    assert err == [
        "metrikon: plugin 'h' (h_mod:register) failed, skipped: ValueError: broken on two lines",
        "metrikon: plugin 'i' (i_mod:register) failed, skipped: ImportError: no module 'deps'",
    ]
    p2, sub2 = parser()
    plugins.load(sub2)
    assert capsys.readouterr().err == ""
    assert p2.parse_args(["g-cmd"]).fn == "g"
    with pytest.raises(SystemExit):
        p2.parse_args(["h-cmd"])
    capsys.readouterr()


def test_plugin_taking_a_builtin_name_fails_alone(fresh_state, capsys):
    fresh_state(EP("t", lambda sub: sub.add_parser("status").set_defaults(fn="hijack")))
    p, sub = parser()
    [pl] = plugins.load(sub)
    assert not pl.ok and "conflicting subparser" in pl.error
    assert p.parse_args(["status"]).fn == "builtin-status"
    assert "plugin 't'" in capsys.readouterr().err


def test_plugin_calling_sys_exit_does_not_stop_metrikon(fresh_state, capsys):
    def leave(sub):
        raise SystemExit(3)

    fresh_state(EP("q", leave))
    [pl] = plugins.load(parser()[1])
    assert pl.error == "SystemExit: 3"
    capsys.readouterr()


def test_disabled_by_the_environment(fresh_state, monkeypatch):
    called = []
    fresh_state(EP("x", called.append))
    monkeypatch.setenv(plugins.DISABLE_ENV, "1")
    assert plugins.load(parser()[1]) == [] and called == []


def test_doctor_rows(monkeypatch):
    ok = plugins.Plugin("a", "a_mod:register", "a-pkg 2.0", stages=["sa"],
                        commands={"a-cmd": argparse.ArgumentParser()})
    bad = plugins.Plugin("b", "b_mod:register", "b-pkg 0.1", error="ImportError: x",
                         trace=["Traceback", "ImportError: x"])
    empty = plugins.Plugin("c", "c_mod:register")
    monkeypatch.setattr(doctor, "_plugins", lambda: ([ok, bad, empty], False, 3))
    rows = {r.name: r for r in doctor.check_plugins()}
    assert rows["plugin a"].status == "ok"
    assert rows["plugin a"].detail == "a_mod:register (a-pkg 2.0); commands a-cmd; stages sa"
    assert rows["plugin b"].status == "warn"
    assert rows["plugin b"].detail == "b_mod:register: ImportError: x"
    assert rows["plugin b"].hint.startswith("fix or uninstall b-pkg")
    assert rows["plugin b"].extra[-1] == "ImportError: x"
    assert rows["plugin c"].detail == "c_mod:register; adds nothing"
    text = doctor.render(doctor.check_plugins(), verbose=True)
    assert ". ImportError: x" in text
    # a broken plugin is a warning: doctor's exit code stays 0
    monkeypatch.setattr(doctor, "CHECKS", [("plugins", doctor.check_plugins, False, False)])
    assert doctor.run(out=io.StringIO()) == 0
