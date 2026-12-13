"""Projects: ``metrikon init``, project discovery, ``-C``/``--project`` and the
shared tools folder.

Paths are resolved once, when ``metrikon.config`` is imported, so everything
that depends on the working directory or on ``METRIKON_*`` runs as a
subprocess with a clean environment (same isolation as
``test_pipeline_synthetic.py``). The pure functions (``find_project``,
``find_tools``, ``path``, ``export_env``) are also tested in-process with
``monkeypatch``, which does not need the import-time constants.

Never run in the checkout itself: ``metrikon.toml`` of a stray project must
not appear in the repository, so every command gets a temporary cwd, and
``METRIKON_TOOLS`` always points to an empty temporary folder (no Kraken, no
models).
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from metrikon import config

REPO = Path(__file__).resolve().parents[1]
ENV_VARS = ("METRIKON_PROJECT", "METRIKON_HOME", "METRIKON_CONFIG", "METRIKON_DATA",
            "METRIKON_DB", "METRIKON_TOOLS")


# ---------------------------------------------------------------- helpers

def clean_env(tools: Path | None, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    env["METRIKON_NO_PLUGINS"] = "1"            # plugins installed here change nothing
    if tools is not None:
        tools.mkdir(parents=True, exist_ok=True)
        env["METRIKON_TOOLS"] = str(tools)
    env.update(PYTHONPATH=str(REPO) + os.pathsep + env.get("PYTHONPATH", ""),
               PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8", **extra)
    return env


def cli(env, cwd: Path, *args, ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, "-m", "metrikon.cli", *map(str, args)], cwd=cwd,
                          env=env, capture_output=True, text=True, timeout=120, check=False)
    if ok:
        assert proc.returncode == 0, (
            f"`metrikon {' '.join(map(str, args))}` exited {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}")
    return proc


def status_project(proc: subprocess.CompletedProcess) -> Path:
    """The path on the ``project   <path>  (<name>)`` line of ``metrikon status``."""
    m = re.search(r"^project\s+(\S.*?)\s{2}\((.*)\)$", proc.stdout, re.MULTILINE)
    assert m, proc.stdout
    return Path(m.group(1))


@pytest.fixture()
def env(tmp_path):
    return clean_env(tmp_path / "tools")


@pytest.fixture()
def elsewhere(tmp_path) -> Path:
    """A working directory that is not inside any project."""
    d = tmp_path / "nowhere"
    d.mkdir()
    return d


# --------------------------------------------------------------------- init

def test_init_creates_the_project(tmp_path, env, elsewhere):
    proj = tmp_path / "my-archive"
    out = cli(env, elsewhere, "init", proj, "--name", "Parish of X", "--languages", "pl,uk").stdout
    assert f"project: {proj}" in out
    for name in ("metrikon.toml", "config/router.toml", ".gitignore", "data/archive.db"):
        assert (proj / name).is_file(), name
        assert str(proj / name) in out

    text = (proj / "metrikon.toml").read_text(encoding="utf-8")
    assert "created by `metrikon init`" in text
    assert "copy to metrikon.toml and edit" not in text
    conf = tomllib.loads(text)
    assert conf["archive"]["name"] == "Parish of X"
    assert conf["archive"]["languages"] == ["pl", "uk"]
    # the rest of the template is untouched
    assert conf["archive"]["target_language"] == "en"
    assert conf["paths"]["router"] == "config/router.toml"

    assert (proj / "config" / "router.toml").read_bytes() == \
        (REPO / "config" / "router.example.toml").read_bytes()
    ignore = (proj / ".gitignore").read_text()
    assert "data/" in ignore.splitlines() and "*.db" in ignore and ".env" in ignore

    conn = sqlite3.connect(proj / "data" / "archive.db")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"document", "scan_pass", "sheet", "review_task"} <= tables
    # the project is self-contained; nothing leaked into the working directory
    assert list(elsewhere.iterdir()) == []


def test_init_without_options_names_the_archive_after_the_folder(tmp_path, env, elsewhere):
    proj = tmp_path / "family-papers"
    cli(env, elsewhere, "init", proj)
    conf = tomllib.loads((proj / "metrikon.toml").read_text(encoding="utf-8"))
    assert conf["archive"]["name"] == "family-papers"
    assert conf["archive"]["languages"] == ["pl", "la", "de", "uk"]      # template default


def test_init_target_language_and_non_ascii_name(tmp_path, env, elsewhere):
    proj = tmp_path / "p"
    cli(env, elsewhere, "init", proj, "--name", "Архів парафії", "--target-language", "uk")
    conf = tomllib.loads((proj / "metrikon.toml").read_text(encoding="utf-8"))
    assert conf["archive"]["name"] == "Архів парафії"
    assert conf["archive"]["target_language"] == "uk"


def test_init_creates_missing_parent_folders(tmp_path, env, elsewhere):
    proj = tmp_path / "a" / "b" / "c"
    cli(env, elsewhere, "init", proj)
    assert (proj / "metrikon.toml").is_file() and (proj / "data" / "archive.db").is_file()


def test_second_init_overwrites_nothing(tmp_path, env, elsewhere):
    proj = tmp_path / "proj"
    cli(env, elsewhere, "init", proj, "--name", "First", "--languages", "pl")
    # the user edits everything init created
    (proj / "metrikon.toml").write_text('[archive]\nname = "Edited by hand"\n', encoding="utf-8")
    (proj / "config" / "router.toml").write_text("# my routing\n", encoding="utf-8")
    (proj / ".gitignore").write_text("mine\n", encoding="utf-8")
    db = proj / "data" / "archive.db"
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages, sha256,"
                 " bytes) VALUES ('f/d','f','d.pdf','d.pdf',1,'abc',1)")
    conn.commit()
    conn.close()

    out = cli(env, elsewhere, "init", proj, "--name", "Second", "--languages", "de").stdout
    assert "everything was already there" in out and "created" not in out.split("next:")[0]
    assert (proj / "metrikon.toml").read_text(encoding="utf-8") == \
        '[archive]\nname = "Edited by hand"\n'
    assert (proj / "config" / "router.toml").read_text(encoding="utf-8") == "# my routing\n"
    assert (proj / ".gitignore").read_text(encoding="utf-8") == "mine\n"
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT id FROM document").fetchall() == [("f/d",)]
    conn.close()


def test_init_completes_a_partial_project(tmp_path, env, elsewhere):
    proj = tmp_path / "partial"
    proj.mkdir()
    (proj / "metrikon.toml").write_text('[archive]\nname = "Mine"\n', encoding="utf-8")
    out = cli(env, elsewhere, "init", proj).stdout
    assert (proj / "metrikon.toml").read_text(encoding="utf-8") == '[archive]\nname = "Mine"\n'
    assert str(proj / "metrikon.toml") not in out        # not reported as created
    for name in ("config/router.toml", ".gitignore", "data/archive.db"):
        assert (proj / name).is_file()


@pytest.mark.parametrize("name", ['Parish "St. Anne"', "C:\\data\\archive"])
def test_init_name_with_special_characters_still_gives_valid_toml(tmp_path, env, elsewhere, name):
    proj = tmp_path / "special"
    cli(env, elsewhere, "init", proj, "--name", name)
    conf = tomllib.loads((proj / "metrikon.toml").read_text(encoding="utf-8"))
    assert conf["archive"]["name"] == name


# --------------------------------------------------------------- discovery

def make_project(root: Path, env, cwd: Path, name: str) -> Path:
    cli(env, cwd, "init", root, "--name", name)
    return root.resolve()


def test_command_in_a_project_subfolder_finds_the_project(tmp_path, env, elsewhere):
    proj = make_project(tmp_path / "arch", env, elsewhere, "Found Me")
    deep = proj / "exports" / "2026" / "may"
    deep.mkdir(parents=True)
    for cwd in (proj, proj / "config", proj / "data", deep):
        out = cli(env, cwd, "status")
        assert status_project(out) == proj, cwd
        assert "(Found Me)" in out.stdout
    # discovery created nothing in the subfolder it started from
    assert list(deep.iterdir()) == []


def test_the_nearest_project_wins(tmp_path, env, elsewhere):
    outer = make_project(tmp_path / "outer", env, elsewhere, "Outer")
    inner = make_project(outer / "nested" / "inner", env, elsewhere, "Inner")
    assert status_project(cli(env, inner / "data", "status")) == inner
    assert status_project(cli(env, outer / "nested", "status")) == outer


def test_environment_beats_the_working_directory(tmp_path, env, elsewhere):
    here = make_project(tmp_path / "here", env, elsewhere, "Here")
    other = make_project(tmp_path / "other", env, elsewhere, "Other")
    pinned = dict(env, METRIKON_PROJECT=str(other))
    assert status_project(cli(pinned, here, "status")) == other
    assert status_project(cli(env, here, "status")) == here


@pytest.mark.parametrize("style", ["-C", "--project", "--project="])
def test_project_option_selects_the_project_from_anywhere(tmp_path, env, elsewhere, style):
    proj = make_project(tmp_path / "chosen", env, elsewhere, "Chosen")
    args = [f"--project={proj}"] if style == "--project=" else [style, str(proj)]
    out = cli(env, elsewhere, *args, "status")
    assert status_project(out) == proj and "(Chosen)" in out.stdout
    # its database, not one in the working directory
    assert (proj / "data" / "archive.db").is_file()
    assert [p.name for p in elsewhere.iterdir()] == []


def test_project_option_accepts_relative_path_and_home(tmp_path, env, elsewhere):
    proj = make_project(tmp_path / "rel", env, elsewhere, "Rel")
    out = cli(env, tmp_path, "-C", "rel", "status")
    assert status_project(out) == proj
    out = cli(dict(env, HOME=str(tmp_path)), elsewhere, "-C", "~/rel", "status")
    assert status_project(out) == proj


def test_project_option_wins_over_environment_and_cwd(tmp_path, env, elsewhere):
    chosen = make_project(tmp_path / "chosen", env, elsewhere, "Chosen")
    wrong = make_project(tmp_path / "wrong", env, elsewhere, "Wrong")
    noisy = dict(env, METRIKON_PROJECT=str(wrong), METRIKON_HOME=str(wrong),
                 METRIKON_DATA=str(wrong / "data"), METRIKON_DB=str(wrong / "data" / "archive.db"),
                 METRIKON_CONFIG=str(wrong / "metrikon.toml"))
    out = cli(noisy, wrong, "-C", chosen, "status")
    assert status_project(out) == chosen and "(Chosen)" in out.stdout


def test_project_option_pointing_at_the_current_project_works_without_restart(
        tmp_path, env, elsewhere):
    proj = make_project(tmp_path / "same", env, elsewhere, "Same")
    assert status_project(cli(env, proj / "config", "-C", proj, "status")) == proj


def test_project_option_must_come_first(tmp_path, env, elsewhere):
    proj = make_project(tmp_path / "p", env, elsewhere, "P")
    bad = cli(env, elsewhere, "status", "-C", proj, ok=False)
    assert bad.returncode == 2 and "unrecognized arguments" in bad.stderr


def test_commands_see_the_chosen_projects_data(tmp_path, env, elsewhere):
    a = make_project(tmp_path / "a", env, elsewhere, "A")
    b = make_project(tmp_path / "b", env, elsewhere, "B")
    pdf = tmp_path / "scan.pdf"
    import pymupdf
    doc = pymupdf.open()
    doc.new_page(width=100, height=100).insert_text((10, 50), "hi")
    pdf.write_bytes(doc.tobytes())
    cli(env, elsewhere, "-C", a, "add", pdf)

    def n_docs(p):
        conn = sqlite3.connect(p / "data" / "archive.db")
        try:
            return conn.execute("SELECT COUNT(*) FROM document").fetchone()[0]
        finally:
            conn.close()

    assert (n_docs(a), n_docs(b)) == (1, 0)


# ------------------------------------------------------------------- tools

PROBE = (
    "from metrikon import config; "
    "print(config.PROJECT); print(config.TOOLS); "
    "print(config.path('models')); print(config.path('venv_htr')); "
    "print(config.path('venv_kraken')); print(config.path('router')); "
    "print(config.path('places')); print(config.path('knowledge'))"
)


def probe(env, cwd: Path) -> dict[str, Path]:
    proc = subprocess.run([sys.executable, "-c", PROBE], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=60, check=True)
    keys = ["project", "tools", "models", "venv_htr", "venv_kraken", "router", "places",
            "knowledge"]
    return dict(zip(keys, map(Path, proc.stdout.split("\n")[:len(keys)])))


def test_metrikon_tools_decides_where_models_live_router_stays_in_the_project(
        tmp_path, elsewhere):
    tools = tmp_path / "shared-tools"
    env = clean_env(tools)
    proj = make_project(tmp_path / "proj", env, elsewhere, "T")
    got = probe(env, proj)
    assert got["project"] == proj and got["tools"] == tools.resolve()
    assert got["models"] == tools.resolve() / "models"
    assert got["venv_htr"] == tools.resolve() / ".venv-htr"
    assert got["venv_kraken"] == tools.resolve() / ".venv-kraken"
    assert got["router"] == proj / "config" / "router.toml"
    assert got["places"] == proj / "config" / "places.csv"
    assert got["knowledge"] == proj / "docs" / "knowledge.md"

    other = clean_env(tmp_path / "other-tools")
    got2 = probe(other, proj)
    assert got2["models"] == (tmp_path / "other-tools").resolve() / "models"
    assert got2["router"] == got["router"]


def test_configured_paths_follow_their_kind(tmp_path, elsewhere):
    env = clean_env(tmp_path / "tools")
    proj = make_project(tmp_path / "proj", env, elsewhere, "T")
    abs_models = tmp_path / "absolute-models"
    (proj / "metrikon.toml").write_text(
        f'[paths]\nmodels = "{abs_models}"\nvenv_kraken = "kr"\nrouter = "mine.toml"\n',
        encoding="utf-8")
    got = probe(env, proj)
    assert got["models"] == abs_models                       # absolute: as is
    assert got["venv_kraken"] == tmp_path.resolve() / "tools" / "kr"   # relative tool: TOOLS
    assert got["router"] == proj / "mine.toml"               # relative other: PROJECT


def test_tools_default_is_a_per_user_folder_when_the_checkout_has_none(
        tmp_path, monkeypatch):
    fake_code = tmp_path / "code"
    fake_code.mkdir()
    monkeypatch.delenv("METRIKON_TOOLS", raising=False)
    monkeypatch.setattr(config, "CODE", fake_code)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    if os.name != "nt":
        assert config.find_tools() == tmp_path / "xdg" / "metrikon"
    # a checkout that already holds models keeps using them
    (fake_code / "models").mkdir()
    assert config.find_tools() == fake_code
    # an explicit METRIKON_TOOLS beats both
    monkeypatch.setenv("METRIKON_TOOLS", str(tmp_path / "explicit"))
    assert config.find_tools() == (tmp_path / "explicit").resolve()


# ------------------------------------------------- in-process: the functions

@pytest.fixture()
def no_env(monkeypatch):
    for v in ENV_VARS:
        monkeypatch.delenv(v, raising=False)


def test_find_project_precedence(tmp_path, monkeypatch, no_env):
    proj = tmp_path / "found"
    (proj / "sub" / "deeper").mkdir(parents=True)
    (proj / config.CONFIG_NAME).write_text("")
    start = proj / "sub" / "deeper"
    assert config.find_project(start) == proj.resolve()

    cfg_dir = tmp_path / "cfgdir"
    cfg_dir.mkdir()
    monkeypatch.setenv("METRIKON_CONFIG", str(cfg_dir / "custom.toml"))
    assert config.find_project(start) == cfg_dir.resolve()      # the folder of the file
    legacy = tmp_path / "legacy"
    monkeypatch.setenv("METRIKON_HOME", str(legacy))
    assert config.find_project(start) == legacy.resolve()
    explicit = tmp_path / "explicit"
    monkeypatch.setenv("METRIKON_PROJECT", str(explicit))
    assert config.find_project(start) == explicit.resolve()     # beats METRIKON_HOME


def test_find_project_without_marker_falls_back_to_the_checkout_or_here(
        tmp_path, monkeypatch, no_env):
    fake_code = tmp_path / "code"
    fake_code.mkdir()
    monkeypatch.setattr(config, "CODE", fake_code)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert config.find_project(empty) == empty.resolve()        # installed: here
    (fake_code / "pyproject.toml").write_text("")
    assert config.find_project(empty) == fake_code              # 0.1 layout: the checkout


def test_path_resolution_with_patched_roots(tmp_path, monkeypatch):
    project, tools = tmp_path / "p", tmp_path / "t"
    monkeypatch.setattr(config, "PROJECT", project)
    monkeypatch.setattr(config, "TOOLS", tools)
    monkeypatch.setattr(config, "settings", lambda: config._merge(
        config.DEFAULTS, {"paths": {"venv_htr": "~/htr-env", "places": "/data/places.csv"}}))
    assert config.path("models") == tools / "models"
    assert config.path("venv_htr") == Path("~/htr-env").expanduser()
    assert config.path("places") == Path("/data/places.csv")
    assert config.path("router") == project / "config" / "router.toml"
    assert set(config.TOOL_KEYS) == {"models", "venv_htr", "venv_kraken"}


def test_export_env_pins_without_overriding(tmp_path, monkeypatch):
    for v in ("METRIKON_PROJECT", "METRIKON_TOOLS"):
        monkeypatch.setenv(v, "placeholder")     # so monkeypatch restores/removes it afterwards
        monkeypatch.delenv(v)
    monkeypatch.setattr(config, "PROJECT", tmp_path / "p")
    monkeypatch.setattr(config, "TOOLS", tmp_path / "t")
    config.export_env()
    assert os.environ["METRIKON_PROJECT"] == str(tmp_path / "p")
    assert os.environ["METRIKON_TOOLS"] == str(tmp_path / "t")
    monkeypatch.setattr(config, "PROJECT", tmp_path / "other")
    config.export_env()                          # setdefault: the first value stays
    assert os.environ["METRIKON_PROJECT"] == str(tmp_path / "p")


def test_cfg_defaults_and_overrides(monkeypatch):
    monkeypatch.setattr(config, "settings", lambda: config._merge(
        config.DEFAULTS, {"archive": {"name": "Mine"}}))
    assert config.cfg("archive", "name") == "Mine"
    assert config.cfg("archive", "year_min") == 1700           # untouched default
    assert config.cfg("archive", "nope", 5) == 5
    with pytest.raises(KeyError):
        config.cfg("archive", "nope")
