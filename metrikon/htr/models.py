"""Heavy models: they live on the worker and are downloaded on request.

The hub does not need model weights: tens of gigabytes, and the GPU / Apple
silicon is on the worker. The hub queues `metrikon job add download-models`
(or a job that needs an engine), and the worker fetches what is missing.
Downloads resume where they stopped, so a transfer interrupted by a flaky
connection simply catches up on the next try.

Sources, in the order they are tried for a missing directory (ensure()):
  1. the hub's mirror (`<hub_dir>/models/...`, if [remote] hub is set) —
     usually on the same network, so the fastest;
  2. the Hugging Face Hub (base models and published adapters) or Zenodo
     (Kraken models).
On a single machine without a hub, step 1 is skipped.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from ..config import DATA, path

MODEL_ROOT = path("models")
HF_PY = path("venv_htr") / "bin" / "python"
MODELS = MODEL_ROOT / "hf"
FT_DIR = MODEL_ROOT / "ft"

# Training leftovers that repositories keep next to the weights; they double the size.
TRAIN_LEFTOVERS = ["optimizer.pt", "rng_state.pth", "training_args.bin", "scheduler.pt",
                   "checkpoint-*/*"]

# Repository -> what to skip. Downloaded by `metrikon models --download`, in
# this order (most useful first): the bases the example router uses and the
# bases that fine-tuning starts from.
MANIFEST: dict[str, list[str]] = {
    "meldynamics/polish-metrical-htr-experimental": TRAIN_LEFTOVERS + ["pytorch_model.bin"],
    "dh-unibe/trocr-kurrent": TRAIN_LEFTOVERS + ["pytorch_model.bin"],
    "eldrar/cyrillic-large-handwritten-uk-rykopys": TRAIN_LEFTOVERS + ["pytorch_model.bin"],
    "cyrillic-trocr/trocr-handwritten-cyrillic": TRAIN_LEFTOVERS,
    "Kansallisarkisto/cyrillic-htr-model": TRAIN_LEFTOVERS,       # weights only as .bin
    "stanford-oval/churro-3B": [],
}
# Not downloaded by default, but known: ensure() and `--repo` fetch them on
# demand. These are bench candidates that lost on our material, or are large.
OPTIONAL: dict[str, list[str]] = {
    "dh-unibe/trocr-kurrent-XVI-XVII": TRAIN_LEFTOVERS + ["pytorch_model.bin"],
    "IHPAN/LightOnOCR-2-1B-htr-polish-1": TRAIN_LEFTOVERS,
    "lightonai/LightOnOCR-2-1B-base": ["*.png"],
    "fhswf/TrOCR_german_handwritten": TRAIN_LEFTOVERS,
    "magistermilitum/tridis_v2_HTR_historical_manuscripts": TRAIN_LEFTOVERS,
    # Both small (0.7B) and both supported natively by transformers. Neither
    # has seen historical European handwriting; they are here mostly as small
    # bases for fine-tuning, since churro-3B is hard to fine-tune in 24 GB.
    "stepfun-ai/GOT-OCR-2.0-hf": TRAIN_LEFTOVERS,
    "florence-community/Florence-2-large": TRAIN_LEFTOVERS,
}
# Public LoRA adapters (a few megabytes each); see hf_worker.PRETRAINED_ADAPTERS.
# Their bases are in MANIFEST. Adapters registered in [htr.adapters] with
# `repo = ...` are known as well (see known_repos()).
ADAPTERS: dict[str, list[str]] = {
    "slawa188/trocr-polish-latin-cursive-galicia-lora": TRAIN_LEFTOVERS,
    "slawa188/trocr-kurrent-galicia-lora": TRAIN_LEFTOVERS,
    "slawa188/trocr-ukrainian-cursive-galicia-lora": TRAIN_LEFTOVERS,
}

# Kraken models live on Zenodo as single files, not on HF as repositories.
# They go to <models>/kraken/, which is where engines.KRAKEN_MODELS looks.
KRAKEN_DIR = MODEL_ROOT / "kraken"
ZENODO: dict[str, tuple[str, str]] = {
    # McCATMuS: handwriting, print and typescript of the 16th–21st centuries,
    # 7 languages, ~118k lines. Polish is not among them, but it is Latin-script
    # cursive of the right period — unlike the medieval and purely French
    # models, which we rejected.
    "McCATMuS_nfd_nofix_V1.mlmodel": ("13788177", "McCATMuS_nfd_nofix_V1.mlmodel"),
}


def _worker():
    from .engines import _worker as w
    return w()


def known_repos() -> dict[str, list[str]]:
    """Every repository we know how to fetch -> ignore patterns."""
    out: dict[str, list[str]] = {**MANIFEST, **OPTIONAL, **ADAPTERS}
    try:
        for repo in _worker().ADAPTER_REPOS.values():
            out.setdefault(repo, TRAIN_LEFTOVERS)
    except Exception:          # a broken [htr.adapters] entry must not break downloads
        pass
    return out


def download_zenodo(progress=print, names: list[str] | None = None) -> dict[str, str]:
    """Zenodo files. Separate from HF: repositories there, one file per record here."""
    import urllib.error
    import urllib.request
    status = {}
    KRAKEN_DIR.mkdir(parents=True, exist_ok=True)
    for name, (record, key) in ZENODO.items():
        if names is not None and name not in names:
            continue
        dest = KRAKEN_DIR / name
        if dest.exists() and dest.stat().st_size > 0:
            status[name] = "ok"
            progress(f"  {name}: already here")
            continue
        url = f"https://zenodo.org/api/records/{record}/files/{key}/content"
        progress(f"downloading {name}…")
        for attempt in range(1, 6):
            try:
                tmp = dest.with_suffix(dest.suffix + ".part")
                urllib.request.urlretrieve(url, tmp)
                tmp.replace(dest)      # whole-file replace: an interruption leaves no half file
                status[name] = "ok"
                break
            except (urllib.error.URLError, OSError) as exc:
                status[name] = f"error: {exc}"
                progress(f"  {name}: interrupted, attempt {attempt}/5, waiting 30 s")
                time.sleep(30)
        progress(f"  {name}: {status[name]}")
    return status


def local_dir(repo: str) -> Path:
    return MODELS / repo.replace("/", "__")


def repos_for_engine(engine: str) -> list[str]:
    """Repositories an engine needs: its base and, for an adapter, the adapter.

    Raises KeyError for a name that is neither an engine with known weights
    nor a Kraken model.
    """
    from .engines import KRAKEN_MODELS, adapter_dir_for, model_dir_for
    if engine in KRAKEN_MODELS:
        name = KRAKEN_MODELS[engine].name
        if name in ZENODO:
            return [f"zenodo:{name}"]
        raise KeyError(f"{engine}: put {name} into {KRAKEN_DIR} by hand")
    repos = known_repos()
    by_dir = {local_dir(r): r for r in repos}
    out = []
    w = _worker()
    d = model_dir_for(engine)
    if d is None:
        raise KeyError(f"{engine}: not a model engine")
    if d in by_dir:
        out.append(by_dir[d])
    if engine == "lighton-pl":
        out.append("IHPAN/LightOnOCR-2-1B-htr-polish-1")
    if engine in w.ADAPTER_REPOS:
        out.append(w.ADAPTER_REPOS[engine])
    elif adapter_dir_for(engine, w) is not None:
        a = adapter_dir_for(engine, w)
        if not (a / "adapter_config.json").exists():
            raise KeyError(f"{engine}: local adapter {a} is missing — train it "
                           "(docs/TRAINING.md) or copy it from the machine that did")
    return out


def download(repos: list[str] | None = None, progress=print) -> dict[str, str]:
    """Download repositories (default: MANIFEST plus the Zenodo files).

    An entry without a '/' is taken as an ENGINE name and expanded to the
    repositories it needs (base + adapter), e.g. ``trocr-kurrent-galicia``.
    """
    status: dict[str, str] = {}
    if repos is None:
        todo = list(MANIFEST)
        status.update(download_zenodo(progress))
    else:
        todo = []
        for r in repos:
            if "/" in r and not r.startswith("zenodo:"):
                todo.append(r)
                continue
            try:
                todo += repos_for_engine(r) if not r.startswith("zenodo:") else [r]
            except KeyError as exc:
                status[r] = f"error: {exc.args[0] if exc.args else exc}"
                progress(f"  {r}: {status[r]}")
    repos_known = known_repos()
    for repo in dict.fromkeys(todo):
        if repo.startswith("zenodo:"):
            status.update(download_zenodo(progress, names=[repo.split(":", 1)[1]]))
            continue
        ignore = repos_known.get(repo, TRAIN_LEFTOVERS)
        progress(f"downloading {repo}…")
        code = ("from huggingface_hub import snapshot_download\n"
                f"snapshot_download({repo!r}, local_dir={str(local_dir(repo))!r},"
                f" ignore_patterns={ignore!r})\n")
        # Connections drop; snapshot_download resumes where it stopped, so we
        # simply retry after a pause instead of failing the whole job.
        for attempt in range(1, 21):
            r = subprocess.run([str(HF_PY), "-c", code], capture_output=True, text=True)
            if r.returncode == 0:
                status[repo] = "ok"
                break
            status[repo] = f"error: {r.stderr.strip()[-300:]}"
            progress(f"  {repo}: interrupted, attempt {attempt}/20, waiting 60 s")
            time.sleep(60)
        progress(f"  {repo}: {status[repo]}")
    return status


def router_engines(router: dict, second: bool = True) -> list[str]:
    """Engines a routing table uses: by kind, fallback and (optionally) second pass."""
    eng = [v.get("engine") for v in (router.get("by_kind") or {}).values()]
    eng.append((router.get("fallback") or {}).get("engine"))
    if second:
        eng += list((router.get("second_pass") or {}).values())
    return [e for e in dict.fromkeys(eng) if e]


def download_for_router(router_path: Path | None = None, second: bool = True,
                        progress=print) -> dict[str, str]:
    """Fetch exactly what the routing table needs, instead of the whole MANIFEST."""
    import tomllib
    from .engines import CLOUD_ENGINES, OLLAMA_ENGINES
    with open(router_path or path("router"), "rb") as fh:
        router = tomllib.load(fh)
    names = [e for e in router_engines(router, second)
             if e != "tesseract" and e not in CLOUD_ENGINES and e not in OLLAMA_ENGINES]
    return download(names, progress) if names else {}


# ── Cleanup ──────────────────────────────────────────────────────────────────
#
# Three sources that grow on their own:
#   * base models — tens of gigabytes, most of which lost the bench for good;
#   * hyper-parameter sweep directories — six per run, temporary by nature;
#   * engine caches with stale weight fingerprints — left behind by retraining.
#
# The main caveat: a fine-tuned adapter DOES NOT WORK without its base.
# Deleting a base would break every adapter on top of it, so bases of existing
# adapters are protected separately.

# Repository -> why it may be removed. Absent = may not.
PRUNABLE = {
    "stepfun-ai/GOT-OCR-2.0-hf":
        "trained on modern Chinese and English text; near-useless on historical cursive",
    "florence-community/Florence-2-large":
        "general-purpose model; OCR is only one of its tasks, far behind HTR models",
    "lightonai/LightOnOCR-2-1B-base":
        "worse than an empty output on handwriting in our bench",
    "IHPAN/LightOnOCR-2-1B-htr-polish-1":
        "adapter for LightOnOCR, which is removed",
    "magistermilitum/tridis_v2_HTR_historical_manuscripts":
        "11th–16th-century scripts; clearly behind Kurrent models on 19th-century hands",
    "fhswf/TrOCR_german_handwritten":
        "modern handwriting, not historical Kurrent",
}


def adapter_bases() -> set[str]:
    """Bases that EXISTING adapters depend on. These are never touched."""
    w = _worker()
    need = set()
    for engine, (adapter, base_key) in w.FINETUNED.items():
        if (adapter / "adapter_config.json").exists():
            need.add(str(w.TROCR[base_key][0]))
    for d in w.CHURRO_ADAPTERS.values():
        if (d / "adapter_config.json").exists():
            need.add(str(w.CHURRO_BASE))
    return need


def _size(path_) -> int:
    if not path_.exists():
        return 0
    return sum(f.stat().st_size for f in path_.rglob("*") if f.is_file())


def prune(apply: bool = False, progress=print) -> dict:
    """What can be removed and why. Without apply it only shows."""
    import shutil
    from .engines import hf_engines, model_fingerprint
    protected = adapter_bases()
    plan: list[tuple[str, int, str]] = []

    for repo, why in PRUNABLE.items():
        d = local_dir(repo)
        if not d.exists():
            continue
        if str(d) in protected:
            progress(f"  PROTECTED {repo}: an existing adapter depends on it")
            continue
        plan.append((str(d), _size(d), f"{repo}: {why}"))

    # Sweep directories: temporary by nature, the summary is in sweep.json.
    for d in FT_DIR.glob("*/sweep-*"):
        if d.is_dir():
            plan.append((str(d), _size(d), f"{d.name}: hyper-parameter sweep node"))

    # Caches with a stale weight fingerprint: that adapter version is gone.
    #
    # Only for engines whose adapter IS HERE. On a machine without models (the
    # hub) the fingerprint is empty, and every fingerprinted cache would look
    # stale — cleanup would wipe valid data synced from the worker.
    live = set()
    checkable = set()
    for e in hf_engines():
        fp = model_fingerprint(e)
        if fp:
            checkable.add(e)
            live.add(f"{e}{fp}.json")
        else:
            live.add(f"{e}.json")
    for cache_dir in (DATA / "htr", DATA / "htr" / "run", DATA / "htr" / "run2"):
        if not cache_dir.exists():
            continue
        for f in cache_dir.glob("*.json"):
            if f.name.startswith(("bench", "sweep", "lineclass", "confidence")):
                continue
            stem = f.stem.rsplit("-", 1)
            base = stem[0] if len(stem) == 2 and len(stem[1]) == 8 else f.stem
            if base in checkable and f.name not in live:
                plan.append((str(f), f.stat().st_size,
                             f"{f.name}: cache of an outdated weight version"))

    total = sum(sz for _, sz, _ in plan)
    for p, sz, why in plan:
        progress(f"  {sz / 1e9:6.2f} GB  {why}")
        if apply:
            p_ = Path(p)
            shutil.rmtree(p_) if p_.is_dir() else p_.unlink(missing_ok=True)
    progress(f"\n  {total / 1e9:.2f} GB {'freed' if apply else 'can be freed'}"
             f" ({len(plan)} entries)")
    return {"items": len(plan), "bytes": total, "applied": apply}


# ── Mirror on the hub and on-demand fetching ─────────────────────────────────
#
# The hub can keep the weights so that the worker fetches them per job instead
# of holding them permanently.
#
# One caveat explains the order. A worker may reach the hub over the internet,
# and a home uplink is usually narrower than a Hugging Face download — fetching
# a 6 GB model from the hub can be SLOWER than from the CDN. So: first the hub
# (on a shared network it is the fastest), and if that fails, Hugging Face.
# Both cases work, and neither depends on guesses about the network.
#
# The mirror layout is `<hub_dir>/models/{hf,kraken,ft}/`, i.e. the default
# [paths] models on the hub.


def _hub():
    """(hub, hub_dir, rsync) or None when no hub is configured."""
    from ..remote import HUB, HUB_DIR, _rsync
    if not HUB or not HUB_DIR:
        return None
    return HUB, HUB_DIR, _rsync


def push_to_hub(progress=print) -> dict:
    """Copy the weights present on this worker into the hub's mirror."""
    hub = _hub()
    if hub is None:
        progress("no hub configured ([remote] hub / hub_dir) — nothing to push")
        return {"pushed": 0}
    host, hub_dir, _rsync = hub
    if not MODELS.exists() and not FT_DIR.exists():
        progress("no models here — nothing to copy")
        return {"pushed": 0}
    n = 0
    for sub in (MODELS, FT_DIR):
        if not sub.exists():
            continue
        for d in sorted(sub.iterdir()):
            if not d.is_dir():
                continue
            progress(f"  → hub: {sub.name}/{d.name} ({_size(d) / 1e9:.1f} GB)")
            _rsync(str(d) + "/", f"{host}:{hub_dir}/models/{sub.name}/{d.name}/")
            n += 1
    if KRAKEN_DIR.exists():
        _rsync(str(KRAKEN_DIR) + "/", f"{host}:{hub_dir}/models/kraken/")
    progress(f"directories copied: {n}")
    return {"pushed": n}


