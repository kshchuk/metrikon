# metrikon

[![CI](https://github.com/kshchuk/metrikon/actions/workflows/ci.yml/badge.svg)](https://github.com/kshchuk/metrikon/actions/workflows/ci.yml)
[![Docs](https://img.shields.io/badge/docs-kshchuk.github.io%2Fmetrikon-blue)](https://kshchuk.github.io/metrikon/)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)

**From a box of old scans to a family tree where every fact cites its line.**

metrikon is a local-first toolkit for digitising metrical books and family
archives: parish registers, extracts, certificates, receipts and letters
(18th–20th century; Latin, Polish, German Kurrent, Ukrainian cursive and print).
It stitches multi-pass scans, reads handwriting with engines chosen by
measurement, extracts facts that are grounded in a specific line, resolves who
is who, and exports a sourced tree to [Gramps Web](https://www.grampsweb.org/).
People correct the machine in a built-in web review queue, and their decisions
always win.

```bash
metrikon init my-archive && cd my-archive
metrikon add ~/scans/                 # folders, zips, PDFs, images; repeat-safe
metrikon run                          # every stage that has work and its tools
metrikon serve                        # review what the machine was unsure about
```

- **Built on a real archive.** It grew out of digitising one family's papers
  from Galicia, 1840–1944: 363 documents, 788 scans, 30 317 text lines, a
  Gramps tree with a citation for every fact. [Case study →](docs/case-study.md)
- **Honest about handwriting.** Engines are picked per kind of line by CER/WER
  on your own ground truth; LoRA fine-tuning on a few hundred corrected lines
  cut the error rate on Polish/Latin cursive from 0.45 to 0.33.
- **Nothing invented reaches the tree.** A value that cannot be pointed to on
  the page becomes a review card, not a fact.
- **Land, too.** Contracts, decrees and registers become the history of each
  plot, laid over old map sheets. A guess is never drawn as a place.
  [Plots of land →](https://kshchuk.github.io/metrikon/land/)
- **Runs on your machine.** No cloud needed; a remote LLM is optional, behind
  any OpenAI-compatible endpoint, with a budget cap.
- **Ready for agents.** Twelve [skills](#skills-for-agents) teach an AI agent,
  or a patient person, the parts that need judgement.

## What it produces

Two documents from the [case-study archive](docs/case-study.md), as the
pipeline left them: the lines found by segmentation, the transcription line by
line, and the stored machine translation into the archive's working language
(Ukrainian).

![A probate record of 1865 in a Kurrent hand: segmented lines, the transcription and its translation](docs/assets/example-kurrent-1865.png)
<sub>Probate record, 1865, German in a Kurrent hand. Every line was confirmed by
a person in the review queue; surnames, the house number and the date of death
are blurred here. In English: “No. 4890, presented 3 October 1865. Record of
the death of Olexa, who died intestate at Jaworów. Declaration of inheritance by
Paraska, Jurko and Olexa for the minors Maria and Katharina, and the
unconditional renunciation of Eudokia.”</sub>

![A Polish tax receipt of 1924: printed form filled in by hand, segmented lines, transcription and translation](docs/assets/example-receipt-1924.png)
<sub>Tax receipt, 1924, a Polish printed form filled in by hand. Lines marked ✓
were confirmed by a person; lines marked ● are machine readings still waiting
for review. Surnames are blurred.</sub>

The end result is a family tree in [Gramps Web](https://www.grampsweb.org/)
where every fact cites the page and the line it was read from, and the scans
are attached as media.

![Gramps Web hourglass chart of one family across three generations](docs/assets/gramps-tree.png)
<sub>One family of the case-study archive in Gramps Web, across three
generations. Given names are kept; surnames and life dates are blurred.</sub>

From the finished tree, `person-books` writes a documentary book for a person:
a life story built only from what the archive holds, the documents themselves
with transcription and translation, and the sources. The books stay private by
default; in the three pages below surnames, addresses, life dates, source
references and the scans are blurred.

![Three pages of a documentary book: title page, the first chapter, a document with its translation](docs/assets/books-pages.png)
<sub>Title page, the opening of chapter 1, and a document of 1873 with its
translation, from the book about a farmer of the 19th century. Given names are
kept; surnames and everything that would identify a house are blurred.</sub>

`metrikon land` follows the land instead of the people: who had a plot, when it
changed hands and for how much, and where it was, as exactly as the papers allow
and no more exactly than that.

![The land page: the story of a plot on the left, the same plot outlined on an old survey sheet on the right](docs/assets/land-page.jpg)
<sub>The map page for the family, opened from disk. This one is an invented
example (`examples/make_land_example.py`): people, village and survey sheet are
made up.</sub>

## How it works

```mermaid
flowchart TB
    S(( )):::start --> IN

    subgraph IN["1 · Scans to sheets"]
        direction LR
        ADD["add<br/>content-hashed, repeat-safe"] --> STI["stitch<br/>multi-pass scans"] --> DUP["dedup"]
    end

    subgraph READ["2 · Reading"]
        direction LR
        CLS["classify<br/>script, language, type"] --> TPL["form templates"] --> SEG["orientation +<br/>line segmentation"] --> HTR{{"HTR<br/>engine per line kind"}}
    end

    subgraph MEAN["3 · Meaning"]
        direction LR
        TXT["text layers<br/>diplomatic → normalised → translation"] --> FAC["facts + person mentions<br/>grounded in a line"] --> IDN["identity resolution<br/>rules + Splink"]
    end

    subgraph OUT["4 · Tree and land"]
        direction LR
        GED["GEDCOM 5.5.1"] --> GRA["Gramps Web<br/>scans as media"]
        LND["plots of land<br/>history, old maps"] --> GRA
    end

    IN --> READ --> MEAN --> OUT --> E((( ))):::stop

    REV[["web review queue<br/>people decide"]]:::human
    IN -. "uncertain joins" .-> REV
    READ -. "classes, lines" .-> REV
    MEAN -. "values, identities" .-> REV
    REV == "decisions always win" ==> READ & MEAN

    classDef start fill:#000,stroke:#000,color:#000;
    classDef stop fill:#fff,stroke:#000,stroke-width:3px,color:#000;
    classDef human fill:#fff4e5,stroke:#d97706,stroke-width:2px;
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
| Project | `init`, `status`, `run`, `doctor` | A project folder per archive; what is done and what is next; run every due stage; check tools and models |
| Adding scans | `metrikon add PATH…` | Folders, zips (also nested, with legacy CP866/CP437 names), PDFs and images (JPEG/PNG/TIFF/WebP); a document is identified by its content hash, so adding again is a no-op; PDFs render at native resolution, their OCR layer kept as a weak signal |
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
| Documentary books | `person-books`, `lineage-books`, `directory`, `album` | Typst books per person and per lineage (life story from the archive only, family charts, documents with translations, sources), small directories, and the full scan/transcription/translation album — private by default |
| Research plan | `gaps`, `gramps-extras` | Which ancestors are missing, which record would fill each gap and which archive holds it; research tasks for Gramps Web |
| Plots of land | `land draft`, `land check`, `land build` | The history of each plot from contracts, decrees and registers, old map sheets over the modern map, a private map page that never shows a guess as a place, places for Gramps Web ([docs](https://kshchuk.github.io/metrikon/land/)) |
| Family testimony | `known` | People and links known from the family rather than documents, exported with their own source |
| Review site | `queue`, `serve`, `invite` | Multi-user web queue with invite links or a trusted reverse-proxy header |
| Distribution | `job`, `worker`, `sync` | An always-on hub keeps the data; a GPU/Apple-silicon worker pulls heavy jobs over SSH |

## Skills for agents

Most of metrikon runs by itself. What is left needs judgement: which cards to
ask people first, whether two Jan Nowaks are one man, how sure the place of a
plot is. [`skills/`](skills) has step-by-step instructions for these jobs in the
open `SKILL.md` format, and [`AGENTS.md`](AGENTS.md) tells an agent how to work
in this repository.

| You want to | Skill |
|---|---|
| take an archive from scans to a tree | [run-archive](skills/run-archive/SKILL.md) |
| use people's review time well | [review-with-people](skills/review-with-people/SKILL.md) |
| choose, measure and train reading engines | [choose-reading-engines](skills/choose-reading-engines/SKILL.md) |
| decide who is who | [resolve-identities](skills/resolve-identities/SKILL.md) |
| plan the next archive request | [plan-archive-research](skills/plan-archive-research/SKILL.md) |
| follow a family's land | [trace-land](skills/trace-land/SKILL.md) |
| narrow down where a plot was | [locate-plot](skills/locate-plot/SKILL.md) |
| find out when forest grew over a field | [forest-age](skills/forest-age/SKILL.md) |
| find vanished houses on old maps | [old-houses-on-maps](skills/old-houses-on-maps/SKILL.md) |
| update Gramps Web without losing edits | [publish-to-gramps](skills/publish-to-gramps/SKILL.md) |
| share something without exposing anyone | [share-safely](skills/share-safely/SKILL.md) |
| add a language, an engine or a plugin | [extend-metrikon](skills/extend-metrikon/SKILL.md) |

## Requirements

- Python ≥ 3.11
- Optional, per stage (`metrikon doctor` tells you what is missing and how to
  get it; `metrikon run` skips a stage whose tools are absent and says so):
  - [Tesseract](https://github.com/tesseract-ocr/tesseract) with the language packs you need (print)
  - [Kraken](https://kraken.re/) in its own virtualenv (segmentation)
  - PyTorch + transformers + peft in a separate HTR virtualenv (TrOCR engines, fine-tuning) — see [docs/TRAINING.md](docs/TRAINING.md)
  - [ollama](https://ollama.com/) with a vision model (local classification and drafts)
  - an OpenAI-compatible LLM endpoint (normalisation, translation, facts, persons)
  - Docker for Gramps Web

## Quick start (synthetic data, ~2 minutes)

The repository ships no scans. A generator creates a tiny fictitious archive
that exercises adding, stitching, classification, form clustering and the
review site:

```bash
pip install "metrikon[all] @ git+https://github.com/kshchuk/metrikon"
# or, from a checkout: uv venv --python 3.11 && uv pip install -e '.[all,dev]'

metrikon init demo --name "Demo parish" --languages pl,la,de,uk
cd demo
python <checkout>/examples/make_synthetic_archive.py --out synthetic.zip
metrikon add synthetic.zip          # 4 documents, 5 scanner passes
metrikon add synthetic.zip          # again: "already present: 4", nothing changes
metrikon run                        # stitch, assemble, templates, classify, queue
metrikon status                     # segment waits for Kraken; 4 review cards
metrikon serve --dev-user you@example.org   # http://127.0.0.1:8848
```

Run the tests with `pytest`. To experiment without touching your working
database, point `METRIKON_DB` (and `METRIKON_DATA`) at a copy.

## Working with a real archive

```bash
metrikon init ~/archives/my-family --languages pl,la,de,uk --target-language en
cd ~/archives/my-family
$EDITOR metrikon.toml              # years, focus surnames, models, optional LLM
$EDITOR config/router.toml         # which engine reads which kind of line
metrikon doctor                    # what is installed, what is missing
metrikon add ~/scans/box1 ~/scans/box2.zip   # add more any time
metrikon run                       # resumable; repeat after every review session
metrikon serve                     # let people confirm what the machine was unsure of
```

`metrikon run` asks every stage how much work is left and runs those that
have work and their tools; `--dry-run` shows the plan, `--only` and
`--until` narrow it, `--queue-heavy` sends heavy stages to a GPU worker in the
hub + worker setup. Every stage is also a command of its own (`metrikon
--help`), and every command has `--help`.

Measuring and improving the handwriting engines is a loop of its own:

```bash
metrikon gt                        # ground-truth cards -> reviewers transcribe
metrikon bench                     # CER/WER of every engine on that ground truth
metrikon finetune ...              # LoRA adapter on your corrected lines (docs/TRAINING.md)
```

The project folder can be a private git repository: configuration and notes
are versioned, `data/` (scans, crops, the database, exports) is ignored by
the `.gitignore` that `init` writes.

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
- `config/router.toml` — HTR routing table (`init` copies the example).
- `config/places.csv` — your gazetteer: `name,variants,lat,lon,admin`
  (optional; example in [`config/places.example.csv`](config/places.example.csv)).
- The project is the folder with `metrikon.toml` at or above the current
  directory, or `metrikon -C <folder> …`. Model weights and the HTR/Kraken
  virtualenvs are shared between projects in `METRIKON_TOOLS` (default
  `~/.local/share/metrikon`).
- Environment ([`.env.example`](.env.example)) — secrets and overrides
  (`METRIKON_PROJECT`, `METRIKON_TOOLS`, `METRIKON_DATA`, `METRIKON_DB`,
  `METRIKON_CONFIG`).

## Privacy

Family archives describe real people, some of them alive. Scans, crops, the
database, generated texts and exports stay in the project's `data/`, which is
never committed. **Never publish scans, crops, transcriptions, generated
biographies or datasets derived from private family documents** without the
consent of the family.

## Deployment

[docs/DEPLOY.md](docs/DEPLOY.md) covers single-machine use, the hub + worker
split, exposing the review site safely (invite links, a trusted
authenticating proxy, or LAN only), backups, and `deploy/gramps-web/` for a
Gramps Web instance that shows the tree with the scans attached.

## Code layout

```
metrikon/            pipeline package (one module per stage)
  sources.py         where scans come from (folders, zips, PDFs, images; pluggable)
  ingest.py          `add`: content-hashed, repeat-safe ingest
  pipeline.py        stages as data: `status` and `run`
  project.py         `init`: project folders
  doctor.py          `doctor`: dependency and tool checks
  htr/               engines, routing, ground truth, benchmarking, fine-tuning
  review/            FastAPI review queue + single-page UI
  land/              plots of land: drafts, checks, old map sheets, the map page
skills/              instructions for agents, one folder per job (see AGENTS.md)
config/              example router and gazetteer
deploy/hub/          systemd unit, Caddy example, backups, cron
deploy/worker/       launchd agents for a macOS worker
deploy/gramps-web/   docker-compose and sync scripts for Gramps Web
docs/                documentation site (MkDocs): pipeline, case study, comparison
examples/            generators of an invented archive and an invented village
tests/               pipeline, sources, review queue, sync and HTR helpers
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
розпізнавання рукописів (польсько-латинський курсив, куррент, український
скоропис, друк), текстові шари й переклад, факти з посиланням на рядок,
зіставлення осіб і експорт у GEDCOM / Gramps Web. Люди виправляють машину у
вбудованій веб-черзі перевірки, і їхні рішення завжди мають пріоритет над
автоматикою. Усе працює локально; віддалена мовна модель — необов'язкова,
через будь-який OpenAI-сумісний API.

Є й окремий модуль для землі: `metrikon land` складає з контрактів, ухвал і
витягів історію кожної ділянки, переводить морги й сажні в гектари та кладе
старі карти поверх сучасної. Здогад на карті ніколи не виглядає як знання. Для
роботи, де потрібне судження, у теці [`skills/`](skills) є покрокові інструкції
для агентів і людей.

Початок роботи: `metrikon init <тека>`, потім `metrikon add <скани>` (теки,
zip, PDF, зображення; повторне додавання нічого не ламає), `metrikon run` і
`metrikon serve` для перевірки. Інструмент виріс з оцифрування архіву однієї
галицької родини 1840–1944 років — див. [приклад](docs/case-study.md).
Питання й пропозиції українською — вітаються.
