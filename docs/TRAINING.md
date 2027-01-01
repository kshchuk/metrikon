# Fine-tuning HTR engines

This guide shows how to turn the lines your reviewers have corrected into a
better recognition engine. You train a small LoRA adapter on top of an open
TrOCR model, stop early using held-out lines, measure the adapter against its
base on lines it has never seen, and then register it as an engine in the
routing table.

Model weights are not part of the repository or of the backup. Base models
are downloaded from Hugging Face and Zenodo, and adapters are reproduced from
the database with the commands below. To rebuild everything you need only
**the code + `data/archive.db` + `data/lines/`** (the line crops that training
reads).

Heavy work runs on a **worker**, a machine with a GPU or Apple silicon. The
**hub** (the always-on host with the database and the review site) queues jobs
with `metrikon job add <kind>`, and the worker picks them up (see the `JOBS`
table in `metrikon/remote.py`). On a single machine you run the same commands
directly from the repository root.

## 1. Environments

| environment | Python | used for | key packages (tested versions) |
|---|---|---|---|
| `.venv` | ≥ 3.11 | main pipeline, the `metrikon` command | `uv pip install -e .` |
| `.venv-htr` | 3.11 | TrOCR, churro, LightOnOCR, fine-tuning | torch 2.14.0, torchvision 0.29.0, transformers 5.17.0, peft 0.20.0, accelerate 1.15.0, huggingface-hub 1.31.0, safetensors 0.8.0, sentencepiece 0.2.2, tokenizers 0.23.2, qwen-vl-utils 0.0.14, numpy 2.4.6, pillow 12.3.0 |
| `.venv-kraken` | 3.11 | line segmentation and Kraken recognition | kraken 7.1.1 (with its own torch) |

The HTR and Kraken environments are separate on purpose. They pin different
torch versions, and the main environment only calls them as subprocesses.
Their locations come from `[paths] venv_htr` and `[paths] venv_kraken` in
`metrikon.toml`.

```bash
uv venv .venv-htr --python 3.11
uv pip install --python .venv-htr/bin/python torch==2.14.0 torchvision==0.29.0 \
  transformers==5.17.0 peft==0.20.0 accelerate==1.15.0 huggingface-hub==1.31.0 \
  safetensors sentencepiece tokenizers qwen-vl-utils pillow numpy
uv venv .venv-kraken --python 3.11 && uv pip install --python .venv-kraken/bin/python kraken==7.1.1
```

Training uses CUDA when available, then Apple MPS, then the CPU. The CPU is
fine for trying the pipeline and too slow for real training. Training takes
roughly 2–3 times the memory of the model itself (gradients, optimiser state,
activations).

## 2. Base models

```bash
metrikon models                      # every engine, present or missing
metrikon models --download           # the manifest (metrikon/htr/models.py) + Kraken from Zenodo
metrikon models --download --repo dh-unibe/trocr-kurrent     # one repository
metrikon models --download --repo trocr-kurrent-galicia      # or an ENGINE: base + adapter
```

Repositories go to `models/hf/<owner>__<repo>/` under `[paths] models`. The
bases for fine-tuning (`BASES` in `metrikon/htr/finetune.py`) are:

| `--base` | Hugging Face repository | for |
|---|---|---|
| `trocr-pl-metrical` | `meldynamics/polish-metrical-htr-experimental` | Latin-script handwriting (Polish/Latin registers) |
| `trocr-kurrent` | `dh-unibe/trocr-kurrent` | German Kurrent |
| `trocr-ukr-rukopys` | `eldrar/cyrillic-large-handwritten-uk-rykopys` | Cyrillic cursive |
| `trocr-tridis`, `trocr-de-hand` | see `models.py` | experiments |
| `churro` | `stanford-oval/churro-3B` | possible, not recommended (§4) |

With a hub, the worker can mirror its weights there (`metrikon models
--push-to-hub`). When a weight directory is missing, it is fetched from the
hub first and from Hugging Face second.

## 3. Ground truth from the review queue

Training and evaluation use **only lines a human has verified**: the latest
decision on a transcription card in the review queue (`review_task` /
`review_decision`), skipping decisions marked *unsure*. The crops live in
`data/lines/`. Nothing is downloaded. A reviewer types the line *exactly as
written*: no modernised spelling, no expanded abbreviations, no translation.
The reviewer also picks the line's class (`latin-cursive`, `kurrent`,
`cyrillic-cursive`, `latin-print`, `fraktur`, `cyrillic-print`, `mixed`,
`none`).

### The split is structural, not random

* **training**: lines whose card *showed a machine draft* to the reviewer;
* **held-out**: lines whose card showed *no draft*.

This gives two guarantees. First, the model can never see a held-out line,
because the query excludes them rather than a convention. Second, the
held-out lines are the same "clean" lines that `metrikon bench` uses to
measure every engine (`soft_cer_clean`). A fine-tuned adapter therefore lands
in the same table as all the other engines and compares fairly with them.
The rationale is also in the header of `finetune.py`.

Evaluation blocks (`eval_set`) protect the evaluation further. The training
set drops every line from a document that contains evaluation lines, so
held-out numbers measure handwriting the model has never seen, not just
lines it has never seen.

