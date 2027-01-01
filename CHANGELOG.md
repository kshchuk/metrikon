# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.1] - 2027-01-01

### Fixed

- `persons --redo` keeps the number of every mention it finds again, so "same person", "different people" and the anchors of `known` survive; what people decided about and the model overlooks is kept and listed. A refused answer of the model deletes nothing.
- `apply-human` puts a transcription only on the line it was typed for, also when the lines of the sheet were numbered anew; cards whose line is gone are listed. Moved lines get new pictures, in the Gramps export too.
- Decisions that arrive while `identity` runs stay waiting for the next run, and decisions about mentions that are gone no longer stop it.
- `identity --cards` asks about namesakes in the tree, and "same person" holds even when the papers give two names of the father.
- Results of a worker no longer fail, and no longer bring back sheets that were merged, folded or split on the hub during the job: what belongs to them is left out and counted. `templates` jobs can return their results.
- Stitching never drops a page silently: a pass is placed through any neighbour that is placed already, and a group that cannot be aligned completely is stacked (when people joined it) or reported.
- `apply` takes a stitched sheet apart when people change their mind ("different" after "same sheet", "split it back"). The newest answer counts; what was read on the glued image goes with it, and answers about the single pages return.
- Answers about rejected values and spellings that arrive through sync are applied by `metrikon run` and `sync`, without an extra command. Pages called different are not asked about again.
- "Yes" on a card about a rejected value confirms exactly that value: the card no longer goes by a number that the database gives out again. A corrected spelling is used only while the line has the text the person saw.

## [0.4.0] - 2027-01-01

### Added

- `metrikon land`: the plots of a family, from the papers to a map. `land draft` groups the land facts of the archive into plots with their history and writes every doubt next to its step; people keep what they checked in `config/land.toml`, which no command changes; `land check` finds contradictions (somebody gives away a plot no earlier paper gave them); `land build` makes a private web page with the stories and old map sheets laid over the modern map, a table, GeoJSON and places for Gramps Web. Austrian, Polish, Prussian and Russian land measures; dates in EDTF; sheets that count longitude from Ferro, Paris, Warsaw or Pulkovo. What is drawn depends on how sure the place is, so a guess never looks like a point on the map.
- `deploy/gramps-web/add_land.sh` writes plots and fields into Gramps Web as places: backup, rehearsal on a copy, then the write; places edited by people are left alone.
- Agent skills in `skills/` and an `AGENTS.md`: step-by-step instructions, for an AI agent or a patient person, for the jobs that need judgement.
- Design rules for new code in `CONTRIBUTING.md`.

### Changed

- `metrikon run` begins with a new stage, `apply`, and so applies what people decided since the last run; `status` shows what is waiting, and `identity` also runs when there are newer decisions about people.
- Gramps Web: edits made by people are counted from the last full reload. Books, tasks or plots published in between no longer hide them, and `reimport.sh --extras-only` leaves alone the tasks and posts people wrote themselves.

### Fixed

- Repeating `segment`, `apply` or `sync` no longer wipes transcriptions, human ones included: only lines that moved or vanished, and sheets whose passes changed, are replaced.
- Answers on duplicate cards take effect: the sharper scan stays with its text, the other is folded into it.
- Pairing sheets of two documents no longer deletes an unrelated sheet.
- `apply` no longer fails on decisions about sheets that were merged since.
- Results of a worker no longer replace the lines of a sheet that a person turned during the job.
- `metrikon.__version__` is the real version again (it had stayed at 0.1.0); the package takes its version from there.
- The training page names the options of `finetune.py` that the `metrikon finetune` command does not have.

## [0.3.0] - 2026-12-14

### Added

- Plugins: packages with an entry point in the `metrikon.plugins` group are loaded by every `metrikon` command. Their `register(subparsers)` is called once per process and adds commands, pipeline stages (`metrikon.pipeline.register`) and tool checks (`metrikon.pipeline.NEEDS`), so `metrikon status` and `metrikon run` include the plugin's stages. A plugin that fails to load prints one warning, is taken back and skipped; `metrikon doctor` lists every plugin with its state; `METRIKON_NO_PLUGINS=1` loads none. See the new Plugins page of the documentation.

## [0.2.0] - 2026-12-13

### Added

