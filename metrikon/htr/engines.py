"""One call for every engine: {path to a line image: text}.

Each engine lives where it is most convenient: Tesseract is a system program,
Kraken lives in .venv-kraken, Hugging Face models in .venv-htr. The main
environment only invokes them, so torch version conflicts cannot happen.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from ..config import DATA, ROOT, cfg, path

HF_PY = path("venv_htr") / "bin" / "python"
KRAKEN = path("venv_kraken") / "bin" / "kraken"
WORKER = Path(__file__).with_name("hf_worker.py")
KRAKEN_DIR = path("models") / "kraken"

KRAKEN_MODELS = {
    # Kraken Kurrent model; not downloadable automatically — put the file here.
    "kraken-kurrent": KRAKEN_DIR / "kraken_german_finetuned.mlmodel",
    # McCATMuS: Latin-script handwriting of the 16th–21st centuries, 7 languages,
    # ~118k lines (Zenodo 13788177); downloaded by `metrikon models --download`.
    "kraken-mccatmus": KRAKEN_DIR / "McCATMuS_nfd_nofix_V1.mlmodel",
}


_WORKER_CACHE: dict = {}


def _worker():
    """hf_worker.py loaded by path: it is a script for .venv-htr, not a module
    of the package, but its tables (TROCR, FINETUNED, …) are the single source
    of truth about Hugging Face engines and where their weights live.

    Reloaded whenever <models>/ft/, an adapter directory in it, the config
    file or hf_worker.py itself changes, so an adapter trained a minute ago
    is visible without restarting the process.
    """
    from ..config import CONFIG_PATH
    ft = path("models") / "ft"
    watch = [ft, CONFIG_PATH, WORKER]
    if ft.is_dir():
        watch += sorted(d for d in ft.iterdir() if d.is_dir())
    sig = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in watch)
    if _WORKER_CACHE.get("sig") != sig:
        spec = importlib.util.spec_from_file_location("hf_worker", WORKER)
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
        _WORKER_CACHE.update(sig=sig, w=w)
    return _WORKER_CACHE["w"]


def hf_engines() -> set[str]:
    """Hugging Face engines as of now, including adapters discovered on disk."""
    return set(_worker().ENGINES)


# Base engines plus adapters found when this module was imported. Use
# hf_engines() where an adapter trained during the process must count too.
HF_ENGINES = hf_engines()
# Local VLM in ollama — the same one that classifies sheets and lines. It does
# not live in .venv-htr but behind HTTP, so it need not be unloaded before
# itself. "qwen3-vl" is kept as an alias; the model is [vlm] model.
OLLAMA_ENGINES = {"ollama-vlm", "qwen3-vl"}
# Remote model behind the provider-neutral API in metrikon/cloud.py; no local weights.
CLOUD_ENGINES = {"cloud"}
ENGINES = {"tesseract", *KRAKEN_MODELS, *HF_ENGINES, *OLLAMA_ENGINES, *CLOUD_ENGINES}

_TESS_LANGS: set[str] | None = None

# ISO 639-1 -> Tesseract traineddata.
ISO_TO_TESS = {
    "pl": "pol", "de": "deu", "uk": "ukr", "ru": "rus", "la": "lat", "be": "bel",
    "cs": "ces", "sk": "slk", "hu": "hun", "ro": "ron", "lt": "lit", "lv": "lav",
    "sl": "slv", "hr": "hrv", "sr": "srp", "bg": "bul", "yi": "yid", "he": "heb",
    "fr": "fra", "it": "ita", "es": "spa", "pt": "por", "nl": "nld", "da": "dan",
    "sv": "swe", "no": "nor", "fi": "fin", "et": "est", "en": "eng",
}
_CYRILLIC_LANGS = {"uk", "ru", "be", "bg", "sr"}


def _tess_lang_table() -> dict[str, str]:
    """Sheet language -> Tesseract language, with 'mixed' and 'unknown'
    derived from the archive's languages ([archive] languages).

    Latin is left out of the combined entries: Latin text is read well by the
    Polish/German models, and every extra language slows Tesseract down.
    """
    table = dict(ISO_TO_TESS)
    # Ukrainian written in Polish-style Latin letters.
    table["uk-latin"] = "pol"
    langs = [str(x) for x in (cfg("archive", "languages", []) or [])]
    tess = [ISO_TO_TESS[x] for x in langs if x in ISO_TO_TESS and x != "la"]
    latin = [ISO_TO_TESS[x] for x in langs
             if x in ISO_TO_TESS and x != "la" and x not in _CYRILLIC_LANGS]
    table["mixed"] = "+".join(dict.fromkeys(tess[:3])) or "eng"
    table["unknown"] = "+".join(dict.fromkeys(latin[:2])) or table["mixed"]
    return table


TESS_LANG = _tess_lang_table()


def unload_ollama(model: str | None = None) -> None:
    """A loaded ollama VLM and a TrOCR model on the same unified memory (MPS)
    together run out of memory and produce SILENTLY corrupted output rather
    than an error. Unload the VLM beforehand."""
    from .. import vlm
    model = model or vlm.MODEL
    try:
        req = urllib.request.Request(
            f"{vlm.OLLAMA_URL}/api/generate",
            data=json.dumps({"model": model, "keep_alive": 0}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=60).read()
    except Exception:
        pass


def tesseract(paths: list[Path], lang: str) -> dict[str, str]:
    out = {}
    for p in paths:
        r = subprocess.run(["tesseract", str(p), "-", "-l", lang, "--psm", "7"],
                           capture_output=True, text=True)
        out[str(p)] = " ".join(r.stdout.split())
    return out


def kraken(paths: list[Path], engine: str) -> dict[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        args, outs = [str(KRAKEN)], {}
        for k, p in enumerate(paths):
            o = Path(tmp) / f"{k}.txt"
            args += ["-i", str(p), str(o)]
            outs[str(p)] = o
        subprocess.run(args + ["ocr", "-s", "-m", str(KRAKEN_MODELS[engine])],
                       capture_output=True, text=True)
        return {p: " ".join(o.read_text().split()) if o.exists() else ""
                for p, o in outs.items()}


def adapter_dir_for(engine: str, w=None) -> Path | None:
    """Adapter directory of a fine-tuned engine; None for anything else."""
    w = w or _worker()
    return w.adapter_dir(engine)


def model_fingerprint(engine: str) -> str:
    """Fingerprint of the weights, so the cache never returns text of ANOTHER
    version under the same name.

    Fine-tuned engines change: the adapter is retrained and, under the same
    name, reads differently. When the cache was keyed by name alone, a rerun
    after retraining "read" hundreds of lines per second — it did not read at
    all, it returned the old adapter's text. The failure is silent: numbers in
    the database update and everything looks like a successful run.

    The fingerprint comes from the adapter file (size + mtime). Base models do
    not change, so for them it is empty and the cache stays shared.
    """
    import hashlib
    d = adapter_dir_for(engine)
    if d is None:
        return ""
    f = d / "adapter_model.safetensors"
    if not f.exists():
        return ""
    st = f.stat()
    return "-" + hashlib.sha256(f"{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:8]


def _safe(name: str) -> str:
    """A model name usable in a file name ('org/model:tag' -> 'org_model_tag')."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "default"


