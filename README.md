# metrikon

**A toolkit for digitising archival metrical books and family archives.**
It turns scanned PDFs of parish registers, extracts, certificates, receipts and
letters (18th–20th century, Latin/Polish/German/Ukrainian, print and
handwriting) into searchable text, structured facts and a family tree in
[Gramps Web](https://www.grampsweb.org/). People correct the machine in a
built-in web review queue.

```
scans (zip of PDFs)
  └─ ingest ─ stitch multi-pass scans ─ dedup ─ classify (script, language, type)
       └─ form templates ─ orientation + line segmentation (Kraken)
            └─ HTR: router picks an engine per line kind
               (TrOCR + LoRA, Kraken, Tesseract, local VLM, optional remote LLM)
                 └─ text layers: diplomatic → normalised → translation
                      └─ facts (every value grounded in a line) ─ person mentions
                           └─ identity resolution (rules + Splink + human cards)
                                └─ GEDCOM 5.5.1 ─ Gramps Web (tree, scans as media)
                 ↑
       web review queue: humans confirm stitching, classes, transcriptions,
       identities; their decisions always override automation
```

## Design principles

- **Human decisions win, always.** Reviewer decisions are append-only and are
  re-applied after every machine stage. Nothing a person decided is ever
  overwritten by a re-run.
- **A fact is grounded or it is not a fact.** Every extracted value points to
  the line it was read from; ungrounded values become review cards instead.
- **Measure, don't trust reputations.** Engines are chosen per line kind by
  CER/WER on held-out ground truth (`metrikon bench`), and the routing table
  (`config/router.toml`) is a human-edited decision, not a computed artefact.
- **Machine layers are rebuildable.** Raw scans and human decisions are the
  only irreplaceable data; everything else can be recomputed.
- **Local first.** The whole pipeline runs offline. A remote LLM is optional
  and goes through any OpenAI-compatible endpoint you configure.

## Features

| Stage | Command | What it does |
|---|---|---|
| Ingest | `metrikon ingest scans.zip` | Unpacks PDFs (decodes legacy CP866/CP437 zip names), renders pages at native resolution, keeps the PDF's OCR layer as a weak signal |
| Stitching | `stitch`, `assemble`, `apply` | Finds sheets scanned in several overlapping passes (SIFT + RANSAC), stitches them; uncertain pairs go to reviewers |
| Duplicates | `dedup` | The same sheet scanned twice |
| Classification | `classify [--vlm]` | Script, language, print/handwriting, document type — a cheap layer from text/layout plus an optional local VLM layer |
| Form templates | `templates --verify` | Clusters printed forms by their ruling grid |
| Segmentation | `segment` | Orientation and baseline segmentation with Kraken |
| Ground truth | `gt`, `blocks`, `apply-human` | Transcription cards with machine drafts; reviewers correct instead of typing from scratch |
| HTR | `htr`, `bench`, `finetune`, `confidence` | Per-line engine routing, benchmarking, LoRA fine-tuning, a second-opinion pass where engines disagree |
| Text layers | `layers` | Normalised spelling and translation, never overwriting the diplomatic transcription |
| Facts & persons | `facts`, `persons`, `fact-cards` | Structured, line-grounded facts and person mentions with roles and relations |
| Identity | `identity` | Mentions → persons: name normalisation, rules, probabilistic linkage (Splink), merge/split cards |
| Export | `gedcom` | GEDCOM 5.5.1 with sources, citations and scan media for Gramps / Gramps Web |
| Search & chat | `search-index`, `ask` | Full-text search over all text layers; answers with citations to lines |
| Review site | `queue`, `serve`, `invite` | Multi-user web queue with invite links or a trusted reverse-proxy header |
| Distribution | `job`, `worker`, `sync` | An always-on hub keeps the data; a GPU/Apple-silicon worker pulls heavy jobs over SSH |

## Requirements

- Python ≥ 3.11 and [uv](https://docs.astral.sh/uv/) (or plain `pip`)
- Optional, per stage:
  - [Tesseract](https://github.com/tesseract-ocr/tesseract) with the language packs you need (print)
  - [Kraken](https://kraken.re/) in its own virtualenv (segmentation)
  - PyTorch + transformers + peft in a separate HTR virtualenv (TrOCR engines, fine-tuning) — see [docs/TRAINING.md](docs/TRAINING.md)
  - [ollama](https://ollama.com/) with a vision model (local classification and drafts)
  - Docker for Gramps Web

## Quick start (synthetic data, ~2 minutes)

The repository ships no scans. A generator creates a tiny fictitious archive
that exercises ingest, stitching, classification, form clustering and the
review site:

```bash
git clone https://github.com/<you>/metrikon && cd metrikon
uv venv --python 3.11 && uv pip install -e '.[all,dev]'
source .venv/bin/activate

python examples/make_synthetic_archive.py          # -> examples/synthetic-archive.zip
metrikon init
metrikon ingest examples/synthetic-archive.zip     # 4 documents, 5 scanner passes
metrikon stitch && metrikon assemble               # the two-pass letter becomes one sheet
metrikon classify                                  # cheap layer; add --vlm with ollama running
metrikon templates --verify                        # the two receipts share one printed form
metrikon queue                                     # cards for everything uncertain
metrikon serve --dev-user you@example.org          # open http://127.0.0.1:8848
```

Run the tests with `pytest`. To experiment without touching your working
database, point `METRIKON_DB` (and `METRIKON_DATA`) at a copy.

## Working with a real archive

```bash
cp metrikon.example.toml metrikon.toml            # languages, years, focus surnames, models
cp config/router.example.toml config/router.toml  # which engine reads which line kind
cp config/places.example.csv config/places.csv    # your gazetteer (optional)
cp .env.example .env                              # secrets, if you use a remote LLM

metrikon ingest /path/to/scans.zip
metrikon stitch && metrikon assemble && metrikon dedup
metrikon templates --verify && metrikon classify
metrikon segment                       # needs .venv-kraken
metrikon queue && metrikon serve       # let people confirm stitching/classes/orientation
metrikon apply
metrikon gt                            # ground-truth cards -> reviewers transcribe
metrikon bench                         # measure engines on that ground truth
metrikon htr                           # full run with config/router.toml
metrikon layers && metrikon facts && metrikon persons
metrikon identity && metrikon gedcom   # -> data/export/archive.ged
metrikon search-index
```

Every command has `--help`. Long stages are resumable and can be queued for a
worker with `metrikon job add <kind>` (see `metrikon job list`).

## HTR engines and pretrained adapters

Engines are registered in `metrikon/htr/engines.py` and chosen per line kind
in `config/router.toml`. Out of the box the router uses public base models
(TrOCR variants for Polish/Latin metrical cursive, Kurrent and Ukrainian
cursive; Tesseract for print). `metrikon models --download --router` fetches
what the router needs.

Optional LoRA adapters fine-tuned on 19th–20th century Galician documents are
published on Hugging Face and can be used as drop-in engines or as a starting
point for your own fine-tuning:

| Engine | Adapter | Base model | License |
|---|---|---|---|
| `trocr-pl-galicia` | [`slawa188/trocr-polish-latin-cursive-galicia-lora`](https://huggingface.co/slawa188/trocr-polish-latin-cursive-galicia-lora) | `meldynamics/polish-metrical-htr-experimental` | Apache-2.0 |
| `trocr-kurrent-galicia` | [`slawa188/trocr-kurrent-galicia-lora`](https://huggingface.co/slawa188/trocr-kurrent-galicia-lora) | `dh-unibe/trocr-kurrent` | MIT |
| `trocr-ukr-galicia` | [`slawa188/trocr-ukrainian-cursive-galicia-lora`](https://huggingface.co/slawa188/trocr-ukrainian-cursive-galicia-lora) | `eldrar/cyrillic-large-handwritten-uk-rykopys` | Apache-2.0 |

```bash
metrikon models --download --repo trocr-kurrent-galicia
metrikon bench --engines trocr-kurrent,trocr-kurrent-galicia --variants raw
```

Measure them on your own ground truth before routing to them: handwriting
varies between parishes and decades. Training your own adapter on a few
hundred corrected lines is described in [docs/TRAINING.md](docs/TRAINING.md).

## Optional remote LLM

Hard lines (Kurrent, mixed scripts), normalisation, translation, fact
extraction and the archive chat can use a remote model. metrikon speaks the
**OpenAI-compatible** API (`/chat/completions`, `/embeddings`), so any hosted
provider or self-hosted server (vLLM, llama.cpp, LM Studio, ollama's `/v1`)
works:

```toml
[cloud]
base_url = "https://llm.example.org/v1"
model = "your-vision-model"
text_model = "your-text-model"
embed_model = "your-embedding-model"
budget_usd = 5.0
usd_per_mtok_in = 0.10
usd_per_mtok_out = 0.40
```

The key is read from `METRIKON_LLM_API_KEY`. With an empty `base_url` no
request ever leaves the machine. Remote readings are stored as separate
engines (`cloud:<model>`), never over human transcriptions, and a hallucination
filter rejects chat-like or invented answers.

## Configuration

- `metrikon.toml` — everything archive-specific; every key is optional and
  documented in [`metrikon.example.toml`](metrikon.example.toml) and in
  `DEFAULTS` of [`metrikon/config.py`](metrikon/config.py).
- `config/router.toml` — HTR routing table (start from the example).
- `config/places.csv` — your gazetteer: `name,variants,lat,lon,admin`.
- Environment (`.env.example`) — secrets and path overrides
  (`METRIKON_HOME`, `METRIKON_DATA`, `METRIKON_DB`, `METRIKON_CONFIG`).

Everything generated lives under `data/` (database, page images, line crops,
caches, exports) and is ignored by git. **Never commit scans, crops, the
database or datasets derived from private family documents.**

## Deployment

[docs/DEPLOY.md](docs/DEPLOY.md) covers single-machine use, the hub + worker
split, exposing the review site safely (invite links, a trusted
authenticating proxy, or LAN only), backups, and `deploy/gramps-web/` for a
Gramps Web instance that shows the tree with the scans attached.

## Project layout

```
metrikon/            pipeline package (one module per stage)
  htr/               engines, routing, ground truth, benchmarking, fine-tuning
  review/            FastAPI review queue + single-page UI
config/              example router and gazetteer
deploy/hub/          systemd unit, Caddy example, backups, cron
deploy/worker/       launchd agents for a macOS worker
deploy/gramps-web/   docker-compose and sync scripts for Gramps Web
docs/                DEPLOY.md, TRAINING.md
examples/            synthetic archive generator
tests/               review queue, sync and HTR helpers
```

## License

GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later): see
[LICENSE](LICENSE) and [NOTICE](NOTICE). If you distribute metrikon or a
modified version, or let people use a modified version over a network, you
must offer its source code under the same licence and keep the attribution
in NOTICE.

metrikon is also available under a commercial licence for uses the AGPL
does not allow, such as closed-source products or closed network services.
To ask about one, [open an issue](https://github.com/kshchuk/metrikon/issues).

Dependencies keep their own licenses. Note in particular that
[PyMuPDF](https://pymupdf.readthedocs.io/) is AGPL-3.0 (or commercial) and
[Gramps Web](https://github.com/gramps-project/gramps-web-api) is AGPL-3.0;
if you redistribute a product built on them, their terms apply to it.
Pretrained models and adapters are covered by the licenses on their model
cards.

---

## Українською

**metrikon** — інструментарій для оцифрування метричних книг і родинних
архівів: склеювання багатопрохідних сканів, класифікація, сегментація рядків,
розпізнавання рукописів (польсько-латинський курсив, куррент, українська
скоропис, друк), текстові шари й переклад, факти з посиланням на рядок,
зіставлення осіб і експорт у GEDCOM / Gramps Web. Люди виправляють машину у
вбудованій веб-черзі перевірки, і їхні рішення завжди мають пріоритет над
автоматикою. Усе працює локально; віддалена мовна модель — необов'язкова,
через будь-який OpenAI-сумісний API. Швидкий старт на синтетичних даних — у
розділі «Quick start» вище.