### Producing cards

```bash
# Cards with a draft from the group's engine. --no-draft-share decides how many
# cards come WITHOUT a draft: those become your held-out yardstick.
metrikon gt --groups latin-cursive,kurrent --per-group 50 --no-draft-share 0.3

# Block cards: a dozen lines of one page in one card, which is faster to review.
metrikon blocks --groups kurrent --blocks 5

# Evaluation blocks without a draft, from documents not yet annotated.
metrikon blocks --eval-unseen latin-cursive
```

Build the yardstick first (a few dozen undrafted lines per class), then
switch to `--no-draft-share 0.0` to grow the training set. The draft engine
for each group is set with `[gt] draft_engines` in `metrikon.toml`. A better
draft makes reviewing faster, so once an adapter beats its base, use it as
the draft engine: more lines, a better adapter, faster review.

`--pseudo` adds model-made labels from the `pseudo_label` table (for example,
readings by a stronger model) to the **training** split only. They never go
into the held-out split: there, a measurement would show similarity to the
labelling model, not correctness. Treat the result as an experiment and
adopt it only if the bench on human lines says it is better.

**How much data?** In our experiments a LoRA adapter trained on one to four
hundred lines cut CER by roughly an eighth to a quarter relative to its base.
Word error rate fell much more, because whole names and dates became verbatim
far more often. Even a few dozen Kurrent lines from a handful of pages moved
the model noticeably.

## 4. Training

```bash
metrikon finetune --base trocr-pl-metrical --out trocr-pl-ft
metrikon finetune --base trocr-kurrent --group kurrent --rank 8 --epochs 60 --out trocr-kurrent-ft
metrikon finetune --base trocr-ukr-rukopys --group cyrillic --rank 8 --epochs 40 --out trocr-ukr-ft
```

`metrikon finetune` runs `metrikon/htr/finetune.py` inside `.venv-htr`, and
you can also run the script directly with the same arguments; `--patience`,
`--batch`, `--seed` and `--db` exist only there. A bare name in
`--out` puts the adapter into `models/ft/<name>/`, where it automatically
becomes engine `<name>` (§6).

| option | default | meaning |
|---|---|---|
| `--group` | `latin` | `latin`: trains on latin-cursive, latin-print, fraktur and Latin-script `mixed` lines and holds out latin-cursive. `kurrent` and `cyrillic`: that class only |
| `--epochs` | 15 | upper bound; early stopping picks the epoch |
| `--patience` | 3 | stop after this many epochs without a better held-out loss |
| `--batch` | 4 | lines per step |
| `--lr` | 1e-4 | AdamW learning rate, cosine schedule |
| `--rank` | 16 | adapter capacity |
| `--alpha` | 2 × rank | adapter strength (updates are scaled by alpha/rank) |
| `--dropout` | 0.05 | LoRA dropout |
| `--seed` | 42 | shuffling and augmentation |
| `--pseudo` | off | add `pseudo_label` rows to the training split |
| `--sweep` | off | hyper-parameter search, see below |
| `--db` | `$METRIKON_DB` or `data/archive.db` | database to read ground truth from |

The groups are kept apart on purpose. Kurrent shares the Latin alphabet but
has radically different letter forms, so a hundred Latin lines would swamp a
few dozen Kurrent lines. The Latin group, by contrast, includes print and
Fraktur: what the adapter must learn first is the *paper* of the archive
(scan resolution, lossy compression, yellowed background), and all Latin-script
classes share that. Augmentation imitates exactly these defects (loss of
resolution, stroke width, slight skew) rather than generic colour tricks.

### Early stopping

After every epoch the script computes the loss on the held-out lines
(without augmentation, in a fixed order) and prints it next to the training
loss. While both fall, the model is learning. When the held-out loss turns
up, the model has started memorising. The adapter is saved **only when the
held-out loss improves**, so the directory always holds the best epoch, not
the last one. Training stops after `--patience` epochs without improvement.
Without this, an overfitting run once overwrote its best (first) epoch with
its worst. `train_report.json` next to the adapter records the base, the
split sizes, the hyper-parameters, the best epoch and the full loss history.

The held-out loss counts tokens, but the archive lives on characters and
surnames. It guides training. The final verdict is the bench (§5).

### Hyper-parameter sweep

`--sweep` trains a small grid (ranks 4/8/16 at lr 1e-4, ranks 8/16/32 at lr
3e-5). It splits the **training** lines 80/20 for this and never looks at
the held-out lines. Tuning on the yardstick would flatter the final CER, the
same overfitting one level up. Results go to `sweep.json` next to the adapter,
and an interrupted sweep resumes. Afterwards, run a normal training with the
winning parameters.

### Recipes that worked for us

