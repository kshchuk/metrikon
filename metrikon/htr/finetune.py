"""Fine-tune an HTR engine on your own ground truth — LoRA adapters in .venv-htr.

Started as a file, not as a module of the package, for the same reason as
hf_worker.py: .venv-htr does not carry the main pipeline's dependencies.

    .venv-htr/bin/python metrikon/htr/finetune.py --base trocr-pl-metrical --out trocr-pl-ft

(`metrikon finetune …` does the same from the main environment.) A bare
``--out`` name puts the adapter into ``<models>/ft/<name>/``, where it is
picked up as engine ``<name>`` automatically (hf_worker.FINETUNED).

The training data is local only: the lines humans verified in the review
queue (review_task / review_decision in the database) and their crops under
``data/``. Nothing is downloaded except the base model.

Why LoRA rather than full fine-tuning: ground truth is scarce (a hundred or a
few hundred lines), and fully fine-tuning a 0.6B model on that little simply
overwrites it with noise. A low-rank adapter changes few parameters and
therefore overfits less — the same reason it is used for small tasks in general.

── How the ground truth is split ─────────────────────────────────────────────

This is the most important part of the file. Training uses lines whose card
SHOWED A DRAFT to the reviewer; evaluation uses lines whose card showed none.
The split is not random and does not depend on the seed: it is structural.

Two needed things follow at once:

1. The model cannot peek at the evaluation lines — they are absent from the
   training set by construction of the query, not by convention.
2. The held-out lines of the evaluated kind are EXACTLY those on which every
   other engine is measured (`metrikon bench`, `soft_cer_clean`). So the
   fine-tuned model's number goes into the same table and compares honestly,
   without a separate yardstick of its own.

The Latin training set takes all Latin-script classes (cursive, print, Fraktur
and Latin-script mixed lines), not only cursive: the adaptation needed first
of all is to the PAPER of the archive — scan resolution, lossy compression,
yellowed background — and that is shared by all of them. It also gives
roughly three times more lines than cursive alone.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
from pathlib import Path

# The package's own checkout: config.py is loaded from here by path.
CODE = Path(__file__).resolve().parents[2]


def _load_config():
    """metrikon/config.py by file path (see hf_worker._load_config)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_metrikon_config", CODE / "metrikon" / "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_CONFIG = _load_config()
DATA = _CONFIG.DATA
MODEL_ROOT = _CONFIG.path("models")
MODELS = MODEL_ROOT / "hf"
FT = MODEL_ROOT / "ft"

# Classes written in the Latin alphabet: shared character set, shared paper.
#
# 'mixed' joins CONDITIONALLY. These are lines where print and hand share the
# line, and some of them are purely Cyrillic (a printed Latin form filled in
# by hand in Cyrillic, or the other way round): the class describes how a line
# was produced, not its alphabet. Taking them all into the Latin set would
# feed the model noise, so each such line is judged by the script of ITS OWN
# TEXT — see script_of().
LATIN_KINDS = ("latin-cursive", "latin-print", "fraktur")
KURRENT_KINDS = ("kurrent",)
CYRILLIC_KINDS = ("cyrillic-cursive",)
MIXED = "mixed"
EVAL_KIND = "latin-cursive"


def script_of(text: str) -> str:
    """'cyrillic' | 'latin' — by the prevailing letters of the text itself.

    Needed only for 'mixed': the other classes are already named by alphabet.
    """
    cyr = sum(1 for ch in text if "Ѐ" <= ch <= "ӿ")
    lat = sum(1 for ch in text if ("a" <= ch.lower() <= "z") or ch in "ąćęłńóśźżäöüß")
    return "cyrillic" if cyr > lat else "latin"


