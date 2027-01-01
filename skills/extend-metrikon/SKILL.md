---
name: extend-metrikon
description: Add something new to metrikon - a language, script or region, a reading engine, a source of scans, a command or pipeline stage, an export - and choose the smallest way to do it. Use when asked to support other documents or another country, to plug in a model or an online archive, to write a plugin, or to change or review metrikon's own code.
---

# Extend metrikon

Goal: the new thing works, is measured, breaks no human decision, and is as small as it can be.

## Choose the smallest way that is enough

| You need | Way | Where |
|---|---|---|
| other languages, names, places, document types, years | settings of the project | `metrikon.toml`, `config/` |
| a LoRA adapter as an engine | settings | `[htr.adapters]` |
| one more job kind for the worker | settings | `[remote.jobs]` |
| scans from somewhere new (a site, an export format) | a source handler | `metrikon.sources.register` |
| a command, a stage, a tool check | a plugin, a package of its own | [Plugins](../../docs/plugins.md) |
| a new model or engine family | the engine registry | [Adding an HTR engine](../../CONTRIBUTING.md#adding-an-htr-engine) |
| a rule all archives need | the core, by pull request | `metrikon/` |

Try the rows from the top. Something only one archive needs never goes into the core; it becomes a setting or
a plugin. An idea for a new region begins with an issue, as CONTRIBUTING asks.

## A new language or region

Settings first, and they go far:

1. `[archive] languages`, `target_language`, `year_min`, `year_max`. The languages reach the prompts and the
   Tesseract languages.
2. `config/router.toml`: `[fallback] lang_map` and the print classes. Install the Tesseract packs
   (`metrikon doctor` shows which are there).
3. `[identity] name_language` and `given_synonyms`. The built-in tables of given names are Ukrainian. In
   another language every variant you leave out is a person shown twice: start with the 30 most common names.
4. `config/places.csv` with old and modern names; `[classify] filename_types` with the local words for
   receipt, contract, certificate; `[land] units`.
5. Ten to twenty documents through the whole pipeline, then read the result next to the scans.

In the code today, and worth a pull request when you need it: month names for dates (`docyear.py`, `gedcom.py`,
`facts.py`, `land/dates.py`: Polish, German, Ukrainian), words for "minor" and the list of real given names
(`identity.py`), labels of books and plans (`books/labels.py`: English, Ukrainian), the languages and types a
reviewer can choose (`review/tasks.py`).

**A new script** (Hebrew cursive, Glagolitic) is a new line class. It must appear everywhere a class is named:
`grep -rn '"kurrent"' metrikon` lists the places (sampling, bench candidates, fine-tuning groups, choices in the
review site, the prompt of the vision model, text layers), plus the router table. Do them in one change; a class
known to half of the code is read by the fallback without a word.

## A new engine

Order: register, `metrikon models` lists it, measure, route. The rules for reading the numbers are in
[choose-reading-engines](../choose-reading-engines/SKILL.md). An engine that is not better anywhere may still go
in, unrouted. In the pull request: licence, size, languages, CER and WER with the number of lines.

## A plugin

`docs/plugins.md` has a complete example. What is easy to miss:

- `pending(conn)` runs at every `status`: cheap, 0 when done, and safe before your table exists. Count refused
  items as done, or the stage is due forever.
- Import heavy libraries inside the command and print nothing at import: a worker parses the output.
- Your tables are machine layers: rebuildable, filled sheet by sheet, resumable. Questions for people become
  cards in `review_task`, `INSERT OR IGNORE`, one per target.
- Test with `METRIKON_NO_PLUGINS=1` to see whether a problem is yours.

## Rules for the code

- New and changed code is object-oriented by SOLID, KISS and YAGNI, with a design pattern only where the problem
  exists: one class has one responsibility, dependencies are passed in, new behaviour is a new class instead of
  another branch, nothing is built for later. The example is `metrikon/land/` (exporters, rules, unit systems).
  A pure helper may stay a small function, and older modules are not rewritten for this. See
  [CONTRIBUTING](../../CONTRIBUTING.md#code-design).
- **Never `INSERT OR REPLACE` or `DELETE` a parent row** (`document`, `sheet`, `seg_line`, `person_mention`) in
  order to refresh it. `ON DELETE CASCADE` takes the texts, facts and decisions below it. Change only what
  differs.
- Skip rows a person made: `engine = 'human'` or `curated:*`, `origin = 'human'`, `source = 'human'`.
- A value without a line is not a fact. Make it a card.
- Nothing about one family, village or provider in the code.

## Before you say "done"

- A test with invented data, without network or models: first failing, then passing. For anything that writes:
  run it twice and compare the number of rows; run it over a human decision and see that it stays.
- `pytest` and `ruff check --select E9,F63,F7,F82 .` pass. The synthetic archive runs from `add` to `status`.
- Settings are in `DEFAULTS` of `metrikon/config.py` and in `metrikon.example.toml`. Docs and CHANGELOG are
  updated.
- No private data anywhere in the change: [share-safely](../share-safely/SKILL.md).
