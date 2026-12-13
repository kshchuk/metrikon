"""``metrikon doctor``: is this machine ready to run the pipeline?

One row per check: ``ok`` / ``warn`` / ``fail`` / ``skip``, the check name, a
short detail and, for everything that is not ``ok``, a one-line fix hint.
Only missing core requirements (Python, the core libraries, an unparsable
configuration file, an unwritable data directory, a broken schema) are
``fail``; optional features are ``warn`` (wanted but absent) or ``skip`` (not
configured, nothing to check).

Rules the module follows:

* every check is isolated: an exception in one becomes a row of its own and
  never stops the others;
* nothing heavy is imported at module import time (the metrikon modules and
  the libraries are imported inside the checks);
* nothing is written or created, and the only network access is a 1-second
  probe of a LOOPBACK ollama URL;
* secrets are never printed, only whether they are present.

Where things live (models, venvs, data, database, config file) is NOT decided
here. Every such lookup is one of the small ``_xxx()`` accessors below, which
go through ``metrikon.config`` / ``metrikon.db`` / ``metrikon.htr`` -- so a
change of the path layout is a change of one accessor, and the tests swap the
accessors out instead of building a fake machine.

Usage::

    from metrikon import doctor
    raise SystemExit(doctor.run(verbose=False))
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import traceback
import urllib.request
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

MIN_PYTHON = (3, 11)
MIN_FREE_GB = 10.0

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"


@dataclass
class Result:
    status: str
    name: str
    detail: str = ""
    hint: str = ""
    extra: list[str] = field(default_factory=list)      # shown with --verbose only


# ── Accessors: the only places that know where things live ───────────────────
#
# Kept tiny and import-lazy on purpose. Tests monkeypatch these.


def _data_dir() -> Path:
    from . import config
    return Path(config.DATA)


def _db_path() -> Path:
    from . import db
    return Path(db.DB_PATH)


def _schema_path() -> Path:
    from . import db
    return Path(db.SCHEMA)


def _config_file() -> Path:
    from . import config
    return Path(config.CONFIG_PATH)


def _venv_dir(key: str) -> Path:
    """A ``[paths]`` virtualenv entry: ``venv_htr`` or ``venv_kraken``."""
    from . import config
    return Path(config.path(key))


def _htr_python() -> Path:
    """Interpreter of the HTR venv, as the engines use it."""
    try:
        from .htr import engines
        return Path(engines.HF_PY)
    except Exception:
        return _venv_dir("venv_htr") / "bin" / "python"


def _kraken_bin() -> Path:
    """The ``kraken`` executable, as the engines use it."""
    try:
        from .htr import engines
        return Path(engines.KRAKEN)
    except Exception:
        return _venv_dir("venv_kraken") / "bin" / "kraken"


def _router_path() -> Path:
    from . import config
    return Path(config.path("router"))


def _cfg(section: str, key: str, default=None):
    from . import config
    return config.cfg(section, key, default)


def _env(name: str, default: str | None = None) -> str | None:
    """``METRIKON_<NAME>`` environment override (config.env)."""
    from . import config
    return config.env(name, default)


def _user_config() -> dict:
    """The user's TOML as written (without defaults); {} if there is no file."""
    import tomllib
    f = _config_file()
    if not f.is_file():
        return {}
    with open(f, "rb") as fh:
        return tomllib.load(fh)


def _load_router() -> dict | None:
    """The routing table, or None when the file does not exist."""
    import tomllib
    p = _router_path()
    if not p.is_file():
        return None
    with open(p, "rb") as fh:
        return tomllib.load(fh)


def _router_engines(router: dict, second: bool = True) -> list[str]:
    from .htr import models
    return models.router_engines(router, second)


def _engine_available(engine: str) -> bool:
    from .htr import engines
    return engines.available(engine)


def _non_weight_engines() -> set[str]:
    """Engines without local weights (system program, ollama, remote)."""
    from .htr import engines
    return {"tesseract", *engines.OLLAMA_ENGINES, *engines.CLOUD_ENGINES}