def hf(paths: list[Path], engine: str, cache: Path) -> dict[str, str]:
    """Results are cached in a file: a repeated call only catches up on new lines."""
    unload_ollama()
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump([str(p) for p in paths], f)
        inp = f.name
    # Streamed, not capture_output: otherwise a whole engine run (an hour on
    # a large class) stays silent until the end, and the queued job looks
    # stuck. "@@done N" markers from hf_worker become progress lines; the rest
    # of stderr is kept for the error report.
    proc = subprocess.Popen([str(HF_PY), str(WORKER), "--engine", engine,
                             "--input", inp, "--output", str(cache)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, cwd=ROOT)
    tail: list[str] = []
    # The marker carries the size of the WHOLE cache, and the cache accumulates
    # between runs — which once showed "1502/416". Count relative to what was
    # already cached before the start.
    try:
        before = json.loads(cache.read_text()) if cache.exists() else {}
    except json.JSONDecodeError:
        before = {}
    have = sum(1 for p in paths if str(p) in before)
    for line in proc.stderr:
        if line.startswith("@@done "):
            # A batch is 8 lines; the queue receives progress at most every
            # 20 s anyway (remote progress reporting), so the log does not bloat.
            done = min(len(paths), have + int(line.split()[1]) - len(before))
            print(f"  {engine}: {done}/{len(paths)} lines", flush=True)
            continue
        tail.append(line)
        if len(tail) > 400:
            del tail[:200]
    proc.wait()
    Path(inp).unlink(missing_ok=True)
    stderr = "".join(tail)
    if proc.returncode != 0 and not cache.exists():
        # 800 characters swallowed exactly what the log is kept for: the
        # transformers report about mismatched weight shapes is longer, and
        # only its last line "see the report above" survived, without the
        # report. The job log field holds tens of thousands of characters.
        raise RuntimeError(f"{engine}: {stderr[-6000:]}")
    res = json.loads(cache.read_text())
    return {str(p): res.get(str(p), "") for p in paths}


def tess_langs() -> set[str]:
    """Languages installed in tessdata. Empty if Tesseract itself is missing."""
    global _TESS_LANGS
    if _TESS_LANGS is None:
        try:
            r = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True)
        except FileNotFoundError:      # the hub may well have no Tesseract at all
            _TESS_LANGS = set()
        else:
            _TESS_LANGS = {x.strip() for x in r.stdout.splitlines()[1:] if x.strip()} \
                if r.returncode == 0 else set()
    return _TESS_LANGS