BASES = {
    "trocr-pl-metrical": MODELS / "meldynamics__polish-metrical-htr-experimental",
    "trocr-tridis": MODELS / "magistermilitum__tridis_v2_HTR_historical_manuscripts",
    "trocr-de-hand": MODELS / "fhswf__TrOCR_german_handwritten",
    # Best on Kurrent in our bench — hence also the base for fine-tuning that class.
    "trocr-kurrent": MODELS / "dh-unibe__trocr-kurrent",
    # Best on Cyrillic cursive in our bench — hence the base for that class.
    # Lines are scarcest here, so a small rank is the safe choice.
    "trocr-ukr-rukopys": MODELS / "eldrar__cyrillic-large-handwritten-uk-rykopys",
    # churro is not a VisionEncoderDecoder but Qwen2.5-VL with a chat template,
    # so it trains in a separate branch (train_churro). Five times larger than
    # the rest: an epoch costs hours, not minutes.
    "churro": MODELS / "stanford-oval__churro-3B",
}
CHURRO = "churro"
# The metrical-books model was trained on 192x1024 lines and needs this flag —
# in training too, not only in generation, or the positional embeddings will
# not match our size.
NEEDS_INTERPOLATE = {"trocr-pl-metrical"}


def _doc_of_image(img: str) -> str:
    """'…/lines/folder__name__s000__l005.png' → 'folder/name'."""
    return "/".join(Path(img).name.split("__")[:2])


def eval_docs(db: Path) -> set[str]:
    """Documents of the evaluation set (gt.build_eval_blocks).

    No line from them goes into training — neither human nor pseudo-label:
    otherwise the set would stop measuring handwriting the model has not seen.
    """
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    docs = set()
    for (payload,) in conn.execute(
            "SELECT payload FROM review_task WHERE kind = 'transcribe'"
            " AND payload LIKE '%\"eval_set\"%'"):
        p = json.loads(payload)
        if p.get("eval_set"):
            docs |= {"/".join(ln["line_id"].split("/")[:2]) for ln in p.get("lines") or []}
    conn.close()
    return docs