def _manual_model_files() -> dict[str, Path]:
    """Engines whose weights cannot be downloaded: engine -> expected file."""
    from .htr import engines, models
    return {e: Path(p) for e, p in engines.KRAKEN_MODELS.items()
            if Path(p).name not in models.ZENODO}


def _archive_languages() -> list[str]:
    return [str(x) for x in (_cfg("archive", "languages", []) or [])]


def _iso_to_tess() -> dict[str, str]:
    from .htr import engines
    return dict(engines.ISO_TO_TESS)


def _tess_binary() -> str | None:
    return shutil.which("tesseract")


def _tess_version() -> str:
    try:
        r = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, timeout=5, check=False)
        first = (r.stdout or r.stderr).strip().splitlines()
        return first[0].replace("tesseract", "").strip() if first else ""
    except Exception:
        return ""


def _tess_installed_langs() -> set[str]:
    from .htr import engines
    return set(engines.tess_langs())


def _docker_binary() -> str | None:
    return shutil.which("docker")


def _docker_version() -> str:
    try:
        r = subprocess.run(["docker", "--version"], capture_output=True, text=True, timeout=5, check=False)
        m = re.search(r"version\s+([\w.\-+]+)", r.stdout)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _free_bytes(p: Path) -> int:
    """Free space on the volume that holds ``p`` (or its nearest existing parent)."""
    q = p
    while not q.exists() and q != q.parent:
        q = q.parent
    return shutil.disk_usage(q).free


def _is_writable(p: Path) -> bool:
    return os.access(p, os.W_OK | os.X_OK)


def _python_version() -> tuple[int, int, int]:
    v = sys.version_info
    return v.major, v.minor, v.micro


def _env_var_set(name: str) -> bool:
    """Is the variable set and non-empty? Never returns the value."""
    return bool((os.environ.get(name) or "").strip())


def _cloud_key_file() -> Path | None:
    try:
        from . import cloud
        return Path(cloud.KEY_FILE)
    except Exception:
        return Path.home() / ".config" / "metrikon" / "cloud.key"


