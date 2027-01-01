---
name: run-archive
description: Take an archive from scans to a family tree with metrikon, or continue one that is half done. Use when asked to add scans, process or continue an archive, explain `metrikon status`, find out why texts, translations, facts or people are missing or out of date, re-read or re-extract after a change, or decide what runs here, on a worker, overnight, or not before a person has looked.
---

# Run an archive

Goal: every document reaches the tree through its checks, nothing a person decided is lost, and the
owner always knows what is waiting for people.

`metrikon run` knows what is due. Your work is the order, the probes before expensive steps, and the
stops where a person must look first.

## Order of work

1. **Look.** `metrikon status`, then `metrikon doctor`. Check the first line of `status`: is this the
   right project? If not, use `metrikon -C <folder> ...`. Tell the owner now which tools and models are
   missing and how large they are. Downloads and installations need a yes, and they decide how far you
   get today.
2. **Protect.** Before anything you have not done on this project before:
   `metrikon snapshot ../<project>-<date>.db`, next to the project folder and not in it. It is a
   consistent copy, safe while the site runs. To experiment, work on a copy with `METRIKON_DB=<copy>`,
   never on the real database.
3. **Add.** `metrikon add --dry-run <paths>` first and compare the number of documents with what the
   owner has. Images of one folder become *one* document; loose single-page scans need
   `--images per-file`. There is no command that regroups documents later.
4. **Sheets and classes.** `metrikon run --until classify`. With a local vision model in ollama,
   `metrikon classify --vlm` settles many of the sheets the cheap layer could not.
5. **Stop for people.** Stitching and class cards come before reading. The class of a sheet chooses the
   engine; a sheet whose script is unknown is read by the print engine, which gives garbage or empty
   lines on handwriting. `metrikon gt` and `blocks` find no lines on such sheets either.
   People answer at `metrikon serve --dev-user <name>`. **Nobody there?** `metrikon run --until segment` is
   still useful, because finding lines does not depend on the class. Look at two sheets: do the lines sit on
   the writing? Then stop. Lines read by the wrong engine are not read again by themselves.
6. **Read.** `metrikon htr --dry-run` shows which engine gets how many lines. Many lines marked
   `fallback` mean step 5 is not finished. Then `metrikon run --until htr`. Which engine to use is a
   job of its own: [choose-reading-engines](../choose-reading-engines/SKILL.md).
7. **Second reading.** `metrikon htr --second`. `run` never does it, and without it Latin-script
   handwriting gets no normalised text and no translation.
8. **Meaning.** Probe first, then run in full:
   `metrikon facts --limit 40`, `metrikon layers --limit 15`, `metrikon persons --limit 20`. Look at
   the share of rejected values and at a few results next to the scan. Fix the reading or the model now.
9. **Cards about meaning.** `metrikon fact-cards`, `metrikon layers --cards`, `metrikon identity --cards`.
10. **Review, then `metrikon run` again.** It applies what people decided, updates the persons and the
    GEDCOM file. Repeat after every round ([review-with-people](../review-with-people/SKILL.md)).
11. `metrikon search-index` after texts changed: `run` builds the index only when it is empty.

Steps 1 to 7 cost machine time. Steps 8 and 9 send text, and for `persons` the page image, to the model in
`[cloud]`, which may be a server of your own. If it is not, ask the owner before the first run
([share-safely](../share-safely/SKILL.md)).

## After a change

`status` counts what is *missing*, not what is *stale*. These need a command:

| What changed | Then |
|---|---|
| people corrected transcriptions | `layers` (takes only changed lines), `facts --reground`: how many facts lost their line; then `facts --reground --drop` and `facts --redo` |
| the engine of a class in `config/router.toml` | `htr --redo --kinds <class>`, `htr --second --kinds <class>`, then as above |
| a new second engine only | `htr --second --redo --kinds <class>` |
| family testimony (`known`) | `gedcom` |
| a new given name, surname or focus family in the settings | `identity --cards`, `gedcom` |
| a split document | `split-sheet`, then `run --until htr` |

`facts --redo` asks the model about every sheet again. Estimate it from the probe and say it first.

## What not to do

- **`persons --redo` is allowed, but read what it prints.** A mention that is found again on its line keeps its
  number, so "same", "different" and the anchors of `known` stay. One that people decided about and the model
  overlooks this time is kept and listed: look at those sheets. Correct the reading first all the same, the
  better text is the reason to read again. Snapshot before.
- **No edits in machine tables** to fix a value. The next run brings the error back. Answer the card,
  correct the class or the line in the review site, or use `known`.
- No guessing for the owner. An unanswered card is a correct state of the archive.

## Numbers that do not reach zero

`facts`, `persons` and `layers` also count what they refuse: types without a schema (photo, map, song,
"other", "unknown"), print read only by Tesseract, handwriting on which two engines disagree. If the
number stays the same after a successful run, it is not work left. `metrikon facts --dry-run` and
`metrikon layers --dry-run` show what qualifies. A sheet stays without a translation when less than half
of its text is reliable.

## Where and when

- One machine: run the commands directly. With a hub: `metrikon run --queue-heavy` on the hub queues
  `templates`, `segment` and `htr`; `metrikon job list` shows them. Never compute on the hub's live
  database file from another machine.
- Long steps are resumable, so an interrupted one is simply started again. Give the owner a time from the
  probe (lines per second times lines left) and put steps of more than an hour into the night.
- A stage that `run` skips needs a tool. `metrikon doctor` says which and how to get it. `layers` and
  `facts` can also use a local ollama model when called directly; `run` waits for `[cloud]`.

## Before you say "done"

If you stopped for people or for a missing tool, say "waiting", not "done", and name exactly what you wait
for. Otherwise:

- `metrikon status`: nothing due that has its tools; open cards named with their number.
- `metrikon htr --dry-run`: 0 lines to run.
- Five documents of different types opened in the review site (`metrikon serve`): text, facts and people
  match the scan.
- Tell the owner: documents and sheets, lines read, facts, persons, open cards, what was skipped and why.

More: [Pipeline](../../docs/pipeline.md), [Quick start](../../docs/quickstart.md),
[Deployment](../../docs/DEPLOY.md).