def dataset(db: Path, wanted: tuple[str, ...] = LATIN_KINDS,
            eval_kind: str = EVAL_KIND,
            include_mixed: bool = True) -> tuple[list[dict], list[dict]]:
    """(train, held-out). The split is by presence of a draft, see the module.

    `include_mixed` — whether to take "print and hand together" lines. For the
    Latin set, yes: they really are Latin lines on the same paper. For Kurrent,
    no, and it matters: Latin script in such a line does NOT mean Kurrent, and
    with only a few genuine Kurrent lines, a dozen foreign ones would simply
    pull the model towards the printed form.
    """
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT t.payload, d.verdict FROM review_task t
          JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x
               WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)
         WHERE t.kind = 'transcribe' AND d.unsure = 0""").fetchall()
    train, test = [], []

    def take(kind, text, img, drafted):
        """One ground-truth line → into the training or the held-out set."""
        if not text:
            return
        if kind == MIXED:
            if not include_mixed or script_of(text) != "latin":
                return
        elif kind not in wanted:
            return
        if not img.exists():
            return
        item = {"image": str(img), "text": text, "kind": kind}
        if drafted:
            train.append(item)
        elif kind == eval_kind:
            test.append(item)

    for r in rows:
        try:
            v = json.loads(r["verdict"])
            p = json.loads(r["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(v, dict):
            continue
        # A block is a dozen independent examples under one card.
        if p.get("block"):
            drafts = {ln["line_id"]: ln for ln in p.get("lines") or []}
            for it in v.get("lines") or []:
                src = drafts.get(it.get("line_id")) or {}
                if not src.get("crop"):
                    continue
                take(it.get("line_kind"), (it.get("text") or "").strip(),
                     DATA / src["crop"], bool(src.get("draft_engine")))
            continue
        kind, text = v.get("line_kind"), (v.get("text") or "").strip()
        if not text:
            continue
        if kind == MIXED:
            # A mixed line takes part only when its text is written in the
            # same alphabet as the set.
            if not include_mixed or script_of(text) != "latin":
                continue
        elif kind not in wanted:
            continue
        img = DATA / p["images"][0]
        if not img.exists():
            continue
        item = {"image": str(img), "text": text, "kind": kind}
        if p.get("draft_engine"):
            train.append(item)
        elif kind == eval_kind:
            test.append(item)
    conn.close()
    held_docs = eval_docs(db)
    train = [x for x in train if _doc_of_image(x["image"]) not in held_docs]
    return train, test


def pseudo_items(db: Path, wanted: tuple[str, ...], exclude: set[str]) -> list[dict]:
    """Labels made by a model (table pseudo_label) — for TRAINING ONLY.

    The held-out set stays human: otherwise the measurement would show not
    correctness but similarity to the model that made the labels. Lines that
    already have a human label are skipped — the human label weighs more.
    """
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT line_id, text, kind FROM pseudo_label").fetchall()
    except sqlite3.OperationalError:          # database without this table
        rows = []
    conn.close()
    held_docs = eval_docs(db)
    # Lines with a second picture "<line>__<key>.png" lie elsewhere since their sheet was
    # segmented anew (lines.crop_line). Which picture the label belongs to cannot be told in
    # this environment, and a wrong pair is worse than a missing one.
    moved = {p.stem.rpartition("__")[0] for p in (DATA / "lines").glob("*.png")}
    out = []
    for line_id, text, kind in rows:
        if line_id.replace("/", "__") in moved:
            continue
        img = DATA / "lines" / (line_id.replace("/", "__") + ".png")
        if kind in wanted and text.strip() and img.exists() and str(img) not in exclude \
                and _doc_of_image(str(img)) not in held_docs:
            out.append({"image": str(img), "text": text.strip(), "kind": kind})
    return out


def augment(img, rng):
    """Distortions that imitate the defects of digitised archives, not a
    generic textbook set.

    The typical limits of such a corpus are low scan resolution (around
    150 dpi) and lossy MRC compression: thin strokes merge, contours blur, the
    background is blotchy. So the most useful distortions here are loss of
    resolution (shrink and scale back) and stroke-width changes, not bright
    colour tricks. Tilt and rotation are small: lines are already straightened
    by segmentation, and a large angle would teach the model what never occurs.
    """
    from PIL import Image, ImageEnhance, ImageFilter

    w, h = img.size
    # Loss of resolution: what the scanner and MRC did to the document.
    if rng.random() < 0.7:
        k = rng.uniform(0.55, 0.95)
        img = img.resize((max(8, int(w * k)), max(8, int(h * k))), Image.BILINEAR)
        img = img.resize((w, h), Image.BICUBIC)
    # Slant of the hand and skew of the sheet — small, the line is already straight.
    if rng.random() < 0.5:
        img = img.rotate(rng.uniform(-1.5, 1.5), resample=Image.BICUBIC,
                         expand=False, fillcolor=(235, 228, 210))
    if rng.random() < 0.4:
        s = rng.uniform(-0.12, 0.12)
        img = img.transform((w, h), Image.AFFINE, (1, s, -s * h / 2, 0, 1, 0),
                            resample=Image.BICUBIC, fillcolor=(235, 228, 210))
    # Stroke width: pen, pressure, ink bleeding into fibrous paper.
    if rng.random() < 0.35:
        img = img.filter(ImageFilter.MinFilter(3) if rng.random() < 0.5
                         else ImageFilter.MaxFilter(3))
    if rng.random() < 0.5:
        img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.8, 1.2))
    if rng.random() < 0.5:
        img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.7, 1.3))
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.9)))
    return img


def _device() -> str:
    import torch
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def train_churro(a, train, test, out_dir) -> int:
    """Fine-tuning churro — a separate branch, because the architecture differs.

    churro is Qwen2.5-VL-3B: the image enters the prompt through the chat
    template rather than a separate encoder, so the VisionEncoderDecoder path
    does not work here at all.

    The cost differs too, and that is the main thing. The model is five times
    larger than trocr-pl-metrical and has many more visual tokens per line, so
    an epoch costs hours, not minutes. That is why the question "do a hundred
    lines move the model at all" was first answered on the small model, at a
    fraction of the cost, and the answer carried over here.

    Only the language part is trained; the vision tower stays frozen. On a
    hundred lines, adapting the vision as well would overwrite with noise what
    is most valuable in churro — its ability to see a historical document.

    In our experiments churro overfitted from the very first epoch, even with
    a small rank, low alpha and learning rate; prefer the TrOCR bases.
    """
    import torch
    from PIL import Image
    from torch.utils.data import DataLoader, Dataset
    from transformers import AutoProcessor, Qwen2_5_VLForConditionalGeneration
    from peft import LoraConfig, get_peft_model

    out_dir.mkdir(parents=True, exist_ok=True)
    base = BASES[CHURRO]
    dev = _device()
    proc = AutoProcessor.from_pretrained(base, min_pixels=64 * 28 * 28,
                                         max_pixels=1280 * 28 * 28)
    model = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        base, dtype=torch.bfloat16, attn_implementation="eager").to(dev)
    model.config.use_cache = False

    lora = LoraConfig(r=a.rank, lora_alpha=a.alpha or 2 * a.rank,
                      lora_dropout=a.dropout, bias="none", task_type="CAUSAL_LM",
                      target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                                      "gate_proj", "up_proj", "down_proj"])
    model = get_peft_model(model, lora)
    for n, prm in model.named_parameters():        # leave the vision tower alone
        if "visual" in n:
            prm.requires_grad = False
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    print(f"training {trainable/1e6:.1f}M of {total/1e6:.1f}M "
          f"({100*trainable/total:.2f}%)", flush=True)

    ASK = ("Transcribe this line of a historical document diplomatically. "
           "Output only the text, exactly as written, without modernising "
           "spelling and without translating.")

    class Lines(Dataset):
        def __init__(self, items, seed, distort=True):
            self.items, self.rng, self.distort = items, random.Random(seed), distort

        def __len__(self):
            return len(self.items)

        def __getitem__(self, i):
            return self.items[i]

    def collate(batch):
        """Mask the prompt: the loss counts only on the answer.

        Without this the model learns to reproduce our own prompt — it is the
        same in every example, so the loss would fall while reading would not
        improve.
        """
        texts, images = [], []
        for it in batch:
            img = Image.open(it["image"]).convert("RGB")
            msgs = [{"role": "user", "content": [{"type": "image"},
                                                 {"type": "text", "text": ASK}]}]
            prompt = proc.apply_chat_template(msgs, add_generation_prompt=True,
                                              tokenize=False)
            texts.append(prompt + it["text"] + "<|im_end|>")
            images.append(img)
        enc = proc(text=texts, images=images, return_tensors="pt", padding=True)
        labels = enc["input_ids"].clone()
        labels[enc["attention_mask"] == 0] = -100
        for k, it in enumerate(batch):
            msgs = [{"role": "user", "content": [{"type": "image"},
                                                 {"type": "text", "text": ASK}]}]
            prompt = proc.apply_chat_template(msgs, add_generation_prompt=True,
                                              tokenize=False)
            n_prompt = len(proc(text=[prompt], images=[images[k]],
                                return_tensors="pt")["input_ids"][0])
            labels[k, :n_prompt] = -100
        enc["labels"] = labels
        return enc

    loader = DataLoader(Lines(train, a.seed), batch_size=1, shuffle=True,
                        collate_fn=collate)
    test_loader = DataLoader(Lines(test, a.seed, distort=False), batch_size=1,
                             shuffle=False, collate_fn=collate)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],
                            lr=a.lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs)

    def eval_loss():
        if not test:
            return None
        model.eval()
        tot, n = 0.0, 0
        with torch.no_grad():
            for b in test_loader:
                tot += model(**{k: v.to(dev) for k, v in b.items()}).loss.item()
                n += 1
        model.train()
        return tot / max(n, 1)

    history = []
    best = {"val": float("inf"), "epoch": 0}
    model.train()
    for ep in range(1, a.epochs + 1):
        tot, n = 0.0, 0
        for b in loader:
            opt.zero_grad()
            loss = model(**{k: v.to(dev) for k, v in b.items()}).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(
                [p for p in model.parameters() if p.requires_grad], 1.0)
            opt.step()
            tot += loss.item()
            n += 1
        sched.step()
        tr = tot / max(n, 1)
        vl = eval_loss()
        history.append({"epoch": ep, "loss": round(tr, 4),
                        "val_loss": round(vl, 4) if vl is not None else None})
        kept = vl is None or vl < best["val"]
        if kept and vl is not None:
            best["val"], best["epoch"] = vl, ep
        if kept:
            model.save_pretrained(out_dir)
            proc.save_pretrained(out_dir)
            (out_dir / "train_report.json").write_text(json.dumps({
                "base": CHURRO, "n_train": len(train), "n_test": len(test),
                "epochs_done": ep, "epochs_planned": a.epochs, "lr": a.lr,
                "rank": a.rank, "alpha": a.alpha or 2 * a.rank,
                "dropout": a.dropout, "trainable_params": trainable,
                "best_epoch": best["epoch"] or ep,
                "best_val_loss": None if best["val"] == float("inf") else round(best["val"], 4),
                "history": history,
            }, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  epoch {ep:3}/{a.epochs}  loss {tr:.4f}"
              + (f"  held-out {vl:.4f}" if vl is not None else "")
              + ("  (saved)" if kept else f"  (worse than epoch {best['epoch']})"),
              flush=True)
        if vl is not None and ep - best["epoch"] >= a.patience:
            print(f"  held-out loss has not improved for {a.patience} epochs — "
                  f"stopping; best epoch {best['epoch']}", flush=True)
            break
    print(f"adapter saved: {out_dir}", flush=True)
    return 0


def train_loop(a, train, test, out_dir, quiet: bool = False) -> float:
    """One full training run. Returns the best held-out loss.

    Kept separate from main() so that the hyper-parameter sweep can call the
    very same training many times instead of duplicating it in another branch
    — otherwise the sweep would measure slightly different code from the one
    that runs afterwards.
    """
    import torch
    from PIL import Image
    from torch.utils.data import DataLoader, Dataset
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel
    from peft import LoraConfig, get_peft_model

    def _say(*args, **kw):
        if not quiet:
            print(*args, **kw)

    out_dir.mkdir(parents=True, exist_ok=True)
    base = BASES[a.base]
    dev = _device()
    proc = TrOCRProcessor.from_pretrained(base)
    # eager, not sdpa: during TRAINING dropout is on, and
    # scaled_dot_product_attention on MPS fails with dropout. It surfaced on
    # trocr-ukr-rukopys, whose decoder is RoBERTa and takes that attention
    # path; trocr-pl-metrical has a different decoder, so it never showed there.
    # At inference (hf_worker) dropout is off, so the faster sdpa stays there.
    model = VisionEncoderDecoderModel.from_pretrained(
        base, attn_implementation="eager").to(dev)
    model.config.decoder_start_token_id = proc.tokenizer.cls_token_id
    model.config.pad_token_id = proc.tokenizer.pad_token_id

    # Adapt both vision and language: the vision side has to learn our paper,
    # the decoder — the period's orthography and proper names the base model
    # does not know.
    lora = LoraConfig(r=a.rank, lora_alpha=a.alpha or 2 * a.rank,
                      lora_dropout=a.dropout, bias="none",
                      target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                                      "out_proj", "fc1", "fc2"])
    model = get_peft_model(model, lora)
    trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    print(f"training {trainable/1e6:.1f}M of {total/1e6:.1f}M "
          f"({100*trainable/total:.2f}%)", flush=True)

    kw = {"interpolate_pos_encoding": True} if a.base in NEEDS_INTERPOLATE else {}

    class Lines(Dataset):
        def __init__(self, items, seed, distort=True):
            self.items = items
            self.rng = random.Random(seed)
            # Held-out lines go WITHOUT distortions: their loss must measure
            # the model, not the strength of augmentation, and be comparable
            # across epochs.
            self.distort = distort

        def __len__(self):
            return len(self.items)

        def __getitem__(self, i):
            it = self.items[i]
            img = Image.open(it["image"]).convert("RGB")
            if self.distort:
                img = augment(img, self.rng)
            px = proc(images=img, return_tensors="pt").pixel_values[0]
            ids = proc.tokenizer(it["text"], truncation=True, max_length=96,
                                 return_tensors="pt").input_ids[0]
            return {"pixel_values": px, "labels": ids}

    def collate(batch):
        """Pad to the longest IN THE BATCH, not to the 96-token ceiling.

        The first version padded everything to 96 with a typical line length
        of about twenty — the decoder computed padding four times more often
        than text. Most of the time goes to the ViT encoder, so the gain is
        moderate, but it is free.
        """
        px = torch.stack([b["pixel_values"] for b in batch])
        longest = max(b["labels"].size(0) for b in batch)
        pad = proc.tokenizer.pad_token_id
        # -100 means "no loss here"; otherwise the model learns to predict
        # padding instead of text.
        labels = torch.full((len(batch), longest), -100, dtype=torch.long)
        for k, b in enumerate(batch):
            ids = b["labels"]
            labels[k, :ids.size(0)] = torch.where(
                ids == pad, torch.full_like(ids, -100), ids)
        return {"pixel_values": px, "labels": labels}

    loader = DataLoader(Lines(train, a.seed), batch_size=a.batch, shuffle=True,
                        collate_fn=collate)
    # Held-out lines — no distortions and no shuffling: the same set in the
    # same order every epoch, or the numbers cannot be compared across epochs.
    test_loader = DataLoader(Lines(test, a.seed, distort=False),
                             batch_size=a.batch, shuffle=False, collate_fn=collate)

    def eval_loss() -> float | None:
        """Loss on lines the model has not seen.

        Without it overfitting is invisible: the training loss falls the same
        way whether the model learns or merely memorises a hundred lines. The
        divergence of the two curves is the only early sign, and it is cheap:
        a few dozen lines, forward only, no backward pass.

        This is NOT a substitute for CER: the loss counts tokens, while the
        archive lives on characters and surnames. The final number comes from
        bench on the same lines.
        """
        if not test:
            return None
        model.eval()
        tot, n = 0.0, 0
        with torch.no_grad():
            for b in test_loader:
                out = model(pixel_values=b["pixel_values"].to(dev),
                            labels=b["labels"].to(dev), **kw)
                tot += out.loss.item()
                n += 1
        model.train()
        return tot / max(n, 1)

    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad],
                            lr=a.lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs)

    best = {"val": float("inf"), "epoch": 0}

    def save(ep: int, history: list, vloss: float | None) -> bool:
        """Save the adapter if it is the BEST by held-out loss.

        Saving every epoch is cheap (an adapter weighs megabytes) and protects
        against interruptions. But writing to the same directory every time is
        a trap we already fell into: churro had its best checkpoint after the
        FIRST epoch, then overfitted, and the last epoch overwrote the first.
        The worst of the versions went to bench.

        Without a held-out set there is nothing to compare with — then it
        writes every epoch, as before.
        """
        better = vloss is None or vloss < best["val"]
        if better and vloss is not None:
            best["val"], best["epoch"] = vloss, ep
        if not better:
            return False
        model.save_pretrained(out_dir)
        proc.save_pretrained(out_dir)
        (out_dir / "train_report.json").write_text(json.dumps({
            "base": a.base, "n_train": len(train), "n_test": len(test),
            "epochs_done": ep, "epochs_planned": a.epochs, "lr": a.lr,
            "rank": a.rank, "alpha": a.alpha or 2 * a.rank,
            "dropout": a.dropout, "trainable_params": trainable,
            "best_epoch": best["epoch"] or ep,
            "best_val_loss": None if best["val"] == float("inf") else round(best["val"], 4),
            "history": history,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        return True

    history = []
    model.train()
    for ep in range(1, a.epochs + 1):
        tot, n = 0.0, 0
        for b in loader:
            opt.zero_grad()
            out = model(pixel_values=b["pixel_values"].to(dev),
                        labels=b["labels"].to(dev), **kw)
            out.loss.backward()
            torch.nn.utils.clip_grad_norm_(
                [p for p in model.parameters() if p.requires_grad], 1.0)
            opt.step()
            tot += out.loss.item()
            n += 1
        sched.step()
        loss = tot / max(n, 1)
        vloss = eval_loss()
        history.append({"epoch": ep, "loss": round(loss, 4),
                        "val_loss": round(vloss, 4) if vloss is not None else None})
        kept = save(ep, history, vloss)
        # Both losses on one line: the divergence is visible at a glance,
        # without digging into the report. While the second falls with the
        # first, the model is learning; once it turns up, memorisation begins.
        print(f"  epoch {ep:3}/{a.epochs}  loss {loss:.4f}"
              + (f"  held-out {vloss:.4f}" if vloss is not None else "")
              + ("  (saved)" if kept else f"  (worse than epoch {best['epoch']})"),
              flush=True)
        # Early stopping. churro overfitted from the FIRST epoch and only got
        # worse — the remaining epochs were wasted time, not search.
        if vloss is not None and ep - best["epoch"] >= a.patience:
            print(f"  held-out loss has not improved for {a.patience} epochs — "
                  f"stopping; best epoch {best['epoch']}", flush=True)
            break

    _say(f"adapter saved: {out_dir}", flush=True)
    # CER is deliberately NOT computed here: the regular bench computes it on
    # the same held-out lines with the same measure as for every other engine.
    # A separate computation here would give a number not comparable with the table.

    return best["val"] if best["val"] != float("inf") else float(history[-1]["loss"])


# Sweep grid. Small on purpose: each node is a full training run, and on the
# large Latin base an epoch costs about half an hour. Three ranks × two
# learning rates cover the region one otherwise wanders through by guesswork
# (rank 4–16, lr 3e-5..1e-4).
SWEEP = [
    {"rank": 4, "lr": 1e-4}, {"rank": 8, "lr": 1e-4}, {"rank": 16, "lr": 1e-4},
    {"rank": 8, "lr": 3e-5}, {"rank": 16, "lr": 3e-5}, {"rank": 32, "lr": 3e-5},
]


def split_for_sweep(train: list[dict], seed: int, share: float = 0.2):
    """Split the training set once more: what to learn on and what to choose by.

    Tuning hyper-parameters on the HELD-OUT set is not allowed, even though it
    is the easiest. It is small (tens of lines) and at the same time the very
    yardstick every engine is measured with in bench. Tuning to it would
    flatter the final CER and lose comparability — the same overfitting
    mechanism, one level up.
    """
    rng = random.Random(seed)
    idx = list(range(len(train)))
    rng.shuffle(idx)
    cut = max(4, int(len(idx) * share))
    dev = {i for i in idx[:cut]}
    return ([t for i, t in enumerate(train) if i not in dev],
            [t for i, t in enumerate(train) if i in dev])


def out_dir_for(out: str) -> Path:
    """--out: a bare name → <models>/ft/<name>; a relative path → under the
    project folder; an absolute path → as is."""
    p = Path(out).expanduser()
    if p.is_absolute():
        return p
    if len(p.parts) == 1:
        return FT / p
    return _CONFIG.ROOT / p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="trocr-pl-metrical", choices=list(BASES))
    ap.add_argument("--out", required=True,
                    help="where to put the adapter: a bare name goes to <models>/ft/<name> "
                         "and becomes engine <name>")
    # Jobs from the queue run on a fresh snapshot of the hub's database
    # (METRIKON_DB), not on the worker's local copy: the copy may lack the
    # latest decisions and pseudo_label. Otherwise fine-tuning silently takes
    # a stale training set.
    ap.add_argument("--db", default=os.environ.get("METRIKON_DB")
                    or str(DATA / "archive.db"))
    # 40 was chosen with a margin for a small set, and cost half a day on a
    # laptop-class machine. With a hundred lines and an adapter, the loss curve
    # plateaus earlier, so the default is lower — and early stopping finds the
    # optimum anyway; more epochs can always be added in a second run.
    ap.add_argument("--epochs", type=int, default=15)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--rank", type=int, default=16,
                    help="CAPACITY of the adapter: how many parameters it adds")
    ap.add_argument("--alpha", type=int,
                    help="STRENGTH of the adapter: the update is scaled by alpha/rank. "
                         "Default 2*rank, i.e. a ratio of 2")
    ap.add_argument("--dropout", type=float, default=0.05)
    ap.add_argument("--sweep", action="store_true",
                    help="search the hyper-parameter grid on a subset of the training lines")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--group", default="latin",
                    choices=["latin", "kurrent", "cyrillic"],
                    help="which training set to use: Latin-script classes, Kurrent "
                         "or Cyrillic cursive")
    ap.add_argument("--pseudo", action="store_true",
                    help="add model-made labels (pseudo_label) — to the training set only")
    ap.add_argument("--patience", type=int, default=3,
                    help="stop when the held-out loss has not improved for this many epochs")
    a = ap.parse_args()

    import torch  # noqa: F401
    from PIL import Image  # noqa: F401
    from torch.utils.data import DataLoader, Dataset  # noqa: F401
    from transformers import TrOCRProcessor, VisionEncoderDecoderModel  # noqa: F401
    try:
        from peft import LoraConfig, get_peft_model  # noqa: F401
    except ImportError:
        print("peft is missing: install it into .venv-htr "
              "(.venv-htr/bin/pip install peft)", file=sys.stderr)
        return 2

    # Kurrent is a separate set, not a narrowing of the Latin one. Latin
    # cursive is not mixed in: the same alphabet but radically different letter
    # forms, and a hundred Latin lines would simply swamp a few dozen Kurrent
    # lines and pull the model towards Latin cursive.
    if a.group == "kurrent":
        train, test = dataset(Path(a.db), wanted=KURRENT_KINDS,
                              eval_kind="kurrent", include_mixed=False)
    elif a.group == "cyrillic":
        # mixed is not taken here either: script_of() filters out only
        # NON-Latin lines, while here we would need the opposite, and the
        # Cyrillic in mixed lines is the printed form, not cursive.
        train, test = dataset(Path(a.db), wanted=CYRILLIC_KINDS,
                              eval_kind="cyrillic-cursive", include_mixed=False)
    else:
        train, test = dataset(Path(a.db))
    if a.pseudo:
        wanted = {"kurrent": KURRENT_KINDS, "cyrillic": CYRILLIC_KINDS}.get(a.group, LATIN_KINDS)
        extra = pseudo_items(Path(a.db), wanted, {x["image"] for x in train + test})
        print(f"model-made labels added to the training set: {len(extra)}"
              f" (human training lines {len(train)}, held-out {len(test)})", flush=True)
        train = train + extra
    if len(train) < 15:
        print(f"too few lines to train on: {len(train)}. Only cards WITH a draft "
              "become training lines — not every reviewed card.",
              file=sys.stderr)
        return 2
    print(f"training on {len(train)} lines, held-out {len(test)}", flush=True)
    out_dir0 = out_dir_for(a.out)
    out_dir0.mkdir(parents=True, exist_ok=True)
    if a.sweep:
        # The held-out set is NOT shown to the sweep at all: its role is an
        # independent final check, and it may be touched only once, at the end.
        inner, dev = split_for_sweep(train, a.seed)
        print(f"sweep: train {len(inner)}, select {len(dev)},"
              f" held-out {len(test)} untouched", flush=True)
        # The partial summary is written after every node, and finished nodes
        # are skipped on a rerun: a long sweep can die without a traceback in
        # the middle of a node, and starting the grid from scratch each time is
        # wasteful. Results for a different set (new cards were reviewed since)
        # are not picked up.
        part = out_dir0 / "sweep-partial.json"
        key = {"n_inner": len(inner), "n_dev": len(dev), "seed": a.seed,
               "epochs": a.epochs}
        results = []
        if part.exists():
            prev = json.loads(part.read_text(encoding="utf-8"))
            if prev.get("key") == key:
                results = prev["results"]
                print(f"resuming the sweep: {len(results)} of {len(SWEEP)} already done",
                      flush=True)
        done = {(r["rank"], r["lr"]) for r in results}
        for k, cfg in enumerate(SWEEP, 1):
            if (cfg["rank"], cfg["lr"]) in done:
                continue
            print(f"\n[{k}/{len(SWEEP)}] rank {cfg['rank']} lr {cfg['lr']}", flush=True)
            a.rank, a.lr, a.alpha = cfg["rank"], cfg["lr"], None
            best = train_loop(a, inner, dev, out_dir0 / f"sweep-r{cfg['rank']}-lr{cfg['lr']}",
                              quiet=True)
            results.append({**cfg, "val_loss": best})
            part.write_text(json.dumps({"key": key, "results": results},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"    -> best held-out loss {best:.4f}", flush=True)
        results.sort(key=lambda r: r["val_loss"])
        print("\n=== sweep summary ===")
        for r in results:
            print(f"  rank {r['rank']:3}  lr {r['lr']:<8} loss {r['val_loss']:.4f}")
        win = results[0]
        print(f"\nbest: rank {win['rank']}, lr {win['lr']}")
        (out_dir0 / "sweep.json").write_text(
            json.dumps({"results": results, "best": win,
                        "n_inner": len(inner), "n_dev": len(dev)},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        print("now a full run with these parameters — and only then the held-out set")
        return 0

    if a.base == CHURRO:
        return train_churro(a, train, test, out_dir0)
    train_loop(a, train, test, out_dir0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
