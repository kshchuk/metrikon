"""Hugging Face engines, run in a separate environment (.venv-htr).

Started as a file, not as a module of the package: .venv-htr does not carry
the main pipeline's dependencies (opencv, pymupdf), and there is no reason to
pull them in here.

    .venv-htr/bin/python metrikon/htr/hf_worker.py --engine churro --input in.json --output out.json

in.json is a list of image paths; out.json is {path: text}. Results are
flushed to disk as the run goes, so an interruption does not lose finished work.

Where the weights live (all under ``[paths] models``, default ``models/``):

* base models: ``hf/<owner>__<repo>/`` (downloaded by ``metrikon models``);
* LoRA adapters on top of a base (``FINETUNED`` for TrOCR, ``CHURRO_ADAPTERS``
  for churro), from three sources:
    - trained locally with finetune.py: ``ft/<name>/``; the engine name is the
      directory name and the base is read from its ``train_report.json``;
    - published on the Hugging Face Hub (``PRETRAINED_ADAPTERS``, or an
      ``[htr.adapters]`` entry with ``repo = "owner/name"``): downloaded into
      ``hf/<owner>__<name>/`` on first use;
    - any directory named by an ``[htr.adapters]`` entry with ``path = ...``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# The package's own checkout: config.py is loaded from here by path.
CODE = Path(__file__).resolve().parents[2]


def _load_config():
    """metrikon/config.py, loaded by file path.

    This file runs inside .venv-htr as a plain script, and the main
    environment also loads it by path (engines.py, models.py), so a relative
    ``from ..config import`` is not available. config.py needs only the
    standard library, so loading it directly works in both environments.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_metrikon_config", CODE / "metrikon" / "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_CONFIG = _load_config()
MODEL_ROOT = _CONFIG.path("models")
MODELS = MODEL_ROOT / "hf"
FT = MODEL_ROOT / "ft"


def _cfg(section: str, key: str, default=None):
    return _CONFIG.cfg(section, key, default)


def local_dir(repo: str) -> Path:
    """Where a Hugging Face repository is stored locally (same rule as models.py)."""
    return MODELS / repo.replace("/", "__")


TROCR = {
    # engine -> (model directory, processor directory)
    # Best in our probes on 20th-century Cyrillic handwriting.
    "trocr-cyrillic": (MODELS / "cyrillic-trocr__trocr-handwritten-cyrillic",
                       MODELS / "cyrillic-trocr__trocr-handwritten-cyrillic"),
    # Better on the pre-reform orthography with ъ/ѣ.
    "trocr-kansallis": (MODELS / "Kansallisarkisto__cyrillic-htr-model",
                        MODELS / "Kansallisarkisto__cyrillic-htr-model" / "processor"),
    # University of Bern (DH): 19th-century Kurrent and early Kurrent (16th–17th c.).
    "trocr-kurrent": (MODELS / "dh-unibe__trocr-kurrent", MODELS / "dh-unibe__trocr-kurrent"),
    "trocr-kurrent-early": (MODELS / "dh-unibe__trocr-kurrent-XVI-XVII",
                            MODELS / "dh-unibe__trocr-kurrent-XVI-XVII"),
    # FHSWF: fine-tuned from trocr-large-handwritten on fhswf/german_handwriting.
    # The card does not say whether the handwriting is historical or modern; it
    # looks modern, so expectations for Kurrent are low. It is a candidate
    # because checking it is cheap (0.3B) and open Kurrent models are scarce.
    "trocr-de-hand": (MODELS / "fhswf__TrOCR_german_handwritten",
                      MODELS / "fhswf__TrOCR_german_handwritten"),
    # Ukrainian manuscripts (RUKOPYS corpus), fine-tuned from Kansallisarkisto/cyrillic-large.
    "trocr-ukr-rukopys": (MODELS / "eldrar__cyrillic-large-handwritten-uk-rykopys",
                          MODELS / "eldrar__cyrillic-large-handwritten-uk-rykopys"),
    # Polish metrical books 1800–1865, fine-tuned from Kansallisarkisto/multicentury.
    "trocr-pl-metrical": (MODELS / "meldynamics__polish-metrical-htr-experimental",
                          MODELS / "meldynamics__polish-metrical-htr-experimental"),
    # TRIDIS v2: Latin, Old French, Old Spanish and Middle High German of the
    # 11th–16th centuries. The period is far from 19th–20th-century registers,
    # but the "cursiva" script is related to what parish clerks wrote, and the
    # check is cheap: 0.6B and the same TrOCR-large as the other candidates.
    "trocr-tridis": (MODELS / "magistermilitum__tridis_v2_HTR_historical_manuscripts",
                     MODELS / "magistermilitum__tridis_v2_HTR_historical_manuscripts"),
}
# The metrical-books model was trained on 192x1024 lines and its card requires this flag.
TROCR_GENERATE = {"trocr-pl-metrical": {"interpolate_pos_encoding": True, "num_beams": 1}}

