# metrikon for agents

metrikon turns scans of parish registers and family papers into a family tree in which every fact points to
the line it was read from. Python 3.11+, one package (`metrikon/`), SQLite, a command line, a small web site
for reviewers. Start with [README.md](README.md) and [docs/pipeline.md](docs/pipeline.md).

There are two kinds of work here. To **run** metrikon on somebody's archive, take the matching skill below. To
**change** metrikon, read on.

## Set up and test

```bash
uv venv --python 3.11 && uv pip install -e '.[all,dev]'
.venv/bin/pytest                                     # under a minute; no network, no models
.venv/bin/ruff check --select E9,F63,F7,F82 .        # what CI enforces
```

Try things on an invented archive, in a folder outside the repository:

```bash
.venv/bin/metrikon init /tmp/demo --languages pl,la,de,uk
.venv/bin/python examples/make_synthetic_archive.py --out /tmp/demo/synthetic.zip
.venv/bin/metrikon -C /tmp/demo add /tmp/demo/synthetic.zip
.venv/bin/metrikon -C /tmp/demo run
```

Without `-C`, a command started in this repository takes the repository itself for the project. Never test on a
real archive: use a copy with `METRIKON_DB`.

## Rules that matter when you change code

1. **Human decisions win.** `review_decision` is only added to. Never overwrite rows with `engine = 'human'` or
   `curated:*`, `origin = 'human'`, `source = 'human'`. Every stage must be safe to run again.
2. **A fact is grounded or it is not a fact.** No line, no fact: make a review card.
3. **Machine layers are rebuildable, but not free.** Deleting or replacing a `document`, `sheet`, `seg_line` or
   `person_mention` takes everything below it, human text and decisions included (`ON DELETE CASCADE`). Change
   only the rows that differ.
4. **Measure.** An engine, a threshold or a model changes with numbers on held-out lines, next to the change.
5. **Local first.** Nothing leaves the machine unless the owner configured it. No provider by name in the code.
6. **Nothing archive-specific in code.** Families, villages, languages and spellings are configuration.
7. **Design: SOLID, KISS, YAGNI.** New and changed code is object-oriented: one class has one responsibility,
   dependencies are passed in, new behaviour is a new class and not another branch in an old one. Patterns only
   where they solve a problem that exists; no classes, layers or parameters for later. A pure helper may stay a
   small function. Older modules are functions and are not rewritten just for this. Worked example:
   `metrikon/land/` (exporters, rules, unit systems). Details in
   [CONTRIBUTING.md](CONTRIBUTING.md#code-design).
8. Heavy imports go inside the command. `metrikon --help` works with the base install, and `metrikon job claim`
   prints nothing but its answer.

Comments say why, not what. Lines up to 100 characters. Docs, `metrikon.example.toml` and
[CHANGELOG.md](CHANGELOG.md) (under `Unreleased`) change together with behaviour.

## Privacy

The repository is public, the archives are not. No scan, crop, name, village, document id, coordinate or log
line of a real archive in code, tests, docs, commits or issues. Examples use invented people (Jan Nowak, Piotr Kowal,
Example Village). Found something real? Say so at once and do not copy it.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/) in English: `feat(htr): add Kurrent engine`,
`fix: keep reviewer decisions when re-running stitching`. Types `feat`, `fix`, `docs`, `refactor`, `test`,
`chore`; the scope is a module. Pull request titles look the same, one change per pull request.

## Skills

Instructions for the jobs that need judgement. Read the one that fits before you begin.

| Skill | For |
|---|---|
| [run-archive](skills/run-archive/SKILL.md) | from scans to the tree: order of work, what to redo after a change, when to stop for people |
| [review-with-people](skills/review-with-people/SKILL.md) | which cards, how many, for whom, and how answers take effect |
| [choose-reading-engines](skills/choose-reading-engines/SKILL.md) | ground truth, reading the bench, routing, when to fine-tune |
| [resolve-identities](skills/resolve-identities/SKILL.md) | one person or namesakes, false joins, what the family says |
| [plan-archive-research](skills/plan-archive-research/SKILL.md) | which record next, in which archive, how to ask for it |
| [trace-land](skills/trace-land/SKILL.md) | the plots of a family: from contracts to a history, a map page and the tree |
| [locate-plot](skills/locate-plot/SKILL.md) | narrowing down where a plot was |
| [forest-age](skills/forest-age/SKILL.md) | when forest grew over a field |
| [old-houses-on-maps](skills/old-houses-on-maps/SKILL.md) | house marks on old map sheets |
| [publish-to-gramps](skills/publish-to-gramps/SKILL.md) | updating Gramps Web without losing what people wrote there |
| [share-safely](skills/share-safely/SKILL.md) | what may leave the machine or the family, blurring, books |
| [extend-metrikon](skills/extend-metrikon/SKILL.md) | a new language, script, engine, source, plugin |