- Projects: `metrikon init [FOLDER] [--name] [--languages] [--target-language]` creates a project folder (`metrikon.toml`, `config/router.toml`, `.gitignore`, `data/archive.db`), never overwriting what exists. Commands find the project by looking for `metrikon.toml` upwards from the current folder; `metrikon -C FOLDER` selects one from anywhere. Model weights and the HTR/Kraken virtualenvs are shared between projects in `METRIKON_TOOLS` (default `~/.local/share/metrikon`).
- `metrikon add PATH...` takes folders, zips (also nested), PDFs and images (JPEG, PNG, TIFF, WebP, JPEG 2000); images of one folder form one document (`--images per-file` for one each); `--dry-run` and `--limit`. Sources are pluggable (`metrikon.sources.register`).
- `metrikon status` shows what is done and what is left per stage, which tools a stage is waiting for, and the open review cards.
- `metrikon run [--until STAGE] [--only STAGES] [--dry-run] [--queue-heavy]` runs every stage that has work left and its tools present, then fills the review queue. Stages are data (`metrikon.pipeline.register`), so extensions can add their own.
- `metrikon doctor [-v]` checks Python packages, external tools, models, configuration and the database, with a hint for every missing piece.
- `python -m metrikon` works as the `metrikon` command.
- Documentary books rendered with Typst: `person-books` and `lineage-books` (a life story written by a language model from the archive only, family charts, chronology, documents with translations, sources), `directory` (small books of people, families and events) and `album` (scan, transcription and translation side by side). Labels in English and Ukrainian. Books, dossiers and caches stay in `data/`; Gramps Web records they create are private unless configured otherwise.
- `gaps`: an archive research plan from the gaps in the genealogy (missing parents, dates and records, and the archive that would hold each), and `gramps-extras` to turn it into private research tasks in Gramps Web.
- `known`: people and links known from family testimony, exported to GEDCOM with a "Family testimony" source.
- `doctor` reports typst and Graphviz for the books.
- `[books] keep_texts` reuses stored life stories when their dossier, model or prompt changed, so texts the family has already read stay as they are (`--fresh` writes them anew); `[books] lineages` chooses which lineages get a book (`"focus"`, `"all"` or a list of surnames).
- `[gramps] book_attr` names the source attribute that ties a blog post to its person book, so the posts of a tree moved from an earlier setup are replaced rather than duplicated; `[books] private` (default true) decides whether book posts and PDFs in Gramps Web are private.
- `[gramps] media_subdir` names the folder in the Gramps Web media volume, and a book published before keeps its media path when it is published again, so moving an existing tree adds no duplicates.
- Copies of added PDFs are kept in `data/originals/` (`[ingest] keep_originals`), and the Gramps media export uses them, so a project no longer depends on the source zip staying where it was.
- Documentation site (MkDocs Material) with a quick start, the pipeline, a case study and a comparison with related tools; CI on Python 3.11 and 3.12; issue and pull-request templates; `CITATION.cff`; `CONTRIBUTING.md`.
- End-to-end tests on the synthetic archive and tests for sources, projects and the pipeline.
- Documentation shows real results from the case-study archive: a Kurrent record of 1865 and a Polish receipt of 1924 with their line segmentation, transcription and translation, pages of a documentary book and the tree in Gramps Web, with surnames, addresses, life dates and source references blurred. Diagrams are Mermaid UML: the pipeline as an activity diagram, hub and worker as a sequence diagram, the life of a review card as a state diagram, and the data model as a class diagram.

### Changed

- Adding scans is idempotent: a document is identified by the SHA-256 of its content, and adding the same scans again (renamed or re-packed) changes nothing. `metrikon ingest ZIP` is kept as an alias of `add`.
- `metrikon stitch --new` compares only documents never compared before; `run` uses it.
- Relative `[paths]` resolve against the project folder; `models`, `venv_htr` and `venv_kraken` resolve against the shared tools folder. `METRIKON_PROJECT` and `METRIKON_TOOLS` join the existing overrides; `METRIKON_HOME` still works.

### Fixed

- Re-ingesting an archive no longer wipes segmentation, transcriptions and facts: the old `INSERT OR REPLACE` deleted the parent rows, and `ON DELETE CASCADE` took everything computed from them.
- Re-running `assemble` no longer rebuilds sheets that are already stitched from the same passes (which wiped what was computed on them).
- `gedcom` no longer fails with "no such table: document_year" when the `identity` stage has not run.

## [0.1.0] - 2026-12-11

Initial public release.

### Added

- Ingest: `metrikon ingest` unpacks PDFs (decodes legacy CP866/CP437 zip names), renders pages at native resolution and keeps the PDF's OCR layer as a weak signal.
- Stitching: `stitch`, `assemble` and `apply` find sheets scanned in several overlapping passes (SIFT + RANSAC) and stitch them; uncertain pairs go to reviewers.
- Duplicates: `dedup` finds the same sheet scanned twice.
- Classification: `classify [--vlm]` detects script, language, print/handwriting and document type, with a cheap layer from text and layout plus an optional local VLM layer.
- Form templates: `templates --verify` clusters printed forms by their ruling grid.
- Segmentation: `segment` finds orientation and baselines with Kraken.
- Ground truth: `gt`, `blocks` and `apply-human` create transcription cards with machine drafts, so reviewers correct instead of typing from scratch.
- HTR: `htr`, `bench`, `finetune` and `confidence` provide per-line engine routing, benchmarking, LoRA fine-tuning and a second-opinion pass where engines disagree.
- Text layers: `layers` adds normalised spelling and translation without overwriting the diplomatic transcription.
- Facts and persons: `facts`, `persons` and `fact-cards` extract structured, line-grounded facts and person mentions with roles and relations.
- Identity: `identity` resolves mentions to persons with name normalisation, rules, probabilistic linkage (Splink) and merge/split cards.
- Export: `gedcom` writes GEDCOM 5.5.1 with sources, citations and scan media for Gramps and Gramps Web.
- Search and chat: `search-index` and `ask` offer full-text search over all text layers and answers with citations to lines.
- Review site: `queue`, `serve` and `invite` provide a multi-user web queue with invite links or a trusted reverse-proxy header.
- Distribution: `job`, `worker` and `sync` let an always-on hub keep the data while a GPU or Apple-silicon worker pulls heavy jobs over SSH.

[Unreleased]: https://github.com/kshchuk/metrikon/compare/v0.4.1...HEAD
[0.4.1]: https://github.com/kshchuk/metrikon/releases/tag/v0.4.1
[0.4.0]: https://github.com/kshchuk/metrikon/releases/tag/v0.4.0
[0.3.0]: https://github.com/kshchuk/metrikon/releases/tag/v0.3.0
[0.2.0]: https://github.com/kshchuk/metrikon/releases/tag/v0.2.0
[0.1.0]: https://github.com/kshchuk/metrikon/releases/tag/v0.1.0