# Old name, kept for callers written against the two-host setup.
push_to_pi = push_to_hub


def _has_weights(d: Path) -> bool:
    return d.exists() and (any(d.glob("*.safetensors")) or any(d.glob("*.bin"))
                           or any(d.glob("*.mlmodel")))


def ensure(model_dir: Path, progress=print) -> bool:
    """Are the weights here? If not, fetch them: first from the hub, then from HF."""
    if model_dir.exists() and (any(model_dir.glob("*.safetensors"))
                               or any(model_dir.glob("pytorch_model*.bin"))
                               or any(model_dir.glob("*.mlmodel"))):
        return True
    try:
        rel = model_dir.relative_to(MODEL_ROOT).as_posix()
    except ValueError:
        rel = None
    shown = f"models/{rel}" if rel else str(model_dir)
    try:
        hub = _hub() if rel else None
    except Exception:
        hub = None
    if hub is not None:
        host, hub_dir, _rsync = hub
        progress(f"weights missing locally: {shown} — fetching from the hub")
        try:
            model_dir.mkdir(parents=True, exist_ok=True)
            _rsync(f"{host}:{hub_dir}/models/{rel}/", str(model_dir) + "/", attempts=2)
            if _has_weights(model_dir):
                progress(f"  from the hub: done ({_size(model_dir) / 1e9:.1f} GB)")
                return True
        except Exception as exc:
            progress(f"  hub fetch failed: {type(exc).__name__}")
    else:
        progress(f"weights missing locally: {shown}")
    # No mirror on the hub, or the link is too slow — go to the original source.
    repo = next((r for r in known_repos() if local_dir(r) == model_dir), None)
    if repo is None:
        if model_dir == KRAKEN_DIR:
            st = download_zenodo(progress)
            return all(v == "ok" for v in st.values()) and _has_weights(model_dir)
        progress(f"  no known source to download {shown}")
        return False
    progress(f"  downloading from Hugging Face: {repo}")
    return download([repo], progress).get(repo) == "ok"
