# Pipeline

metrikon is a chain of small stages. Each stage reads what the previous one stored, writes its own **machine layer**, and can be re-run without touching what people decided. The command names below are those of the current README and may change while the command-line interface is being redesigned.

## Overview

```mermaid
flowchart TD
    Z["Scans: folders, zips, PDFs, images"] --> ING["1. Add"]
    ING --> STI["2. Stitch multi-pass scans"]
    STI --> DUP["3. Deduplicate"]
    DUP --> CLS["4. Classify: script, language, type"]
    CLS --> TPL["5. Form templates"]
    TPL --> SEG["6. Orientation and line segmentation"]
    SEG --> HTR["7. HTR: engine per line kind"]
    HTR --> LAY["8. Text layers: diplomatic, normalised, translation"]
    LAY --> FAC["9. Facts and person mentions"]
    FAC --> IDN["10. Identity resolution"]
    IDN --> EXP["11. GEDCOM export"]
    EXP --> GRA["Gramps Web: tree, scans as media"]

    STI -. uncertain pairs .-> REV
    CLS -. class and orientation .-> REV
    SEG -. orientation .-> REV
    HTR -. ground-truth cards .-> REV
    FAC -. ungrounded values .-> REV
    IDN -. merge and split cards .-> REV
    REV{{"Web review queue: people decide"}}
    REV == "decisions always override automation" ==> STI
    REV ==> CLS
    REV ==> HTR
    REV ==> FAC
    REV ==> IDN
```

Solid arrows are the data flow. Dotted arrows are cards sent to people. Thick arrows are human decisions that are re-applied after every machine run.

## Stages

For every stage: what it does, what it takes in, what it produces, and where a person confirms something.

### 1. Add (`metrikon add`)

- **Does:** reads folders, zips (also nested, decoding legacy CP866/CP437 file names), PDFs and images; renders PDF pages at native resolution and keeps the PDF's own OCR layer as a weak signal only; stores JPEG/PNG/WebP images byte for byte and converts TIFF and EXIF-rotated images to upright PNG pages. A document is identified by the SHA-256 of its content, so adding the same scans again (renamed, re-zipped) is a no-op, and nothing already computed is touched.
- **Input:** any mix of folders, zips, PDFs and images; images of one folder form one document unless `--images per-file`.
- **Output:** documents, pages and page images in the database and under `data/pages/`; a copy of each added PDF in `data/originals/` (turn off with `[ingest] keep_originals = false`).
- **Human step:** none. The original scans remain the irreplaceable source and should be kept safe.

### 2. Stitching