# IHPAN (Institute of History, Polish Academy of Sciences): a LoRA adapter for
# LightOnOCR-2-1B for early-20th-century Polish handwriting. The prompt and the
# 1540 px limit are taken verbatim from the model card.
LIGHTON_BASE = MODELS / "lightonai__LightOnOCR-2-1B-base"
LIGHTON_PL = MODELS / "IHPAN__LightOnOCR-2-1B-htr-polish-1"
GOT_DIR = MODELS / "stepfun-ai__GOT-OCR-2.0-hf"
FLORENCE_DIR = MODELS / "florence-community__Florence-2-large"
CHURRO_BASE = MODELS / "stanford-oval__churro-3B"

LIGHTON_PROMPT = ("Przepisz dokładnie tekst z obrazu. Zachowaj polskie znaki, "
                  "interpunkcję i podział na wiersze.")

# Verbatim from the stanford-oval/Churro repository (src/churro_ocr/prompts/ocr.py).
CHURRO_SYSTEM = (
    "You are an expert in diplomatic transcription of historical documents from various "
    "languages. Your task is to extract the full text from a given page. Only output the "
    "transcribed text between <output> and </output> tags.")
CHURRO_USER = (
    "Follow these instructions:\n\n"
    "1. You will be provided with a scanned document page.\n\n"
    "2. Perform transcription on the entirety of the page, converting all visible text into "
    "the following format. Include handwritten and print text, if any. Include tables, "
    "captions, headers, main text and all other visible text.\n\n"
    "3. If you encounter any non-text elements, simply skip them without attempting to "
    "describe them.\n\n"
    "4. Do not modernize or standardize the text. For example, if the transcription is using "
    '"ſ" instead of "s" or "а" instead of "a", keep it that way.\n\n'
    "5. When you come across text in languages other than English, transcribe it as "
    "accurately as possible without translation.\n\n"
    "6. Output the OCR result in the following format:\n\n"
    "<output>\nextracted text here\n</output>\n\n"
    "Remember, your goal is to accurately transcribe the text from the scanned page as much "
    "as possible. Process the entire page, even if it contains a large amount of text, and "
    "provide clear, well-formatted output. Pay attention to the appropriate reading order "
    "and layout of the text.")
# Refusals and "apologies" instead of text — seen on line fragments.
REFUSAL = re.compile(r"I'm sorry|I can't|I cannot|I am sorry|Could you please", re.I)


# How many lines are fed to the model at once.
#
# One at a time, each line is about thirty SEQUENTIAL decoder steps, each
# waiting for the previous one; the GPU mostly idles computing a small matrix
# instead of a large one. That gave 0.3 lines/s on churro. In a batch, the same
# thirty steps serve every line at once.
#
# 8 and not more: line images differ in width and Qwen2.5-VL pads the batch to
# the widest one, so an oversized batch spends memory on padding.
BATCH = int(os.environ.get("METRIKON_HTR_BATCH") or _cfg("htr", "batch", 8))

SAVE_EVERY = 50
_since_save = [0]

# Training leftovers that some repositories keep next to the weights; they
# double the download and are never needed for inference.
_HF_IGNORE = ["optimizer.pt", "rng_state.pth", "training_args.bin", "scheduler.pt",
              "checkpoint-*/*"]


