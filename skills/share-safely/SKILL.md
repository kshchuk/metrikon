---
name: share-safely
description: Decide what may leave the machine or the family, and prepare it. Use before anything from a metrikon archive is shown, sent, published or uploaded - a screenshot, a scan in an issue or a talk, a book, the land page, a public tree, a trained adapter, a data set, a bug report - before a remote model is switched on, and when documentary books are made or handed over.
---

# Share safely

Goal: living people and the family decide what others see. Once something is out, it cannot be taken back.

Everything metrikon makes is private by default. Publishing is the owner's decision, for each thing, after
seeing exactly what will be seen. You prepare it and ask. You do not publish because it seems harmless.

## What leaves the machine, and when

| Goes out | When | To stop it |
|---|---|---|
| line images, page images, texts, names, dossiers | any command that uses `[cloud]`: `layers`, `facts`, `persons`, `identity` (names), `person-books`, `lineage-books`, `cloud`, `ask`, and `search-index` when it makes embeddings | empty `base_url`, or your own server (ollama, vLLM) as `base_url` |
| names of places | `gedcom` looks up missing coordinates in OpenStreetMap | `[places] geocode = false`, or coordinates in `config/places.csv` |
| which region you look at | background map of the land page | your own `[land] tiles` |
| nothing of the archive | `models --download`, stitching, segmentation, local engines | |

Before the first remote call ask the owner: which provider, where the data goes, whether the provider keeps
it or trains on it, and the budget (`[cloud] budget_usd`). One yes covers that provider and that use, no more.

## Who is protected

- **Living people: nothing** to outsiders. Not the name, not the birth, not a photo, not "the granddaughter of".
  Who has no death in the archive and was born less than about 100 years ago counts as living.
- **People who died recently** and touchy matters (illegitimate birth, suicide, illness, denunciation,
  collaboration, debts): ask the family, however old the paper is.
- **Neighbours and officials** in the papers have descendants too.
- **The archive's terms.** A scan from a state archive may be shown only as its rules allow. Name the archive.
- Exact coordinates of a house or a plot that somebody lives on today are about living people.

## Showing one document in public

1. Ask whether an invented example does the job: `examples/make_synthetic_archive.py`,
   `examples/make_land_example.py`. For bug reports, tests and documentation it always does.
2. If it must be a real one, pick an old document and work on a *copy* of the picture.
3. Cover surnames, house numbers, exact dates of life, plot and folio numbers, signatures, stamps with file
   numbers. Given names and the village may stay if the owner agrees.
4. Cover **in the picture, in the transcription and in the translation**: the three repeat each other.
5. Cover with a solid box. Or blur so strongly that the length of the word is gone: soft blur can be undone.
6. Flatten to a new PNG. No layers, no PDF with text under the box, no metadata, and a file name without a
   surname or a document id.
7. Open the finished file at full size and read all of it, including the edges, the reverse side shining
   through, and browser tabs in a screenshot.

## Books

`metrikon person-books`, `lineage-books`, `directory` and `album` write into `data/export/books/`.

- The life stories are written by a language model from the archive's own records. **Somebody reads each
  story before it is handed over**, with the sources next to it. Look for: a year of a document given as a year
  of life, a namesake's deed, a feeling or a scene nobody recorded, a translation that garbled a name.
- An error in a story is an error in the archive: fix the line, the identity or the testimony, then build
  again. Text edited by hand is lost at the next build. Once the family has read a text and likes it, set
  `[books] keep_texts = true`.
- Start with one: `metrikon person-books --only "Jan Nowak"`. Then the rest, within `budget_tokens`.
- `--publish` puts them into Gramps Web as *private* records. `[books] private = false` only when the family
  has agreed. Check as a guest that they are not visible.
- A printed or sent book is published. Ask about the living people in the last chapters first.

## Models and data sets

An adapter trained on the archive was made from its images and texts. Before you upload one: the archive's
terms, the licence of the base model, the owner's yes. Publish weights and numbers, never the lines. A set of
line images with transcriptions is the archive itself, cut into pieces.

## Git and logs

- The project folder may be a private repository: settings and notes. `data/` stays out.
  `config/land.toml`, `config/places.csv`, `docs/knowledge.md` and `metrikon.toml` name real people and
  places: never in a public repository.
- Nothing from a real archive in the metrikon repository: not in tests, comments, commit messages, examples
  or issues. Log output and error messages contain file names and surnames. Read before you paste.
- If something got out: tell the owner at once, take it down, revoke links and keys, clean the history. In
  that order.

## Before you say "done"

- You looked at the final file or page itself, in the place where it is published, as a stranger sees it.
- The owner saw the same and said yes to this thing and this audience.
- No living person, no address, no key, no path with a name.