def model_dir_for(engine: str) -> Path | None:
    """Where this engine's weights live (the BASE for an adapter). None if it
    has no weights at all (tesseract, ollama, cloud)."""
    if engine in KRAKEN_MODELS:
        return KRAKEN_MODELS[engine]
    w = _worker()
    if engine not in w.ENGINES:
        return None
    if engine == "churro" or engine in w.CHURRO_ADAPTERS:
        return w.CHURRO_BASE                              # base under the adapter
    if engine == "lighton-pl":
        return w.LIGHTON_BASE
    if engine == "got-ocr2":
        return w.GOT_DIR
    if engine == "florence2":
        return w.FLORENCE_DIR
    if engine in w.FINETUNED:
        return w.TROCR[w.FINETUNED[engine][1]][0]         # base under the adapter
    if engine in w.TROCR:
        return w.TROCR[engine][0]
    return None


def ensure_model(engine: str, progress=print) -> bool:
    """Fetch the weights before a run if they are not here.

    The hub may keep a mirror of the weights so that the worker does not hold
    them permanently. They are fetched here, at the moment of need, and not in
    advance: otherwise a job that needs one engine would wait for all of them.
    For an adapter both the base and the adapter itself are fetched.
    """
    d = model_dir_for(engine)
    if d is None:
        return True
    from .models import ensure
    ok = ensure(d if d.is_dir() or not d.suffix else d.parent, progress)
    a = adapter_dir_for(engine)
    if a is not None and not (a / "adapter_config.json").exists():
        ok = ensure(a, progress) and ok
    return ok


def _has_weights(d: Path) -> bool:
    return any(d.glob("*.safetensors")) or any(d.glob("pytorch_model*.bin"))


def available(engine: str, lang: str | None = None) -> bool:
    """Is the engine present locally: a model may not have been downloaded yet."""
    if engine == "tesseract":
        # Without this check a missing language model goes unnoticed: tesseract
        # prints an error to stderr, stdout stays empty, and the engine gets
        # CER 1.0 — it looks like the worst engine instead of "not installed".
        if not lang or lang == "by-lang":
            return bool(tess_langs())
        return all(x in tess_langs() for x in lang.split("+"))
    if engine in KRAKEN_MODELS:
        return KRAKEN.exists() and KRAKEN_MODELS[engine].exists()
    if engine in CLOUD_ENGINES:
        from .. import cloud
        # Keyless endpoints are valid, so the endpoint and a model are what count.
        if not cloud.enabled():
            return False
        try:
            cloud.model()
        except Exception:                     # no [cloud] model configured
            return False
        return True
    if engine in OLLAMA_ENGINES:
        from .. import vlm
        return vlm.available()
    w = _worker()
    if engine not in w.ENGINES:
        return False
    if engine == "churro":
        d = w.CHURRO_BASE
    elif engine == "lighton-pl":
        return all((p / "config.json").exists() or (p / "adapter_config.json").exists()
                   for p in (w.LIGHTON_BASE, w.LIGHTON_PL)) and \
            any(w.LIGHTON_BASE.glob("*.safetensors"))
    elif engine in w.CHURRO_ADAPTERS:
        return (HF_PY.exists() and (w.CHURRO_ADAPTERS[engine] / "adapter_config.json").exists()
                and available("churro"))
    elif engine == "got-ocr2":
        d = w.GOT_DIR
    elif engine == "florence2":
        d = w.FLORENCE_DIR
    elif engine in w.FINETUNED:
        # A fine-tuned engine exists when both the adapter and its base do.
        adapter, base_key = w.FINETUNED[engine]
        return (HF_PY.exists() and (adapter / "adapter_config.json").exists()
                and available(base_key))
    elif engine in w.TROCR:
        d = w.TROCR[engine][0]
    else:
        # The engine is declared in hf_worker.ENGINES but has no path here. A
        # silent False would hide a registry bug, and a KeyError would break
        # SOMEONE ELSE's run: available() is called for every candidate in a
        # row, so the engine that really is ready would fail too.
        raise KeyError(f"{engine}: no model path in hf_worker")
    return HF_PY.exists() and _has_weights(d)


