"""`metrikon doctor`: statuses and the return code in a few scenarios.

Fast and hermetic: no Tesseract, docker, ollama, venvs or models are needed.
Every place the module looks at the machine is an `_accessor()` function in
metrikon/doctor.py, and the fixture below replaces them with a healthy
machine; each test then breaks one thing. Works under pytest and as a script.
"""
import atexit
import io
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-doctor-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from metrikon import db, doctor  # noqa: E402


@pytest.fixture()
def healthy(tmp_path, monkeypatch):
    """A machine on which every check passes or is skipped (nothing optional configured)."""
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(tmp_path / "archive.db")
    conn.executescript(db.SCHEMA.read_text(encoding="utf-8"))
    conn.close()
    venv_htr, venv_kraken = tmp_path / "venv-htr", tmp_path / "venv-kraken"
    for d in (venv_htr, venv_kraken):
        (d / "bin").mkdir(parents=True)
        (d / "bin" / "python").touch()
        (d / "bin" / "kraken").touch()

    m = monkeypatch.setattr
    m(doctor, "_python_version", lambda: (3, 11, 4))
    m(doctor, "_probe_module", lambda name, dists=(), import_it=True: (True, "1.0"))
    m(doctor, "_config_file", lambda: tmp_path / "metrikon.toml")     # absent -> defaults
    m(doctor, "_data_dir", lambda: data)
    m(doctor, "_free_bytes", lambda p: 100 * 10**9)
    m(doctor, "_db_path", lambda: tmp_path / "archive.db")
    m(doctor, "_schema_path", lambda: db.SCHEMA)
    m(doctor, "_archive_languages", lambda: ["pl", "de"])
    m(doctor, "_iso_to_tess", lambda: {"pl": "pol", "de": "deu", "la": "lat"})
    m(doctor, "_tess_binary", lambda: "/usr/bin/tesseract")
    m(doctor, "_tess_version", lambda: "5.3.0")
    m(doctor, "_tess_installed_langs", lambda: {"eng", "osd", "pol", "deu"})
    m(doctor, "_venv_dir", lambda key: venv_htr if key == "venv_htr" else venv_kraken)
    m(doctor, "_htr_python", lambda: venv_htr / "bin" / "python")
    m(doctor, "_kraken_bin", lambda: venv_kraken / "bin" / "kraken")
    m(doctor, "_router_path", lambda: tmp_path / "router.toml")
    m(doctor, "_load_router", lambda: {"by_kind": {"a": {"engine": "trocr-x"},
                                                   "b": {"engine": "tesseract", "lang": "pol"}},
                                       "fallback": {"engine": "tesseract"}})
    m(doctor, "_router_engines", lambda router, second=True: ["trocr-x", "tesseract"])
    m(doctor, "_non_weight_engines", lambda: {"tesseract", "ollama-vlm", "qwen3-vl", "cloud"})
    m(doctor, "_engine_available", lambda e: True)
    m(doctor, "_manual_model_files", dict)
    m(doctor, "_user_config", dict)
    m(doctor, "_cfg", lambda section, key, default=None: {
        ("cloud", "base_url"): "", ("gramps", "url"): "",
        ("vlm", "ollama_url"): "http://127.0.0.1:11434", ("vlm", "model"): "qwen3-vl:8b",
        ("cloud", "api_key_env"): "METRIKON_LLM_API_KEY",
    }.get((section, key), default))
    m(doctor, "_env", lambda name, default=None: default)
    m(doctor, "_docker_binary", lambda: "/usr/bin/docker")
    m(doctor, "_docker_version", lambda: "27.0.1")
    m(doctor, "_books_tools", lambda: (True, True))
    m(doctor, "_plugins", lambda: ([], False, 0))
    m(doctor, "_probe_ollama", lambda url, timeout=1.0: pytest.fail("ollama must not be probed"))
    return tmp_path


def rows(results=None):
    return {r.name: r for r in (results if results is not None else doctor.collect())}


def test_all_good(healthy):
    res = doctor.collect()
    by = rows(res)
    assert [r.status for r in res if r.status in ("warn", "fail")] == []
    assert by["python"].status == "ok"
    assert by["config"].status == "ok" and "defaults" in by["config"].detail
    assert by["ollama"].status == "skip" and by["remote llm"].status == "skip"
    out = io.StringIO()
    assert doctor.run(out=out) == 0
    text = out.getvalue()
    assert "0 warn, 0 fail" in text
    assert "fix:" not in text


def test_missing_core_import_fails(healthy, monkeypatch):
    def probe(name, dists=(), import_it=True):
        return (False, "not installed") if name == "cv2" else (True, "1.0")
    monkeypatch.setattr(doctor, "_probe_module", probe)
    by = rows()
    assert by["core deps"].status == "fail"
    assert "OpenCV" in by["core deps"].detail
    assert by["web extra"].status == "ok"
    out = io.StringIO()
    assert doctor.run(out=out) == 1
    assert "fail  core deps" in out.getvalue()