def _probe_ollama(url: str, timeout: float = 1.0) -> list[str]:
    """Names of the models ollama has, from ``GET /api/tags``. Raises on failure."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never via a proxy
    with opener.open(url.rstrip("/") + "/api/tags", timeout=timeout) as r:
        data = json.loads(r.read())
    return [str(m.get("name", "")) for m in data.get("models", [])]


def _probe_module(name: str, dists: tuple[str, ...] = (), import_it: bool = True
                  ) -> tuple[bool, str]:
    """(importable, version or error). ``import_it=False`` only looks the module
    up (for heavy optional packages whose import takes seconds)."""
    try:
        if import_it:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")        # fitz: "use pymupdf instead"
                mod = importlib.import_module(name)
            ver = next((str(getattr(mod, a)) for a in ("__version__", "VersionBind")
                        if getattr(mod, a, None)), "")
            if ver:
                return True, ver
        elif importlib.util.find_spec(name) is None:
            return False, "not installed"
    except ImportError as exc:
        text = str(exc)
        return False, "not installed" if getattr(exc, "name", None) == name else text[:80]
    except Exception as exc:                            # a broken binary wheel, etc.
        return False, f"{type(exc).__name__}: {str(exc)[:80]}"
    from importlib import metadata
    for d in dists:
        try:
            return True, metadata.version(d)
        except metadata.PackageNotFoundError:
            continue
    return True, ""


# ── Small helpers ────────────────────────────────────────────────────────────


def _short(p: Path | str) -> str:
    s = str(p)
    home = str(Path.home())
    return "~" + s[len(home):] if s == home or s.startswith(home + os.sep) else s


def _names(items: list[str], limit: int = 5) -> str:
    items = list(items)
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f" +{len(items) - limit} more"


def _loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.") or host.endswith(".localhost")


# ── The checks ───────────────────────────────────────────────────────────────


def check_python() -> Result:
    v = _python_version()
    text = ".".join(map(str, v))
    if v[:2] < MIN_PYTHON:
        return Result(FAIL, "python", f"{text} (need >= {MIN_PYTHON[0]}.{MIN_PYTHON[1]})",
                      f"install Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+, e.g. "
                      f"uv venv --python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")
    return Result(OK, "python", text, extra=[f"executable: {_short(sys.executable)}"])


# (import name, distribution names for the version, label)
CORE_MODULES = [
    ("fitz", ("pymupdf", "PyMuPDF"), "PyMuPDF"),
    ("PIL", ("pillow", "Pillow"), "Pillow"),
    ("numpy", ("numpy",), "numpy"),
    ("cv2", ("opencv-python-headless", "opencv-python"), "OpenCV"),
    ("tqdm", ("tqdm",), "tqdm"),
]


def check_core_imports() -> Result:
    bad, extra = [], []
    for mod, dists, label in CORE_MODULES:
        ok, info = _probe_module(mod, dists)
        extra.append(f"{label}: {info or 'ok'}" if ok else f"{label} ({mod}): {info}")
        if not ok:
            bad.append(label)
    if bad:
        return Result(FAIL, "core deps", "missing or broken: " + ", ".join(bad),
                      "pip install -e .   (or: uv pip install -e .)", extra)
    return Result(OK, "core deps", ", ".join(m[2] for m in CORE_MODULES), extra=extra)


def _check_extra(name: str, extra: str, mods: list[tuple[str, str]]) -> Result:
    missing, info = [], []
    for mod, dist in mods:
        ok, ver = _probe_module(mod, (dist,), import_it=False)
        info.append(f"{mod}: {ver or 'ok'}" if ok else f"{mod}: {ver}")
        if not ok:
            missing.append(mod)
    if missing:
        return Result(WARN, name, "not installed: " + ", ".join(missing),
                      f"pip install 'metrikon[{extra}]'", info)
    return Result(OK, name, " + ".join(m for m, _ in mods), extra=info)


def check_web_extra() -> Result:
    return _check_extra("web extra", "web", [("fastapi", "fastapi"), ("uvicorn", "uvicorn")])


def check_identity_extra() -> Result:
    return _check_extra("identity extra", "identity", [("splink", "splink"),
                                                       ("duckdb", "duckdb")])


def check_config() -> Result:
    import tomllib
    f = _config_file()
    if not f.is_file():
        return Result(OK, "config", f"defaults (no {_short(f)})",
                      extra=["copy metrikon.example.toml there to customise"])
    try:
        with open(f, "rb") as fh:
            tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        return Result(FAIL, "config", f"{_short(f)}: {exc}",
                      "fix the TOML syntax (compare with metrikon.example.toml)")
    except OSError as exc:
        return Result(FAIL, "config", f"{_short(f)}: {exc.strerror or exc}",
                      "make the file readable, or point METRIKON_CONFIG elsewhere")
    return Result(OK, "config", f"{_short(f)} (parsed)")


def check_data_dir() -> Result:
    d = _data_dir()
    if not d.exists():
        return Result(WARN, "data dir", f"{_short(d)} does not exist yet",
                      "run metrikon init (or mkdir -p it; location: METRIKON_DATA)")
    if not d.is_dir():
        return Result(FAIL, "data dir", f"{_short(d)} is not a directory",
                      "remove the file or point METRIKON_DATA at a directory")
    if not _is_writable(d):
        return Result(FAIL, "data dir", f"{_short(d)} is not writable",
                      f"chmod u+w {_short(d)}, or point METRIKON_DATA at a writable directory")
    return Result(OK, "data dir", f"{_short(d)} (writable)")


def check_disk() -> Result:
    d = _data_dir()
    free = _free_bytes(d) / 1e9
    text = f"{free:.1f} GB free"
    if free < MIN_FREE_GB:
        return Result(WARN, "disk space", f"{text} (< {MIN_FREE_GB:g} GB)",
                      "free up space or move the data (METRIKON_DATA) to a larger disk")
    return Result(OK, "disk space", text)


def _schema_tables(sql: str) -> list[str]:
    return re.findall(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`]?(\w+)", sql, re.IGNORECASE)


def check_database() -> Result:
    schema = _schema_path()
    try:
        sql = schema.read_text(encoding="utf-8")
        mem = sqlite3.connect(":memory:")
        try:
            mem.executescript(sql)
        finally:
            mem.close()
    except Exception as exc:
        return Result(FAIL, "database", f"schema {schema.name} does not load: {exc}",
                      "reinstall metrikon (the package's schema.sql is damaged)")
    expected = _schema_tables(sql)
    db = _db_path()
    if not db.exists():
        return Result(WARN, "database", f"{_short(db)} does not exist (schema loads, "
                      f"{len(expected)} tables)", "run metrikon init")
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return Result(WARN, "database", f"{_short(db)} cannot be read: {exc}",
                      "check the file (METRIKON_DB) or run metrikon init on a fresh path")
    missing = [t for t in expected if t not in have]
    size = db.stat().st_size / 1e6
    if missing:
        return Result(WARN, "database", f"{_short(db)}: {len(missing)} of {len(expected)} "
                      f"tables missing ({_names(missing, 3)})", "run metrikon init (idempotent)",
                      [f"missing: {', '.join(missing)}"])
    return Result(OK, "database", f"{_short(db)} ({len(expected)} tables, {size:.1f} MB)")


def _router_tess_langs(router: dict | None) -> set[str]:
    """Tesseract languages the routing table asks for ('deu+frk', lang_map, …)."""
    out: set[str] = set()
    if not router:
        return out
    entries = [v for v in (router.get("by_kind") or {}).values() if isinstance(v, dict)]
    fb = router.get("fallback") or {}
    entries.append(fb)
    for e in entries:
        if e.get("engine") != "tesseract":
            continue
        vals = [e.get("lang"), e.get("lang_default"), *(e.get("lang_map") or {}).values()]
        for v in vals:
            if isinstance(v, str) and v != "by-lang":
                out.update(x for x in v.split("+") if x)
    return out


def check_tesseract() -> Result:
    if not _tess_binary():
        return Result(WARN, "tesseract", "binary not found (print recognition needs it)",
                      "brew install tesseract tesseract-lang   # or: apt install tesseract-ocr")
    ver = _tess_version()
    have = _tess_installed_langs()
    iso = _iso_to_tess()
    want: dict[str, str] = {}                      # tesseract pack -> why
    unmapped = []
    for code in _archive_languages():
        if code in iso:
            want.setdefault(iso[code], f"archive language {code}")
        else:
            unmapped.append(code)
    try:
        router = _load_router()
    except Exception:
        router = None                              # reported by the router check
    for pack in sorted(_router_tess_langs(router)):
        want.setdefault(pack, "router.toml")
    missing = sorted(p for p in want if p not in have)
    extra = [f"installed packs: {', '.join(sorted(have)) or '-'}"]
    if unmapped:
        extra.append(f"no tesseract pack known for archive language(s): {', '.join(unmapped)}")
    label = f"{ver} " if ver else ""
    if not have:
        return Result(WARN, "tesseract", f"{label}found, but lists no languages",
                      "check the installation: tesseract --list-langs", extra)
    if missing:
        apt = " ".join(f"tesseract-ocr-{p}" for p in missing)
        return Result(WARN, "tesseract", f"{label}missing packs: {', '.join(missing)}",
                      f"brew install tesseract-lang   # or: apt install {apt}", extra)
    return Result(OK, "tesseract", f"{label}packs: {', '.join(sorted(want)) or 'none needed'}",
                  extra=extra)


def _check_venv(name: str, key: str, exe: Callable[[], Path], what: str) -> Result:
    d = _venv_dir(key)
    e = exe()
    if not d.is_dir():
        return Result(WARN, name, f"{_short(d)} not found ({what})",
                      f"create it as described in docs/TRAINING.md (location: [paths] {key})")
    if not e.exists():
        return Result(WARN, name, f"{_short(d)} exists, but {e.name} is missing",
                      f"recreate it as described in docs/TRAINING.md (location: [paths] {key})")
    return Result(OK, name, _short(d))


def check_kraken_venv() -> Result:
    return _check_venv("kraken venv", "venv_kraken", _kraken_bin, "segmentation, Kraken engines")


def check_htr_venv() -> Result:
    return _check_venv("htr venv", "venv_htr", _htr_python, "TrOCR engines, fine-tuning")


def check_router_models() -> Result:
    p = _router_path()
    try:
        router = _load_router()
    except Exception as exc:
        return Result(WARN, "router models", f"{_short(p)} does not parse: {exc}",
                      "fix the TOML syntax (compare with config/router.example.toml)")
    if router is None:
        return Result(SKIP, "router models", f"no routing table ({_short(p)})",
                      f"cp config/router.example.toml {_short(p)}")
    primary = set(_router_engines(router, second=False))
    every = _router_engines(router, second=True)
    local = [e for e in every if e not in _non_weight_engines()]
    if not local:
        return Result(OK, "router models", "no engine with local weights is routed")
    present, missing = [], []
    extra = []
    for e in local:
        try:
            ok = _engine_available(e)
        except Exception as exc:                   # registry bug: report, keep going
            ok = False
            extra.append(f"{e}: cannot tell ({type(exc).__name__}: {exc})")
        (present if ok else missing).append(e)
        extra.append(f"{e}: {'present' if ok else 'missing'}"
                     + ("" if e in primary else " (second pass)"))
    if missing:
        main = [e for e in missing if e in primary]
        second = [e for e in missing if e not in primary]
        parts = []
        if main:
            parts.append("missing: " + _names(main))
        if second:
            parts.append("missing for second pass: " + _names(second))
        manual = _manual_model_files()
        for e in missing:
            if e in manual:
                extra.append(f"{e} has no automatic download: put the file at {manual[e]}")
        return Result(WARN, "router models", f"{len(present)}/{len(local)} present; "
                      + "; ".join(parts), "metrikon models --download --router", extra)
    return Result(OK, "router models", f"{len(local)}/{len(local)} present", extra=extra)


def _vlm_reason() -> str:
    """Why a local VLM counts as configured; '' when nothing says so."""
    if "vlm" in _user_config():
        return "[vlm] in the config file"
    if _env("OLLAMA_URL") or _env("VLM_MODEL"):
        return "METRIKON_OLLAMA_URL / METRIKON_VLM_MODEL set"
    try:
        router = _load_router()
        if router:
            names = _router_engines(router, second=True)
            ollama = [e for e in names if e in ("ollama-vlm", "qwen3-vl")]
            if ollama:
                return f"router uses {ollama[0]}"
    except Exception:
        pass
    return ""


def check_ollama() -> Result:
    why = _vlm_reason()
    if not why:
        return Result(SKIP, "ollama", "no VLM configured ([vlm] / router)")
    url = str(_env("OLLAMA_URL") or _cfg("vlm", "ollama_url", "http://127.0.0.1:11434")).rstrip("/")
    model = str(_env("VLM_MODEL") or _cfg("vlm", "model", "") or "")
    if model.startswith("cloud:"):
        return Result(SKIP, "ollama", f"VLM model {model} runs on the remote endpoint")
    if not _loopback(url):
        return Result(SKIP, "ollama", f"{url} is not a local address, not probed",
                      "check it from that machine: ollama list")
    try:
        have = _probe_ollama(url, timeout=1.0)
    except Exception as exc:
        return Result(WARN, "ollama", f"{url} not reachable ({type(exc).__name__})",
                      "start it with: ollama serve   (or fix [vlm] ollama_url)",
                      [f"configured because: {why}"])
    wanted = model if ":" in model else f"{model}:latest"
    if model and wanted not in have and model not in have:
        return Result(WARN, "ollama", f"up at {url}, model {model} not pulled",
                      f"ollama pull {model}", [f"models here: {', '.join(have) or '-'}"])
    return Result(OK, "ollama", f"{url}, model {model or '-'}",
                  extra=[f"configured because: {why}", f"models here: {', '.join(have) or '-'}"])


def check_remote_llm() -> Result:
    url = str(_env("CLOUD_BASE_URL") or _cfg("cloud", "base_url", "") or "").strip()
    if not url:
        return Result(SKIP, "remote llm", "no [cloud] base_url set")
    parsed = urlparse(url)
    shown = f"{parsed.scheme}://{parsed.hostname or '?'}"      # no credentials, no path
    var = str(_cfg("cloud", "api_key_env", "METRIKON_LLM_API_KEY") or "METRIKON_LLM_API_KEY")
    key_file = _cloud_key_file()
    has_env = _env_var_set(var)
    has_file = bool(key_file and key_file.is_file())
    models = [str(_cfg("cloud", k, "") or "") for k in ("model", "model_pro", "text_model")]
    extra = [f"key: {'$' + var if has_env else (_short(key_file) if has_file else 'none')}"]
    if not any(models):
        return Result(WARN, "remote llm", f"{shown}, but no [cloud] model is set",
                      "set [cloud] model (and text_model) in the config file", extra)
    if not (has_env or has_file):
        return Result(WARN, "remote llm", f"{shown}, but ${var} is not set",
                      f"export {var}=...   (or put the key into {_short(key_file)}; "
                      "keyless endpoints need nothing)", extra)
    return Result(OK, "remote llm", f"{shown}, key from "
                  + (f"${var}" if has_env else "key file"), extra=extra)


def check_docker() -> Result:
    exe = _docker_binary()
    if exe:
        ver = _docker_version()
        return Result(OK, "docker", ver or "found", extra=[f"binary: {exe}"])
    if str(_cfg("gramps", "url", "") or "").strip():
        return Result(WARN, "docker", "not found, but [gramps] url is set",
                      "install Docker (Gramps Web media push uses it)")
    return Result(SKIP, "docker", "not found (only needed for Gramps Web)",
                  "install Docker if you want a local Gramps Web")


def _books_tools() -> tuple[bool, bool]:
    """(typst found, Graphviz found): binaries, the typst Python package, or a
    Graphviz container."""
    import importlib.util
    import shutil as _sh
    typst = str(_cfg("books", "typst", "typst") or "typst")
    dot = str(_cfg("books", "dot", "dot") or "dot")
    has_typst = bool(_sh.which(typst)) or importlib.util.find_spec("typst") is not None
    has_dot = bool(_sh.which(dot)) or bool(str(_cfg("books", "dot_container", "") or ""))
    return has_typst, has_dot


def check_books() -> Result:
    """typst renders the documentary books, Graphviz draws their family charts."""
    has_typst, has_dot = _books_tools()
    extra = [f"typst: {'found' if has_typst else 'missing'}",
             f"graphviz: {'found' if has_dot else 'missing'}"]
    if has_typst and has_dot:
        return Result(OK, "books", "typst + graphviz", extra=extra)
    missing = [n for n, ok in (("typst", has_typst), ("graphviz", has_dot)) if not ok]
    return Result(SKIP, "books", f"{' and '.join(missing)} not found (only for documentary books)",
                  "install typst (https://typst.app, or pip install typst) and graphviz",
                  extra)


def _plugins() -> tuple[list, bool, int]:
    """(loaded plugins, disabled by the environment, entry points installed)."""
    from . import plugins
    return plugins.load(), plugins.disabled(), len(plugins.installed())


def check_plugins() -> list[Result]:
    """One row per plugin (entry points ``metrikon.plugins``): loaded or why not."""
    loaded, off, n = _plugins()
    if off:
        return [Result(SKIP, "plugins", f"disabled by METRIKON_NO_PLUGINS ({n} installed)",
                       "unset METRIKON_NO_PLUGINS to load them")]
    if not loaded:
        return [Result(SKIP, "plugins", "none installed")]
    from .plugins import describe
    out = []
    for pl in loaded:
        if pl.ok:
            out.append(Result(OK, f"plugin {pl.name}", describe(pl)))
        else:
            fix = (f"fix or uninstall {pl.dist.split()[0]}" if pl.dist
                   else "fix or uninstall the package that provides it")
            out.append(Result(WARN, f"plugin {pl.name}", describe(pl),
                              f"{fix}; run with -v for the traceback", pl.trace))
    return out


# (label, function, is_core, needs_config)
CHECKS: list[tuple[str, Callable[[], Result | list[Result]], bool, bool]] = [
    ("python", check_python, True, False),
    ("core deps", check_core_imports, True, False),
    ("web extra", check_web_extra, False, False),
    ("identity extra", check_identity_extra, False, False),
    ("config", check_config, True, False),
    ("data dir", check_data_dir, True, True),
    ("disk space", check_disk, False, True),
    ("database", check_database, False, True),
    ("tesseract", check_tesseract, False, True),
    ("kraken venv", check_kraken_venv, False, True),
    ("htr venv", check_htr_venv, False, True),
    ("router models", check_router_models, False, True),
    ("ollama", check_ollama, False, True),
    ("remote llm", check_remote_llm, False, True),
    ("docker", check_docker, False, True),
    ("books", check_books, False, True),
    ("plugins", check_plugins, False, False),
]


def collect() -> list[Result]:
    """Run every check; a crashing check becomes a row, never an exception."""
    results: list[Result] = []
    config_ok = True
    for label, fn, core, needs_config in CHECKS:
        if needs_config and not config_ok:
            results.append(Result(SKIP, label, "skipped: the config file does not parse"))
            continue
        try:
            got = fn()
        except Exception as exc:
            got = Result(FAIL if core else WARN, label,
                         f"check crashed: {type(exc).__name__}: {str(exc)[:100]}",
                         "run with -v for the traceback and report it",
                         traceback.format_exc().rstrip().splitlines())
        for r in got if isinstance(got, list) else [got]:
            results.append(r)
            if label == "config" and r.status == FAIL:
                config_ok = False
    return results


_COLORS = {OK: "32", WARN: "33", FAIL: "31", SKIP: "90"}


def render(results: list[Result], verbose: bool = False, color: bool = False) -> str:
    wname = max((len(r.name) for r in results), default=0)
    lines = []
    for r in results:
        st = f"\033[{_COLORS[r.status]}m{r.status:<4}\033[0m" if color else f"{r.status:<4}"
        lines.append(f"  {st}  {r.name:<{wname}}  {r.detail}".rstrip())
        pad = " " * (2 + 4 + 2 + wname + 2)
        if r.status != OK and r.hint:
            lines.append(f"{pad}fix: {r.hint}")
        if verbose:
            lines.extend(f"{pad}. {x}" for x in r.extra)
    n = {s: sum(r.status == s for r in results) for s in (OK, WARN, FAIL, SKIP)}
    lines.append("")
    lines.append(f"  {n[OK]} ok, {n[WARN]} warn, {n[FAIL]} fail, {n[SKIP]} skip"
                 + ("  -- core requirements missing" if n[FAIL] else ""))
    return "\n".join(lines)


def run(verbose: bool = False, out=None) -> int:
    """Print the diagnostics table; 1 if any check failed, else 0.

    ``out`` defaults to the current ``sys.stdout`` (looked up at call time, so
    redirection and pytest's capture work).
    """
    out = out if out is not None else sys.stdout
    results = collect()
    color = bool(getattr(out, "isatty", lambda: False)()) and "NO_COLOR" not in os.environ
    print(render(results, verbose=verbose, color=color), file=out)
    return 1 if any(r.status == FAIL for r in results) else 0
