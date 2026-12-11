"""How much worker memory a queued job will take.

Derived from the very arguments the job runs with (remote.JOBS), not from a
separate table: a second table would drift from the first after the first
routing change. Model sizes come from the hub's model mirror (models/hf),
where all weights live; ollama models are not on the hub, so their sizes are
asked from ollama when it is reachable, or taken from the table below.

Engines load one after another, not together, so the peak is the largest of
the models. Training takes noticeably more than the model itself
(gradients, optimizer state, activations); that is a note, not a made-up
number.
"""
from __future__ import annotations

import functools
import json
import os
import tomllib
import urllib.request
from pathlib import Path

from .config import cfg
from .config import path as config_path


def _worker_ram_gb() -> float | None:
    """[remote] worker_ram_gb, or this machine's RAM when there is no hub."""
    v = float(cfg("remote", "worker_ram_gb", 0) or 0)
    if v > 0:
        return v
    if cfg("remote", "hub", ""):
        return None                   # the hub cannot know the worker's memory
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30)
    except (ValueError, OSError, AttributeError):
        return None


# Memory is shared by CPU and GPU on Apple silicon, so this is the whole budget.
WORKER_RAM_GB = _worker_ram_gb()

# Approximate download sizes (GB) of common ollama vision models, used when
# ollama itself cannot be asked (e.g. on the hub). See `ollama list`.
OLLAMA_GB = {
    "qwen3-vl:4b": 3.3,
    "qwen3-vl:8b": 6.1,
    "qwen3-vl:30b-a3b-instruct": 19.0,
    "qwen3-vl:30b": 19.0,
    "qwen2.5vl:7b": 6.0,
}


@functools.lru_cache(maxsize=None)
def _ollama_gb(model: str) -> float | None:
    from . import vlm
    try:
        with urllib.request.urlopen(f"{vlm.OLLAMA_URL}/api/tags", timeout=2) as r:
            for m in json.loads(r.read()).get("models", []):
                if m.get("name") == model and m.get("size"):
                    return round(m["size"] / 1e9, 1)
    except Exception:
        pass
    return OLLAMA_GB.get(model)


@functools.lru_cache(maxsize=None)
def _dir_gb(path: str) -> float | None:
    p = Path(path)
    if not p.exists():
        return None
    total = sum(f.stat().st_size for f in p.rglob("*")
                if f.is_file() and ".cache" not in f.parts)
    return round(total / 1e9, 1)


def _engine_gb(engine: str) -> tuple[str, float | None]:
    from .htr import engines
    if engine == "tesseract" or engine in getattr(engines, "CLOUD_ENGINES", ()):
        return engine, 0.0            # Tesseract and the cloud take no worker memory
    if engine in getattr(engines, "OLLAMA_ENGINES", {}):
        from . import vlm
        return f"{engine} (ollama)", _ollama_gb(vlm.MODEL)
    d = engines.model_dir_for(engine)
    return engine, (_dir_gb(str(d)) if d else None)


def _arg(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def _router() -> dict:
    with open(config_path("router"), "rb") as f:
        return tomllib.load(f)


def _engines_for(args: list[str]) -> tuple[list[str], list[tuple[str, float | None]], str]:
    """(engines, other models [(name, GB)], note)."""
    cmd = args[0] if args else ""
    kinds = (_arg(args, "--kinds") or "").split(",") if "--kinds" in args else None
    if cmd == "htr":
        r = _router()
        if "--second" in args:
            sec = r.get("second_pass", {})
            return [e for k, e in sec.items() if not kinds or k in kinds], [], ""
        by = r.get("by_kind", {})
        eng = [v["engine"] for k, v in by.items() if not kinds or k in kinds]
        if not kinds and "fallback" in r:
            eng.append(r["fallback"]["engine"])
        return eng, [], ""
    if cmd == "finetune":
        from .htr.finetune import BASES
        base = _arg(args, "--base") or "trocr-pl-metrical"
        d = BASES.get(base)
        return [], [(base, _dir_gb(str(d)) if d else None)], \
            "training: 2-3 times the memory of the model itself"
    if cmd == "bench":
        from .htr.bench import CANDIDATES
        only = _arg(args, "--engines")
        eng = only.split(",") if only else sorted({e for c in CANDIDATES.values() for e, _ in c})
        return eng, [], "engines one after another"
    if cmd in ("gt", "blocks"):
        from .htr.gt import GROUPS
        groups = (_arg(args, "--groups") or "").split(",")
        return [g[3] for g in GROUPS if not groups[0] or g[0] in groups], [], "drafts for cards"
    if cmd == "confidence":
        return [_arg(args, "--engine") or "trocr-pl-ft"], [], ""
    if cmd == "facts" and "--reground" in args:
        return [], [], "text matching only, no model"
    if cmd in ("layers", "facts", "lineclass") or (cmd == "classify" and "--vlm" in args) \
            or (cmd == "classify" and "--vlm-only" in args):
        from . import vlm
        return [], [(f"{vlm.MODEL} (ollama)", _ollama_gb(vlm.MODEL))], ""
    if cmd == "segment":
        return [], [("kraken (segmentation)", 0.05)], ""
    return [], [], ""


def job_resources(kind: str) -> dict:
    """{'models': [{'name', 'gb'}], 'peak_gb', 'ram_gb', 'note'} for a job kind."""
    from .remote import JOBS
    if kind not in JOBS:
        return {"models": [], "peak_gb": None, "note": ""}
    try:
        eng, other, note = _engines_for(JOBS[kind][0])
        models = [_engine_gb(e) for e in dict.fromkeys(eng)] + other
    except Exception as exc:          # showing resources must not break the queue page
        return {"models": [], "peak_gb": None, "note": f"could not estimate: {exc}"}
    models = [(n, g) for n, g in models if g != 0.0]       # Tesseract is not a model in memory
    known = [g for _, g in models if g is not None]
    return {"models": [{"name": n, "gb": g} for n, g in models],
            "peak_gb": max(known) if known else None,
            "ram_gb": WORKER_RAM_GB, "note": note}