def _save(out: Path, res: dict, force: bool = False) -> None:
    """Flush the cache to disk. Not after every line: on a ground-truth set of
    a hundred lines that was cheap, but on a full run over tens of thousands
    of lines rewriting the whole file after each line means quadratic write
    volume — tens of gigabytes for a few megabytes of data. Flushing every
    SAVE_EVERY batches bounds the work an interrupted run can lose."""
    # Marker for the parent process (engines.hf), which forwards these lines
    # as job progress. After EVERY batch, not only when writing to disk: we
    # are called once per batch, so the disk write happens once per SAVE_EVERY
    # batches (400 lines), and a slow engine would stay silent for half an hour.
    print(f"@@done {len(res)}", file=sys.stderr, flush=True)
    _since_save[0] += 1
    if not force and _since_save[0] < SAVE_EVERY:
        return
    _since_save[0] = 0
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    tmp.replace(out)          # whole-file replace: an interruption never leaves half a JSON


def device() -> str:
    """CUDA on a GPU worker, MPS on Apple silicon, otherwise CPU."""
    import torch
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


# ── LoRA adapters ────────────────────────────────────────────────────────────
#
# A fine-tuned engine is an adapter on top of a base model. Measure it with the
# same bench and on the same held-out lines as every other engine — otherwise
# its number is not comparable with the table.

# Local fine-tunes with the conventional names used in docs/TRAINING.md
# (finetune.py --out <name>). They are listed so that these names resolve —
# and report "not available" — even before the adapter has been trained; any
# other directory under <models>/ft/ is discovered from its train_report.json.
LOCAL_FT = {
    "trocr-pl-ft": "trocr-pl-metrical",
    # Same fine-tune with model-made labels (pseudo_label) added to the training
    # set; kept separately to compare with trocr-pl-ft on human lines.
    "trocr-pl-ft-pseudo": "trocr-pl-metrical",
    "trocr-kurrent-ft": "trocr-kurrent",
    "trocr-ukr-ft": "trocr-ukr-rukopys",
}

# Public adapters on the Hugging Face Hub, fine-tuned on 19th–20th-century
# parish registers from Galicia. Optional: nothing downloads them until an
# engine that uses them is requested. engine -> (repository, base engine).
PRETRAINED_ADAPTERS = {
    "trocr-pl-galicia": ("slawa188/trocr-polish-latin-cursive-galicia-lora",
                         "trocr-pl-metrical"),
    "trocr-kurrent-galicia": ("slawa188/trocr-kurrent-galicia-lora", "trocr-kurrent"),
    "trocr-ukr-galicia": ("slawa188/trocr-ukrainian-cursive-galicia-lora",
                          "trocr-ukr-rukopys"),
}

# churro is a different architecture (Qwen2.5-VL), so its adapters run through
# run_churro, not run_finetuned.
CHURRO_FT = FT / "churro-ft"
CHURRO_FT_SOFT = FT / "churro-ft-soft"

# Names that are engines in their own right and can never be adapter names.
_RESERVED = {"churro", "lighton-pl", "got-ocr2", "florence2", *TROCR}


def base_of(adapter: Path) -> str | None:
    """Base engine of an adapter directory, or None if it cannot be told.

    train_report.json (written by finetune.py) names it directly. Adapters
    from elsewhere carry only PEFT's adapter_config.json, whose
    base_model_name_or_path is either a repository id or a local path; both
    are matched against the known base directories.
    """
    rep = adapter / "train_report.json"
    if rep.exists():
        try:
            b = json.loads(rep.read_text(encoding="utf-8")).get("base")
        except (OSError, ValueError):
            b = None
        if b in TROCR or b == "churro":
            return b
    conf = adapter / "adapter_config.json"
    if conf.exists():
        try:
            ref = json.loads(conf.read_text(encoding="utf-8")).get("base_model_name_or_path") or ""
        except (OSError, ValueError):
            ref = ""
        names = {Path(ref).name, ref.replace("/", "__")} - {""}
        for key, (d, _) in TROCR.items():
            if d.name in names:
                return key
        if CHURRO_BASE.name in names:
            return "churro"
    return None