def test_missing_optional_extra_warns(healthy, monkeypatch):
    def probe(name, dists=(), import_it=True):
        return (False, "not installed") if name == "splink" else (True, "1.0")
    monkeypatch.setattr(doctor, "_probe_module", probe)
    by = rows()
    assert by["identity extra"].status == "warn"
    assert by["identity extra"].hint == "pip install 'metrikon[identity]'"
    assert by["web extra"].status == "ok"
    out = io.StringIO()
    assert doctor.run(out=out) == 0          # optional: never a failure
    assert "pip install 'metrikon[identity]'" in out.getvalue()


def test_low_disk_warns(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_free_bytes", lambda p: 3 * 10**9)
    by = rows()
    assert by["disk space"].status == "warn"
    assert "3.0 GB" in by["disk space"].detail
    assert doctor.run(out=io.StringIO()) == 0


def test_old_python_fails(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_python_version", lambda: (3, 10, 12))
    assert rows()["python"].status == "fail"
    assert doctor.run(out=io.StringIO()) == 1


def test_crashing_check_is_isolated(healthy, monkeypatch):
    def boom():
        raise RuntimeError("kaboom")
    monkeypatch.setattr(doctor, "_tess_binary", boom)
    by = rows()
    assert by["tesseract"].status == "warn" and "kaboom" in by["tesseract"].detail
    assert by["docker"].status == "ok"                  # later checks still ran
    assert doctor.run(out=io.StringIO()) == 0


def test_bad_config_fails_and_skips_dependents(healthy, monkeypatch):
    bad = healthy / "metrikon.toml"
    bad.write_text("[archive\nlanguages = ")
    monkeypatch.setattr(doctor, "_config_file", lambda: bad)
    by = rows()
    assert by["config"].status == "fail"
    assert by["data dir"].status == "skip"
    assert by["python"].status == "ok"
    assert doctor.run(out=io.StringIO()) == 1


def test_good_config_reports_file(healthy, monkeypatch):
    f = healthy / "metrikon.toml"
    f.write_text('[archive]\nlanguages = ["pl"]\n')
    monkeypatch.setattr(doctor, "_config_file", lambda: f)
    r = rows()["config"]
    assert r.status == "ok" and "metrikon.toml" in r.detail and "parsed" in r.detail


def test_data_dir_states(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_data_dir", lambda: healthy / "nope")
    assert rows()["data dir"].status == "warn"
    monkeypatch.setattr(doctor, "_data_dir", lambda: healthy / "data")
    monkeypatch.setattr(doctor, "_is_writable", lambda p: False)
    assert rows()["data dir"].status == "fail"
    assert doctor.run(out=io.StringIO()) == 1


def test_database_states(healthy, monkeypatch):
    assert rows()["database"].status == "ok"
    # missing file
    monkeypatch.setattr(doctor, "_db_path", lambda: healthy / "none.db")
    r = rows()["database"]
    assert r.status == "warn" and "metrikon init" in r.hint
    assert not (healthy / "none.db").exists()                 # doctor creates nothing
    # an old database without most tables
    old = healthy / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE document (id TEXT)")
    c.close()
    monkeypatch.setattr(doctor, "_db_path", lambda: old)
    r = rows()["database"]
    assert r.status == "warn" and "tables missing" in r.detail
    # a schema that does not load
    broken = healthy / "schema.sql"
    broken.write_text("CREATE TABLE x (")
    monkeypatch.setattr(doctor, "_schema_path", lambda: broken)
    assert rows()["database"].status == "fail"


def test_database_real_accessors(tmp_path, monkeypatch):
    """Without patched accessors the check follows db.DB_PATH."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "x" / "archive.db")
    r = doctor.check_database()
    assert r.status == "warn" and "init" in r.hint
    db.init(tmp_path / "x" / "archive.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "x" / "archive.db")
    assert doctor.check_database().status == "ok"


def test_tesseract_packs(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_archive_languages", lambda: ["pl", "de", "la"])
    r = rows()["tesseract"]
    assert r.status == "warn" and "lat" in r.detail and "pol" not in r.detail.split("packs:")[1]
    monkeypatch.setattr(doctor, "_tess_binary", lambda: None)
    r = rows()["tesseract"]
    assert r.status == "warn" and "binary not found" in r.detail
    assert doctor.run(out=io.StringIO()) == 0


def test_router_tesseract_langs_counted(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_load_router", lambda: {
        "by_kind": {"fraktur": {"engine": "tesseract", "lang": "deu+frk"},
                    "p": {"engine": "tesseract", "lang": "by-lang"}},
        "fallback": {"engine": "tesseract", "lang_map": {"pl": "pol"}}})
    r = rows()["tesseract"]
    assert r.status == "warn" and "frk" in r.detail


def test_venvs_missing(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_venv_dir", lambda key: healthy / "no" / key)
    by = rows()
    assert by["kraken venv"].status == "warn" and by["htr venv"].status == "warn"
    assert "TRAINING.md" in by["htr venv"].hint
    assert doctor.run(out=io.StringIO()) == 0


def test_router_models(healthy, monkeypatch):
    assert rows()["router models"].status == "ok"
    monkeypatch.setattr(doctor, "_engine_available", lambda e: False)
    r = rows()["router models"]
    assert r.status == "warn" and "trocr-x" in r.detail
    assert r.hint == "metrikon models --download --router"
    monkeypatch.setattr(doctor, "_load_router", lambda: None)
    assert rows()["router models"].status == "skip"


def test_ollama(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_user_config", lambda: {"vlm": {"model": "qwen3-vl:8b"}})
    calls = []

    def up(url, timeout=1.0):
        calls.append((url, timeout))
        return ["qwen3-vl:8b"]
    monkeypatch.setattr(doctor, "_probe_ollama", up)
    assert rows()["ollama"].status == "ok"
    assert calls == [("http://127.0.0.1:11434", 1.0)]
    monkeypatch.setattr(doctor, "_probe_ollama", lambda url, timeout=1.0: ["llama3:8b"])
    r = rows()["ollama"]
    assert r.status == "warn" and r.hint == "ollama pull qwen3-vl:8b"

    def down(url, timeout=1.0):
        raise ConnectionRefusedError()
    monkeypatch.setattr(doctor, "_probe_ollama", down)
    assert rows()["ollama"].status == "warn"
    assert doctor.run(out=io.StringIO()) == 0


def test_ollama_remote_url_not_probed(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_user_config", lambda: {"vlm": {}})
    monkeypatch.setattr(doctor, "_env", lambda name, default=None:
                        "http://gpu-box.lan:11434" if name == "OLLAMA_URL" else default)
    assert rows()["ollama"].status == "skip"           # _probe_ollama would fail the test


def test_remote_llm_key_never_printed(healthy, monkeypatch):
    values = {("cloud", "base_url"): "https://user:pw@llm.example.org/v1",
              ("cloud", "model"): "fast", ("cloud", "api_key_env"): "MY_KEY"}
    monkeypatch.setattr(doctor, "_cfg", lambda s, k, default=None: values.get((s, k), default))
    monkeypatch.setattr(doctor, "_cloud_key_file", lambda: healthy / "no.key")
    monkeypatch.setenv("MY_KEY", "sk-super-secret")
    r = rows()["remote llm"]
    assert r.status == "ok" and "llm.example.org" in r.detail
    out = io.StringIO()
    doctor.run(verbose=True, out=out)
    assert "sk-super-secret" not in out.getvalue() and "user:pw" not in out.getvalue()
    monkeypatch.delenv("MY_KEY")
    r = rows()["remote llm"]
    assert r.status == "warn" and "MY_KEY" in r.detail
    assert doctor.run(out=io.StringIO()) == 0


def test_docker(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_docker_binary", lambda: None)
    assert rows()["docker"].status == "skip"
    monkeypatch.setattr(doctor, "_cfg", lambda s, k, default=None:
                        "https://tree.example.org" if (s, k) == ("gramps", "url") else default)
    assert rows()["docker"].status == "warn"


def test_output_table(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_free_bytes", lambda p: 1 * 10**9)
    out = io.StringIO()
    doctor.run(out=out)
    lines = out.getvalue().splitlines()
    disk = next(i for i, ln in enumerate(lines) if "disk space" in ln)
    assert lines[disk].lstrip().startswith("warn")
    assert lines[disk + 1].lstrip().startswith("fix:")
    # columns are aligned: the check names start at the same offset on every row
    named = [ln for ln in lines if ln.split()[:1] in (["ok"], ["warn"], ["fail"], ["skip"])]
    assert len({len(ln) - len(ln.split(None, 1)[1]) for ln in named}) == 1
    quiet, loud = io.StringIO(), io.StringIO()
    doctor.run(verbose=False, out=quiet)
    doctor.run(verbose=True, out=loud)
    assert len(loud.getvalue()) > len(quiet.getvalue())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_books_tools_missing_is_only_a_skip(healthy, monkeypatch):
    monkeypatch.setattr(doctor, "_books_tools", lambda: (False, True))
    r = rows()["books"]
    assert r.status == "skip" and "typst" in r.detail and "typst" in r.hint
    assert doctor.run(out=io.StringIO()) == 0
