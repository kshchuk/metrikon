# metrikon

**metrikon turns scanned parish registers, certificates, receipts and letters into searchable text, line-grounded facts and a family tree in Gramps Web, and lets people correct the machine along the way.**

It handles 18th–20th century material in Latin, Polish, German and Ukrainian, in print and in handwriting, and the whole pipeline runs on your own hardware.

## Who it is for

- **Family historians** who have inherited a box of scans and want a tree in which every claim can be traced back to a line on a page.
- **Archivists** who need to process multi-pass scans, printed forms and mixed scripts in bulk, while keeping every human decision on record.
- **Digital humanities researchers** who want to measure handwriting engines on their own ground truth, fine-tune small adapters, and keep the whole chain reproducible.

## Key principles

!!! abstract "How metrikon is built"

    - **Human decisions win, always.** Reviewer decisions are append-only and are re-applied after every machine stage. Nothing a person decided is overwritten by a re-run.
    - **A fact is grounded or it is not a fact.** Every extracted value points to the line it was read from. Ungrounded values become review cards instead.
    - **Measure, don't trust reputations.** Engines are chosen per line kind by CER/WER on held-out ground truth, and the routing table is a human-edited decision, not a computed artefact.
    - **Machine layers are rebuildable.** Raw scans and human decisions are the only irreplaceable data. Everything else can be recomputed.
    - **Local first.** The pipeline runs offline. A remote LLM is optional and goes through any OpenAI-compatible endpoint you configure.

## Where to go next

| Page | What you will find |
|---|---|
| [Quick start](quickstart.md) | A whole round on a tiny fictitious archive: init, add, status, run, review. |
| [Pipeline](pipeline.md) | Every stage as a diagram: what goes in, what comes out, where a person confirms, and the data model. |
| [Plots of land](land.md) | From contracts and registers to the history of each plot, old map sheets over the modern map, a page for the family. |
| [Case study](case-study.md) | The family archive metrikon grew out of: 788 scanned pages, 30,317 text lines, and what was measured on the way. |
| [Comparison](comparison.md) | A neutral comparison with Transkribus, eScriptorium (Kraken), Loghi and DeepHoard, and when to use which. |
| [Deployment](DEPLOY.md) | Single machine, hub + worker, safe exposure of the review site, backups. |
| [Training HTR](TRAINING.md) | Fine-tuning a LoRA adapter on lines your reviewers corrected, and measuring it against its base. |

## Project links

- Source code and issues: [github.com/kshchuk/metrikon](https://github.com/kshchuk/metrikon)
- Instructions for AI agents: [AGENTS.md](https://github.com/kshchuk/metrikon/blob/main/AGENTS.md) and [skills/](https://github.com/kshchuk/metrikon/tree/main/skills)
- Licence: AGPL-3.0-or-later, with commercial licences on request. Dependencies keep their own licences (PyMuPDF and Gramps Web are AGPL-3.0 as well).
- Pretrained LoRA adapters: three public adapters on Hugging Face, described in the [case study](case-study.md#what-was-fine-tuned) and in [Training HTR](TRAINING.md).
