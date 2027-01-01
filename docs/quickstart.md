# Quick start

This walks through a whole round on a tiny **fictitious** archive that the
repository generates for you, so no real scans are needed. It takes about two
minutes and exercises adding scans, stitching multi-pass scans, form
clustering, classification and the review site.

## Install

```bash
pip install "metrikon[all] @ git+https://github.com/kshchuk/metrikon"
```

From a checkout, for development:

```bash
git clone https://github.com/kshchuk/metrikon && cd metrikon
uv venv --python 3.11 && uv pip install -e '.[all,dev]'
```

## 1. Create a project

A project is one archive: a folder with its configuration, its routing table
and its `data/` (scans, crops, the database and exports, never committed).

```bash
metrikon init demo --name "Demo parish" --languages pl,la,de,uk
cd demo
```

```text
project: /home/you/demo
  created /home/you/demo/metrikon.toml
  created /home/you/demo/config/router.toml
  created /home/you/demo/.gitignore
  created /home/you/demo/data/archive.db
```

Every later command finds the project by looking for `metrikon.toml` in the
current folder and the folders above it. From elsewhere, use
`metrikon -C ~/demo status`.

## 2. Add scans

```bash
python <checkout>/examples/make_synthetic_archive.py --out synthetic.zip
metrikon add synthetic.zip
```

```text
documents added: 4
pages:            5
```

`add` takes folders, zips (also nested, also with legacy CP866/CP437 file
names), PDFs and images. A document is identified by the hash of its content,
so adding the same thing again, renamed or packed differently, changes
nothing:

```bash
metrikon add synthetic.zip
```

```text
documents added: 0
pages:            0
already present:  4 (same content; nothing changed)
```

Images in one folder form one document (one page per image, in natural
order: `frame2` before `frame10`); `--images per-file` makes every image a
document of its own. `--dry-run` shows what would be added.

## 3. See what is next

```bash
metrikon status
```

```text
project   /home/you/demo  (Demo parish)
scans     4 documents, 5 pages, 5 sheets

  apply         up to date
  stitch        1 documents to do
  assemble      up to date
  dedup         up to date
  templates     5 sheets to do
  classify      5 sheets to do
  segment       5 sheets to do  - needs Kraken (...)
  htr           up to date
  ...
review    0 open cards
next      metrikon run   (first due: metrikon stitch --new)
```

## 4. Run the pipeline

```bash
metrikon run
```

`run` asks every stage how much work is left and runs the stages that have
work and whose tools are installed. A stage without its tools is skipped,
with a line saying what it needs; `metrikon doctor` explains how to get it.
Every stage is resumable, so `run` can be interrupted and repeated at any time.

On the synthetic archive, `run` finds the letter scanned in two overlapping
passes and stitches it into one sheet, folds a duplicate, clusters the two
receipts printed on the same form, classifies every sheet and puts the cards
it is unsure about into the review queue.

Useful variants:

```bash
metrikon run --dry-run              # only show what would run
metrikon run --until templates      # stop after a stage
metrikon run --only classify        # just these stages
```

## 5. Review

```bash
metrikon serve --dev-user you@example.org     # http://127.0.0.1:8848
```

People confirm stitching, classes, transcriptions and identities in the
browser. Their decisions are stored apart from machine output and always win:
the next `metrikon run` applies them, and no re-run overwrites them.

## Next steps

- `metrikon doctor` — which optional tools (Tesseract, Kraken, the HTR
  environment, ollama, a language model endpoint) are present.
- [Pipeline](pipeline.md) — what each stage does and why.
- [Training HTR](TRAINING.md) — ground truth, benchmarks and LoRA fine-tuning.
- [Deployment](DEPLOY.md) — a shared review site, a GPU worker, Gramps Web.