def _registry() -> tuple[dict[str, tuple[Path, str]], dict[str, Path], dict[str, str]]:
    """(FINETUNED, CHURRO_ADAPTERS, ADAPTER_REPOS) from all three sources."""
    ft: dict[str, tuple[Path, str]] = {k: (FT / k, b) for k, b in LOCAL_FT.items()}
    churro: dict[str, Path] = {"churro-ft": CHURRO_FT, "churro-ft-soft": CHURRO_FT_SOFT}
    repos: dict[str, str] = {}
    if FT.is_dir():
        for conf in sorted(FT.glob("*/adapter_config.json")):
            d = conf.parent
            if d.name in ft or d.name in churro or d.name in _RESERVED:
                continue
            b = base_of(d)
            if b == "churro":
                churro[d.name] = d
            elif b:
                ft[d.name] = (d, b)
    for name, (repo, b) in PRETRAINED_ADAPTERS.items():
        ft[name] = (local_dir(repo), b)
        repos[name] = repo
    for name, spec in (_cfg("htr", "adapters", {}) or {}).items():
        if name in _RESERVED or not isinstance(spec, dict):
            print(f"[htr.adapters] {name}: skipped (reserved name or not a table)",
                  file=sys.stderr)
            continue
        repo = spec.get("repo")
        if repo:
            d = local_dir(repo)
        elif spec.get("path"):
            d = Path(spec["path"]).expanduser()
            d = d if d.is_absolute() else _CONFIG.ROOT / d
        else:
            print(f"[htr.adapters] {name}: needs 'repo' or 'path'", file=sys.stderr)
            continue
        b = spec.get("base") or base_of(d)
        if b == "churro":
            churro[name] = d
        elif b in TROCR:
            ft[name] = (d, b)
        else:
            print(f"[htr.adapters] {name}: unknown base {b!r}; set base to one of "
                  f"{', '.join(sorted(TROCR))} or churro", file=sys.stderr)
            continue
        if repo:
            repos[name] = repo
        else:
            repos.pop(name, None)
    return ft, churro, repos


# engine -> (adapter directory, base engine in TROCR)
# engine -> adapter directory (base: churro)
# engine -> Hugging Face repository of the adapter (Hub adapters only)
FINETUNED, CHURRO_ADAPTERS, ADAPTER_REPOS = _registry()

# Every engine this worker can run.
ENGINES = ["churro", *CHURRO_ADAPTERS, "lighton-pl", "got-ocr2", "florence2",
           *TROCR, *FINETUNED]


def adapter_dir(engine: str) -> Path | None:
    if engine in FINETUNED:
        return FINETUNED[engine][0]
    return CHURRO_ADAPTERS.get(engine)


def ensure_adapter(engine: str) -> Path:
    """Adapter directory, downloaded from the Hub first if it is a Hub adapter
    that is not here yet. Adapters are a few megabytes, unlike their bases."""
    d = adapter_dir(engine)
    if d is None:
        raise KeyError(engine)
    repo = ADAPTER_REPOS.get(engine)
    if repo and not (d / "adapter_config.json").exists():
        from huggingface_hub import snapshot_download
        print(f"downloading adapter {repo}", file=sys.stderr, flush=True)
        snapshot_download(repo, local_dir=str(d), ignore_patterns=_HF_IGNORE)
    return d


def processor_dir(engine: str) -> Path:
    """Where to load the TrOCR processor for a fine-tuned engine.

    From the adapter when it carries one: finetune.py saves the processor next
    to the adapter, and if anything about it was changed, the base's is no
    longer the right one. Adapters published without it fall back to the base.
    """
    adapter, base_key = FINETUNED[engine]
    if (adapter / "preprocessor_config.json").exists():
        return adapter
    return TROCR[base_key][1]


def run_finetuned(engine: str, paths: list[str], out: Path, res: dict) -> None:
    import torch
    from peft import PeftModel
    from PIL import Image
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel
    adapter = ensure_adapter(engine)
    _, base_key = FINETUNED[engine]
    model_dir, _ = TROCR[base_key]
    dev = device()
    proc = TrOCRProcessor.from_pretrained(processor_dir(engine))
    base = VisionEncoderDecoderModel.from_pretrained(model_dir)
    model = PeftModel.from_pretrained(base, adapter).to(dev).eval()
    kw = {"max_new_tokens": 96, "num_beams": 4, **TROCR_GENERATE.get(base_key, {})}
    todo = [p for p in paths if p not in res]
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        px = proc(images=[Image.open(p).convert("RGB") for p in chunk],
                  return_tensors="pt").pixel_values.to(dev)
        with torch.no_grad():
            ids = model.generate(px, **kw)
        for p, t in zip(chunk, proc.batch_decode(ids, skip_special_tokens=True)):
            res[p] = t.strip()
        _save(out, res)
    _save(out, res, force=True)