- **Does:** finds sheets that were scanned in several overlapping passes and stitches them into one sheet. Matching uses SIFT features with RANSAC (see the [case study](case-study.md#stitching-multi-pass-scans) for why).
- **Input:** page images.
- **Output:** candidate pairs with scores, then assembled sheets.
- **Human step:** **yes.** Pairs the matcher is unsure about become review cards. A reviewer confirms or rejects a join, and that decision is applied when the sheets are assembled.

### 3. Duplicates

- **Does:** detects the same sheet scanned twice.
- **Input:** assembled sheets.
- **Output:** duplicate groupings.
- **Human step:** not described in the README as a separate review.

### 4. Classification

- **Does:** determines script, language, print versus handwriting, and document type. A cheap layer works from text and layout. An optional local vision-language model adds a second layer.
- **Input:** sheets and the PDF's OCR layer.
- **Output:** a class per sheet (for example `latin-cursive`, `kurrent`, `cyrillic-cursive`, `latin-print`, `fraktur`, `cyrillic-print`).
- **Human step:** **yes.** Reviewers confirm or correct sheet classes. Human classes are never replaced by a re-run.

### 5. Form templates

- **Does:** clusters printed forms by their ruling grid.
- **Input:** classified sheets.
- **Output:** template clusters, with an optional verification pass (`templates --verify`).
- **Human step:** the verification pass is a check against the ruling grid. The README does not describe a card for it.

### 6. Orientation and line segmentation

- **Does:** finds the correct orientation and cuts the page into text lines with baseline segmentation (Kraken).
- **Input:** sheets and templates.
- **Output:** line geometry and line crops.
- **Human step:** **yes, for orientation.** Human orientation is kept. Re-segmentation replaces only lines whose geometry actually changed, so text already read on unchanged lines survives.

### 7. Handwriting and print recognition (HTR)

- **Does:** a routing table (`config/router.toml`) picks an engine per line kind: TrOCR with LoRA adapters, Kraken, Tesseract, a local vision-language model, or an optional remote LLM. The same stage includes benchmarking, fine-tuning, and a second-opinion pass where engines disagree.
- **Input:** line crops, the line's class, the routing table.
- **Output:** a transcription per line and engine, with agreement and confidence signals.
- **Human step:** **yes.** Ground-truth cards show a machine draft (or deliberately none) and a reviewer types the line exactly as written. Human and curated transcriptions are never overwritten. The routing table itself is a human decision, made after reading `metrikon bench`.

### 8. Text layers

- **Does:** adds a normalised-spelling layer and a translation layer on top of the transcription.
- **Input:** transcriptions.
- **Output:** layers stored next to the diplomatic transcription, never over it.
- **Human step:** the diplomatic layer stays as the reviewers left it. Machine layers on top are rebuildable.

### 9. Facts and person mentions

- **Does:** extracts structured facts (names, dates, places, roles, relations) and person mentions. Every value points to the line it was read from.
- **Input:** text layers.
- **Output:** grounded facts and mentions.
- **Human step:** **yes.** A value that cannot be grounded in a line becomes a review card rather than a fact. Reviewers decide.

### 10. Identity resolution

- **Does:** turns mentions into persons: name normalisation, rules, probabilistic record linkage with Splink, then merge and split proposals.
- **Input:** person mentions and facts.
- **Output:** persons with the mentions that support them.
- **Human step:** **yes.** Merge and split cards go to reviewers. A reviewer's decision overrides the automatic one.

### 11. Export

- **Does:** writes GEDCOM 5.5.1 with sources, citations and scan media for Gramps and Gramps Web.
- **Input:** persons, facts, scans.
- **Output:** `data/export/archive.ged` and, optionally, a re-import into Gramps Web. Every fact cites its source page and line.
- **Human step:** none at export. What reviewers decided earlier is what gets exported.

### Search and chat

`search-index` builds a full-text index over all text layers, and `ask` answers questions with citations to lines. Both read what the pipeline has already stored.

## The review queue

The review site is a multi-user web queue (`metrikon queue`, `metrikon serve`). Reviewers get a personal invite link, or authenticate through a trusted reverse proxy. See [Deployment](DEPLOY.md) for the safe ways to expose it.

Two rules hold at every stage:

1. **Decisions are append-only.** The latest decision on a card wins, and earlier ones stay in the history.
2. **Imports skip human work.** When a worker returns computed layers, human classes, orientations and transcriptions are skipped, even if someone changed them while the worker was running.

### Life of a review card

A card is one row of `review_task`. Its `state` is one of four values:

```mermaid
stateDiagram-v2
    [*] --> open : machine stage adds a card
    [*] --> done : sheet class set directly in the UI
    open --> locked : handed to a reviewer
    skipped --> locked : handed to a reviewer who has not answered it
    done --> locked : reviewer steps back to correct it
    locked --> done : decision saved
    locked --> skipped : decision saved with "don't know"
    locked --> open : lock released or expired, no decision yet
    locked --> done : lock released or expired, last answer was sure
    locked --> skipped : lock released or expired, last answer was "don't know"
```

A lock lasts a limited time and is also dropped when the reviewer leaves, so a card is never stuck with someone who walked away. When a lock is removed, the card returns to the state its latest decision implies: `done` after a sure answer, `skipped` after "don't know", `open` if nobody has answered it yet. A "don't know" does not close a card, because someone else may know.

## Where the heavy work runs

On a single machine every stage runs locally. In the hub + worker topology, an always-on hub keeps the database and the review site, and a machine with a GPU or Apple silicon pulls heavy jobs over SSH. The details are in [Deployment](DEPLOY.md), and fine-tuning is covered in [Training HTR](TRAINING.md).

## Data model

The main tables of the archive database (`metrikon/schema.sql`) and how they relate. Only the key attributes are shown. The `<<...>>` tag on each table says what kind of data it holds.

```mermaid
classDiagram
    direction TB

    class document {
        <<source>>
        +TEXT id PK
        +TEXT sha256
        +TEXT kind
    }
    class scan_pass {
        <<source>>
        +TEXT id PK
        +TEXT document_id FK
        +INT pdf_page
        +TEXT image_path
    }
    class sheet {
        <<source>>
        +TEXT id PK
        +TEXT document_id FK
        +INT ordinal
        +TEXT stitch_state
    }
    class sheet_pass {
        <<machine>>
        +TEXT sheet_id PK, FK
        +TEXT scan_pass_id PK, FK
        +TEXT homography
    }
    class seg_line {
        <<machine>>
        +TEXT id PK
        +TEXT sheet_id FK
        +INT ordinal
        +TEXT baseline
    }
    class line_text {
        <<machine>>
        +TEXT line_id PK, FK
        +TEXT text
        +TEXT engine
        +TEXT routed_by
    }
    class line_norm {
        <<machine>>
        +TEXT line_id PK, FK
        +TEXT norm
        +TEXT status
    }
    class sheet_translation {
        <<machine>>
        +TEXT sheet_id PK, FK
        +TEXT text
        +TEXT status
    }
    class fact {
        <<machine>>
        +INT id PK
        +TEXT sheet_id FK
        +TEXT field
        +TEXT value
        +TEXT line_id FK
        +REAL grounded
    }
    class person_mention {
        <<machine>>
        +INT id PK
        +TEXT sheet_id FK
        +TEXT name
        +TEXT role
        +TEXT line_id FK
    }
    class mention_attr {
        <<machine>>
        +INT id PK
        +INT mention_id FK
        +TEXT kind
        +TEXT value
    }
    class mention_rel {
        <<machine>>
        +INT id PK
        +INT mention_id FK
        +TEXT rel
        +INT target_id FK
    }
    class person {
        <<machine>>
        +INT id PK
        +TEXT given
        +TEXT surname
        +INT n_mentions
    }
    class person_link {
        <<machine>>
        +INT mention_id PK, FK
        +INT person_id FK
        +TEXT how
    }
    class review_task {
        <<queue>>
        +INT id PK
        +TEXT kind
        +TEXT target
        +TEXT state
    }
    class review_decision {
        <<human>>
        +INT id PK
        +INT task_id FK
        +TEXT reviewer
        +TEXT verdict
        +INT unsure
    }
    class identity_override {
        <<human>>
        +INT mention_a PK, FK
        +INT mention_b PK, FK
        +INT same
        +TEXT reviewer
    }

    document "1" *-- "1..*" scan_pass : has
    document "1" *-- "1..*" sheet : has
    sheet "1" -- "1..*" sheet_pass : assembled from
    scan_pass "1" -- "0..*" sheet_pass : covers
    sheet "1" *-- "0..*" seg_line : has
    seg_line "1" -- "0..1" line_text : read as
    seg_line "1" -- "0..1" line_norm : normalised as
    sheet "1" -- "0..1" sheet_translation : translated as
    sheet "1" *-- "0..*" fact : yields
    seg_line "0..1" <-- "0..*" fact : grounded in
    sheet "1" *-- "0..*" person_mention : yields
    seg_line "0..1" <-- "0..*" person_mention : grounded in
    person_mention "1" *-- "0..*" mention_attr : has
    person_mention "1" *-- "0..*" mention_rel : source
    person_mention "1" <-- "0..*" mention_rel : target
    person_mention "1" -- "0..1" person_link : clustered by
    person "1" -- "1..*" person_link : groups
    person_mention "1" -- "0..*" identity_override : decided pair
    review_task "1" *-- "0..*" review_decision : answered by
    review_task ..> sheet : target, no FK
    review_task ..> seg_line : target, no FK
    review_task ..> person : target, no FK
```

Most tables are **machine layers**: `sheet_pass`, `seg_line`, `line_text`, `line_norm`, `sheet_translation`, `fact`, the `person_mention` family and `person` with `person_link` are written by pipeline stages and can be rebuilt by running the stage again. The tables that hold **human decisions** are `review_decision` (what a reviewer answered, append-only) and `identity_override` (a reviewer's "same person" or "different person" for a pair of mentions). `review_task` is the queue itself: the card is made by a machine stage, but its `state` is driven by people. A few machine tables also carry a human value next to the machine one: a `line_text` row with `engine = 'human'` or `curated:*` is a person's transcription, and a sheet class with `source = 'human'` is a person's class. Re-runs and imports never overwrite these. `review_task.target` points at a sheet, line or person by id without a foreign key, so cards survive when a machine layer is rebuilt.