# A VLM under pressure sometimes answers like a chat assistant instead of
# transcribing. Such a line is the engine's refusal, not read text: counting
# it as a failed transcription is doubly unfair, because the chatter is also
# longer than the line and inflates CER above one. Treat it as empty: the
# engine gave nothing.
CHATTER = re.compile(
    r"^\W*(I['’]m ready|I will follow|I would be happy|I'?ll help|I am unable"
    r"|I cannot|As an AI|Please provide|Sure[,!]|Certainly[,!])", re.I)


def looks_like_chatter(text: str) -> bool:
    return bool(CHATTER.match(text or ""))


def ollama_vlm(paths: list[Path], cache: Path) -> dict[str, str]:
    """Local VLM via ollama. Cached like hf(): at tens of seconds per line,
    interrupting a run and starting over is an unaffordable luxury."""
    from .. import vlm
    cache.parent.mkdir(parents=True, exist_ok=True)
    res = json.loads(cache.read_text()) if cache.exists() else {}
    for i, p in enumerate(paths, 1):
        if str(p) in res:
            continue
        text = vlm.transcribe_line(p)
        # A model refusal is not read text but a missing answer. An empty line
        # is more honest than an invention and counts as a failed transcription.
        res[str(p)] = "" if text is None else text
        if i % 10 == 0 or i == len(paths):
            tmp = cache.with_suffix(cache.suffix + ".tmp")
            tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
            tmp.replace(cache)
    tmp = cache.with_suffix(cache.suffix + ".tmp")
    tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    tmp.replace(cache)
    return {str(p): res.get(str(p), "") for p in paths}


def run(engine: str, paths: list[Path], lang: str | None = None,
        cache_dir: Path | None = None) -> dict[str, str]:
    cache_dir = cache_dir or DATA / "htr"
    if engine not in ("tesseract", *CLOUD_ENGINES, *OLLAMA_ENGINES):
        ensure_model(engine)
    if engine in CLOUD_ENGINES:
        from .. import cloud
        # The model is part of the cache name (cloud.cache_path): otherwise
        # answers of an older model would pass for the new one's — the same
        # trap as model_fingerprint. Kept in this run's cache directory.
        cache = cache_dir / cloud.cache_path().name
        out = cloud.transcribe_many(paths, cache, progress=lambda m: print("  " + m, flush=True))
        return {k: ("" if looks_like_chatter(v) else v) for k, v in out.items()}
    if engine == "tesseract":
        return tesseract(paths, lang or TESS_LANG["unknown"])
    if engine in KRAKEN_MODELS:
        return kraken(paths, engine)
    if engine in OLLAMA_ENGINES:
        from .. import vlm
        out = ollama_vlm(paths, cache_dir / f"ollama-{_safe(vlm.MODEL)}.json")
        return {k: ("" if looks_like_chatter(v) else v) for k, v in out.items()}
    if engine in hf_engines():
        name = f"{engine}{model_fingerprint(engine)}.json"
        out = hf(paths, engine, cache_dir / name)
        return {k: ("" if looks_like_chatter(v) else v) for k, v in out.items()}
    raise KeyError(engine)