def build_tridis(model_dir: Path):
    """TRIDIS v2 does not load with a plain from_pretrained: the config does
    not describe the checkpoint, and exactly two things must be fixed without
    breaking a third.

    1. Vocabulary. The checkpoint holds two embedding matrices: the canonical
       `decoder.model.decoder.embed_tokens` with 50 265 rows (the original
       RoBERTa) and an added `decoder.embed_tokens` with 8 000. The config
       declares 8 000, so the loader follows the canonical key, sees 50 265 and
       fails. The model's README shows how it was built: take
       trocr-large-handwritten and switch ONLY output_projection to 8 000,
       leaving the input embeddings at 50 265 — the 8k vocabulary's ids index
       the first 8 000 rows of the old matrix. So we build with a 50 265
       vocabulary and restore the 8 000 output layer from the checkpoint.
    2. Positional embeddings. TrOCR adds an offset to max_position_embeddings,
       so the config's 514 yields 516 versus 514 in the checkpoint. The offset
       is computed from a build, not hard-coded.

    What must not break: transformers 5 renamed the ViT layout
    (`encoder.encoder.layer.N.attention.attention.query` → `encoder.layers.N.
    attention.q_proj`). A raw load_state_dict is poisonous here — it would leave
    the WHOLE encoder random, and the model would not crash but produce
    plausible garbage. Only from_pretrained knows the renaming, so we load
    with it and then VERIFY on a probe weight that the renaming happened.
    """
    import torch
    import torch.nn as nn
    from safetensors import safe_open
    from transformers import AutoConfig, VisionEncoderDecoderModel

    weights = model_dir / "model.safetensors"
    cfg = AutoConfig.from_pretrained(model_dir)
    vocab = cfg.decoder.vocab_size                     # 8 000 — the tokenizer's vocabulary
    dim = cfg.decoder.d_model
    emb_key = "decoder.model.decoder.embed_tokens.weight"
    pos_key = "decoder.model.decoder.embed_positions.weight"
    probe_src = "encoder.encoder.layer.0.attention.attention.query.weight"
    probe_dst = "encoder.layers.0.attention.q_proj.weight"
    with safe_open(weights, framework="pt") as f:
        keys = set(f.keys())
        for k in (emb_key, pos_key, probe_src):
            if k not in keys:
                raise RuntimeError(f"tridis: checkpoint has no {k}")
        base_vocab = f.get_slice(emb_key).get_shape()[0]   # 50 265
        ckpt_pos = f.get_slice(pos_key).get_shape()[0]      # 514
        probe = f.get_tensor(probe_src)
        out_w = f.get_tensor("decoder.output_projection.weight")
        out_b = f.get_tensor("decoder.output_projection.bias")

    cfg.decoder.vocab_size = base_vocab
    cfg.decoder.tie_word_embeddings = False            # input and output differ in size
    # The positional offset is a TrOCR implementation detail, so take it from
    # an empty build rather than writing it down as a number.
    with torch.device("meta"):
        probe_model = VisionEncoderDecoderModel(config=cfg)
        built_pos = probe_model.decoder.model.decoder.embed_positions.weight.shape[0]
    cfg.decoder.max_position_embeddings = ckpt_pos - (built_pos - ckpt_pos)

    # The output layer stays at 50 265 and does not match the checkpoint — the
    # only deliberately tolerated mismatch; the real weights are put there below.
    model = VisionEncoderDecoderModel.from_pretrained(
        model_dir, config=cfg, ignore_mismatched_sizes=True)
    model.decoder.output_projection = nn.Linear(dim, vocab)
    with torch.no_grad():
        model.decoder.output_projection.weight.copy_(out_w)
        model.decoder.output_projection.bias.copy_(out_b)
    model.decoder.embed_tokens = nn.Embedding(vocab, dim, padding_idx=1)

    got = model.state_dict().get(probe_dst)
    if got is None or not torch.allclose(got.float().cpu(), probe.float(), atol=1e-5):
        raise RuntimeError(
            "tridis: the ViT encoder weights did not load — transformers did not rename "
            f"{probe_src} to {probe_dst}. Refusing to continue: the encoder would stay "
            "random and the model would produce plausible garbage.")
    model.config.decoder.vocab_size = vocab            # back, for generate
    model.config.vocab_size = vocab
    return model


