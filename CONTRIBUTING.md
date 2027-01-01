# Contributing to metrikon

Thank you for your interest in metrikon. Bug reports, documentation fixes,
new engines, and support for new languages and regions are all welcome.

## Development setup

metrikon needs Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kshchuk/metrikon && cd metrikon
uv venv --python 3.11 && uv pip install -e '.[all,dev]'
source .venv/bin/activate
```

Run the tests and the linter before opening a pull request:

```bash
pytest                                 # the whole test suite
ruff check .                           # full rule set (see the note below)
ruff check --select E9,F63,F7,F82 .   # the subset CI enforces today
```

The repository ships no scans. To try the pipeline end to end, use the
synthetic archive generator described in the
[Quick start](README.md#quick-start-synthetic-data-2-minutes).

CI currently enforces only the safety-critical ruff rules above (syntax
errors and undefined names). The full rule set still reports findings that are
waiting for a cleanup; please do not add new ones, and do not mix large
formatting changes into a functional pull request.

## Design principles

The [README](README.md#design-principles) explains these in detail. In short:

- **Human decisions win, always.** Reviewer decisions are append-only and are
  re-applied after every machine stage; a re-run never overwrites them.
- **A fact is grounded or it is not a fact.** Every extracted value points to
  the line it was read from; otherwise it becomes a review card.
- **Measure, don't trust reputations.** Engines are chosen per line kind by
  CER/WER on held-out ground truth (`metrikon bench`), and the routing table is
  a human-edited decision.
- **Machine layers are rebuildable.** Only raw scans and human decisions are
  irreplaceable; everything else must be reproducible from them.
- **Local first.** The pipeline runs offline. A remote LLM is optional and
  goes through an OpenAI-compatible endpoint the user configures.

A change that weakens one of these principles needs a strong justification in
the pull request description.

## Code design

New and changed code is object-oriented and kept simple:

- **SOLID.** One class has one responsibility. Dependencies (connection,
  settings, labels) are passed in, not looked up deep inside. New behaviour is
  a new class, not another branch in an old one.
- **KISS.** The plainest thing that works. A value is a small frozen data
  class, and a pure helper may stay a function.
- **YAGNI.** No classes, layers or parameters for something nobody needs yet.
- **Design patterns** only where they solve a problem that exists.

`metrikon/land/` is the worked example: unit systems are value objects, every
check is a `Rule`, every result of `metrikon land build` is an `Exporter`.
Older modules are collections of functions; they are fine as they are and are
not rewritten just for this.

## Adding an HTR engine

1. Register the engine in [`metrikon/htr/engines.py`](metrikon/htr/engines.py),
   and in `metrikon/htr/hf_worker.py` if it is a Hugging Face model. Look at an
   existing engine of the same kind (Tesseract, Kraken, TrOCR, ollama, cloud)
   and follow it. Make sure `metrikon models` lists it and
   `metrikon models --download --repo <engine>` can fetch it, if it is
   downloadable.
2. Measure it on ground truth with `metrikon bench`, for example:

   ```bash
   metrikon bench --engines trocr-pl-metrical,<your-engine> --variants raw
   ```

   Use the "clean" CER (lines no draft engine has seen) and look at WER too:
   for genealogy, whole words such as surnames, dates and places matter more
   than character-level scores. See [docs/TRAINING.md](docs/TRAINING.md).
3. Only if the numbers justify it, route a line kind to the engine in
   [`config/router.example.toml`](config/router.example.toml) (the table you
   copy to `config/router.toml`). Keep the measured numbers and the replaced
   engine next to the change as comments, as the existing entries do.
4. In the pull request, state the model's license, its size, which languages
   and scripts it was measured on, and the CER/WER you obtained. Do not
   commit model weights.

An engine that is not measurably better on some line kind is still welcome as
an optional, unrouted engine.

## Proposing support for a new language or region

Open a "feature request" issue before writing code. Please describe:

- the region, period and languages or scripts (for example Latin cursive,
  Kurrent, Cyrillic cursive, Hebrew, print);
- the kinds of documents (parish registers, civil records, certificates, ...)
  and how their forms are laid out;
- which public models, gazetteers or name dictionaries already exist;
- whether you can provide **synthetic or properly licensed** sample material
  and some hand-corrected ground truth for benchmarking.

Language-specific behaviour should live in configuration (`metrikon.toml`,
the router, the gazetteer) wherever possible, not in code branches.

## Never commit private data

**Never commit scans, crops, databases or datasets derived from private family
documents.** This applies to pull requests, issues, test fixtures, screenshots
and log output. Generated data lives under `data/` and is ignored by git; keep
it there. Tests and examples must use the synthetic archive generator or other
material you are entitled to publish. When reporting a bug, describe the
problem or attach a synthetic reproduction instead of a real page.

If you accidentally pushed private material, tell the maintainers right away so
that it can be removed from the history.

## Commit messages

Write commit messages in English, in the
[Conventional Commits](https://www.conventionalcommits.org/) format:

```
feat(htr): add Kurrent engine for German registers
fix: keep reviewer decisions when re-running stitching
docs: describe the worker setup
chore: bump ruff
```

Common types are `feat`, `fix`, `docs`, `refactor`, `test` and `chore`; the
scope is optional and usually names a module or stage (`htr`, `review`,
`identity`, `gedcom`). Pull request titles follow the same format.

## Pull requests

- Keep a pull request focused on one change.
- Add or update tests; `pytest` must pass.
- Update the documentation and [CHANGELOG.md](CHANGELOG.md) (under
  `Unreleased`) when behaviour changes.
- Fill in the pull request template.

By contributing you agree that your contribution is licensed under the
[GNU Affero General Public License v3.0 or later](LICENSE), like the rest
of the project, and that the author may also license it under other terms,
including commercial licences.

## Українською

Issues та pull request'и українською мовою вітаються. Описувати помилки й
пропозиції можна українською, а повідомлення комітів і заголовки PR —
англійською, за форматом Conventional Commits. Будь ласка, ніколи не додавайте
до репозиторію скани, фрагменти рядків, бази даних чи набори даних із
приватних родинних документів.