| class | command | why |
|---|---|---|
| Latin-script handwriting | `--base trocr-pl-metrical --epochs 30` | the largest pool of lines; rank 16 |
| Kurrent | `--base trocr-kurrent --group kurrent --rank 8 --epochs 60` | few lines from few hands: spare capacity goes into memorisation; the held-out loss kept falling for a long time, so give early stopping room |
| Cyrillic cursive | `--base trocr-ukr-rukopys --group cyrillic --rank 8 --epochs 40` | small pool; rank 8 once block cards grew it past ~100 lines |
| churro (3B VLM) | `--base churro …` | not recommended: it overfitted from the very first epoch, also with rank 4, alpha = rank, lr 3e-5 and dropout 0.1 |

The hub has ready-made jobs for these recipes: `finetune-latin`,
`finetune-kurrent`, `finetune-cyrillic`, `finetune-latin-pseudo` and
`sweep-*`. You can declare your own with `[remote.jobs]` in `metrikon.toml`.
Queued jobs run on a fresh snapshot of the hub's database (`METRIKON_DB`), so
they always see the latest decisions.

Timing on an Apple-silicon laptop: the Kurrent and Cyrillic bases take minutes
(20 epochs in about 8 minutes on a few hundred lines). The large Latin base
takes about half an hour per epoch. churro takes hours per epoch at batch 1.

## 5. Evaluation on held-out lines

```bash
metrikon bench --engines trocr-pl-metrical,trocr-pl-ft --variants raw
```

Always put the adapter next to its base. The only question that matters is
whether it got better than before fine-tuning, and the answer should be
readable from one table row. Results go to `data/htr/bench.json`, per line
class:

* **clean CER** (`soft_cer_clean`) is the number to compare, measured on the
  undrafted lines of §3;
* **WER**: whole words matter more than characters for genealogy;
* the number of clean lines. A handful of lines gives a pretty number you
  cannot trust, so grow the yardstick before deciding.

Look at paired results too: on how many lines the adapter beats the base and
on how many it loses. A systematic shift is worth more than a better mean.
`metrikon confidence --kind latin-cursive --engine trocr-pl-ft` also checks
whether the model's own token probabilities predict its errors.

## 6. Registering the adapter as an engine

**Locally trained adapters need no registration.** Any `models/ft/<name>/`
containing `adapter_config.json` and `train_report.json` is engine `<name>`,
and its base is read from the report. `metrikon models` shows whether it is
present. The conventional names `trocr-pl-ft`, `trocr-kurrent-ft` and
`trocr-ukr-ft` resolve even before training: they report *missing*, and the
card builder falls back to their base.

**Adapters from elsewhere** go into `[htr.adapters]` in `metrikon.toml`:

```toml
[htr.adapters.kurrent-from-colleague]
repo = "example-org/trocr-kurrent-lora"     # Hugging Face repo, fetched on first use
base = "trocr-kurrent"

[htr.adapters.latin-v2]
path = "/srv/adapters/latin-v2"             # any directory with a PEFT adapter
# base omitted: read from train_report.json or adapter_config.json
```

**Public pretrained adapters** are built in as optional engines. They were
fine-tuned on 19th–20th-century parish registers from Galicia and are worth
trying on similar material, or as a starting point:

| engine | Hugging Face repository | base | license |
|---|---|---|---|
| `trocr-pl-galicia` | `slawa188/trocr-polish-latin-cursive-galicia-lora` | `trocr-pl-metrical` | Apache-2.0 |
| `trocr-kurrent-galicia` | `slawa188/trocr-kurrent-galicia-lora` | `trocr-kurrent` | MIT |
| `trocr-ukr-galicia` | `slawa188/trocr-ukrainian-cursive-galicia-lora` | `trocr-ukr-rukopys` | Apache-2.0 |

```bash
metrikon models --download --repo trocr-kurrent-galicia
metrikon bench --engines trocr-kurrent,trocr-kurrent-galicia --variants raw
```

**Switching the route.** In `config/router.toml` (start from
`config/router.example.toml`) set the engine for the class and keep the old
one with its numbers as documentation:

```toml
[by_kind.kurrent]
engine = "trocr-kurrent-ft"
clean_cer = 0.37               # from your bench
previous_engine = "trocr-kurrent"
previous_clean_cer = 0.42
```

Then re-read the class:

```bash
metrikon htr --redo --kinds kurrent      # or the hub job htr-redo-hand
metrikon htr --second --kinds kurrent    # refresh the second hypothesis and agreement
```

`--redo` never overwrites human or curated text. Engine caches carry a
fingerprint of the adapter file, so a retrained adapter is never served
another version's cached text under the same name. For `[second_pass]`,
choose an engine from a *different* family than the new primary: a second
opinion only helps when the engines make different mistakes.

Before you **publish** an adapter, remember that it is derived from your
archive's images and transcriptions. Check that the archive's terms allow
publishing derived weights, and respect the base model's license.

## 7. Rebuilding from scratch

1. Clone the repository and restore `data/` from the backup (at least
   `archive.db` and `lines/`).
2. Create the environments (§1) and run `metrikon models --download` (§2).
3. Train the adapters you use with the commands in §4 (or the hub jobs).
4. Run `metrikon bench` and compare the numbers with the notes in
   `config/router.toml`. Split sizes depend on how many lines were reviewed
   when you train, so CER will not match to the third decimal. That is
   expected: more reviewed lines should give a better model.