def run_trocr(engine: str, paths: list[str], out: Path, res: dict) -> None:
    import torch
    from PIL import Image
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel
    if engine in FINETUNED:
        return run_finetuned(engine, paths, out, res)
    model_dir, proc_dir = TROCR[engine]
    dev = device()
    proc = TrOCRProcessor.from_pretrained(proc_dir)
    model = (build_tridis(model_dir) if engine == "trocr-tridis"
             else VisionEncoderDecoderModel.from_pretrained(model_dir)).to(dev).eval()
    kw = {"max_new_tokens": 96, "num_beams": 4, **TROCR_GENERATE.get(engine, {})}
    todo = [p for p in paths if p not in res]
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        px = proc(images=[Image.open(p).convert("RGB") for p in chunk],
                  return_tensors="pt").pixel_values.to(dev)
        with torch.no_grad():
            ids = model.generate(px, **kw)
        for p, t in zip(chunk, proc.batch_decode(ids, skip_special_tokens=True)):
            res[p] = t.strip()
        _save(out, res)
    _save(out, res, force=True)


def run_churro(paths: list[str], out: Path, res: dict, max_new: int,
               adapter: Path | None = None) -> None:
    import torch
    from PIL import Image
    from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration
    m = CHURRO_BASE
    dev = device()
    proc = AutoProcessor.from_pretrained(m, min_pixels=64 * 28 * 28, max_pixels=2400 * 28 * 28)
    model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        m, torch_dtype=torch.bfloat16)
    if adapter is not None:
        from peft import PeftModel
        model = PeftModel.from_pretrained(model, adapter)
    model = model.to(dev).eval()
    msgs = [{"role": "system", "content": [{"type": "text", "text": CHURRO_SYSTEM}]},
            {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": CHURRO_USER}]}]
    prompt = proc.apply_chat_template(msgs, add_generation_prompt=True)
    # Left, not right: during generation right padding would end up BETWEEN the
    # prompt and the answer, and the model would continue the padding.
    proc.tokenizer.padding_side = "left"
    todo = [p for p in paths if p not in res]
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        imgs = [Image.open(p).convert("RGB") for p in chunk]
        inputs = proc(text=[prompt] * len(chunk), images=imgs,
                      return_tensors="pt", padding=True).to(dev)
        with torch.no_grad():
            ids = model.generate(**inputs, max_new_tokens=max_new, do_sample=False,
                                 repetition_penalty=1.05)
        outs = proc.batch_decode(ids[:, inputs["input_ids"].shape[1]:],
                                 skip_special_tokens=True)
        for p, s in zip(chunk, outs):
            _churro_one(p, s, res)
        _save(out, res)
    _save(out, res, force=True)


def _churro_one(p: str, s: str, res: dict) -> None:
    """Parse one churro answer: tags, markup, refusals."""
    mt = re.search(r"<output>(.*?)(</output>|$)", s, re.S)
    text = (mt.group(1) if mt else s).strip()
    # Drop markup such as <Emphasis ...>, keep the text.
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text).strip()
    res[p] = "" if REFUSAL.search(text) else text


def run_got(paths: list[str], out: Path, res: dict, max_new: int) -> None:
    """GOT-OCR2.0 (StepFun, 0.7B). End-to-end OCR without a free-form prompt:
    the mode is set by the call itself, not by text, so unlike general VLMs it
    cannot be told to modernise spelling."""
    import torch
    from PIL import Image
    from transformers import AutoProcessor, GotOcr2ForConditionalGeneration
    m = GOT_DIR
    dev = device()
    proc = AutoProcessor.from_pretrained(m)
    model = GotOcr2ForConditionalGeneration.from_pretrained(
        m, dtype=torch.bfloat16).to(dev).eval()
    for p in paths:
        if p in res:
            continue
        inputs = proc(Image.open(p).convert("RGB"), return_tensors="pt").to(dev)
        with torch.no_grad():
            ids = model.generate(**inputs, do_sample=False, tokenizer=proc.tokenizer,
                                 stop_strings="<|im_end|>", max_new_tokens=max_new)
        res[p] = proc.decode(ids[0, inputs["input_ids"].shape[1]:],
                             skip_special_tokens=True).strip()
        _save(out, res)
    _save(out, res, force=True)


def run_florence(paths: list[str], out: Path, res: dict, max_new: int) -> None:
    """Florence-2-large (Microsoft, 0.77B). The mode is set by a task token;
    for reading it is <OCR>. The model is general-purpose rather than an OCR
    model, so expectations are modest — it is valuable mainly as a small base
    for fine-tuning."""
    import torch
    from PIL import Image
    from transformers import AutoProcessor, Florence2ForConditionalGeneration
    m = FLORENCE_DIR
    dev = device()
    proc = AutoProcessor.from_pretrained(m)
    model = Florence2ForConditionalGeneration.from_pretrained(
        m, dtype=torch.float16 if dev in ("mps", "cuda") else torch.float32).to(dev).eval()
    for p in paths:
        if p in res:
            continue
        inputs = proc(text="<OCR>", images=Image.open(p).convert("RGB"),
                      return_tensors="pt").to(dev)
        with torch.no_grad():
            ids = model.generate(**inputs, max_new_tokens=max_new, do_sample=False,
                                 num_beams=3)
        txt = proc.batch_decode(ids, skip_special_tokens=True,
                                clean_up_tokenization_spaces=False)[0]
        # Florence returns the output prefixed with the task token — strip it.
        res[p] = txt.replace("<OCR>", "").strip()
        _save(out, res)
    _save(out, res, force=True)


def run_lighton(paths: list[str], out: Path, res: dict, max_new: int) -> None:
    import torch
    from peft import PeftModel
    from PIL import Image
    from transformers import LightOnOcrForConditionalGeneration, LightOnOcrProcessor
    dev = device()
    proc = LightOnOcrProcessor.from_pretrained(LIGHTON_PL)
    base = LightOnOcrForConditionalGeneration.from_pretrained(
        LIGHTON_BASE, torch_dtype=torch.bfloat16).to(dev)
    model = PeftModel.from_pretrained(base, LIGHTON_PL).to(dev).eval()
    msgs = [{"role": "user", "content": [{"type": "image"},
                                         {"type": "text", "text": LIGHTON_PROMPT}]}]
    prompt = proc.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
    for p in paths:
        if p in res:
            continue
        inputs = proc(text=[prompt], images=[[Image.open(p).convert("RGB")]],
                      return_tensors="pt", padding=True, truncation=True, max_length=4096,
                      size={"longest_edge": 1540})
        if "pixel_values" in inputs:
            inputs["pixel_values"] = inputs["pixel_values"].to(torch.bfloat16)
        inputs = {k: v.to(dev) for k, v in inputs.items()}
        with torch.inference_mode():
            ids = model.generate(**inputs, max_new_tokens=max_new, do_sample=False)
        res[p] = proc.decode(ids[0, inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        _save(out, res)
    _save(out, res, force=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", required=True, choices=ENGINES)
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--max-new", type=int, default=96)
    a = ap.parse_args()
    paths = json.loads(Path(a.input).read_text())
    out = Path(a.output)
    res = json.loads(out.read_text()) if out.exists() else {}
    if a.engine == "churro":
        run_churro(paths, out, res, a.max_new)
    elif a.engine in CHURRO_ADAPTERS:
        run_churro(paths, out, res, a.max_new, adapter=ensure_adapter(a.engine))
    elif a.engine == "lighton-pl":
        run_lighton(paths, out, res, a.max_new)
    elif a.engine == "got-ocr2":
        run_got(paths, out, res, a.max_new)
    elif a.engine == "florence2":
        run_florence(paths, out, res, a.max_new)
    else:
        run_trocr(a.engine, paths, out, res)
    _save(out, res, force=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
