---
name: trace-land
description: Turn contracts, inheritance decrees, land-register extracts and tax papers of a metrikon archive into the history of each family plot, a map page and places in Gramps Web, with `metrikon land`. Use when asked what land the family had, how it came and where it went, who sold what to whom, how large it was, to fill or correct config/land.toml, or to build, explain or update the land page.
---

# Trace the land of a family

Goal: for each plot, who had it from when to when, by which paper, and as much about its place as the papers
really say. Every step compared with its scan.

The commands, the file format and the map sheets are described in [Plots of land](../../docs/land.md). This is
about what the commands cannot decide. To see a finished example, run `examples/make_land_example.py`.

## Order of work

1. **Is the archive ready?** `draft` works from `facts` in contracts, inheritance papers and register extracts.
   Documents with the wrong type or unread lines are missing without a word. Check the types of the land
   papers and that `facts` has run ([run-archive](../run-archive/SKILL.md)). Set `[land] units` and the years.
2. **`metrikon land draft`** writes `data/export/land/draft.toml`. Count the plots against the land papers you
   know of.
3. **Compare every step with the scan**, oldest first, and move it to `config/land.toml`. Settle each line in
   `check`, then delete it. Only a person, or you with the scan in front of you, may set `checked = true`. Never
   set it because the text looks sensible.
4. **Join and split plots** (below).
5. **`metrikon land check`** after every ten steps or so. Errors must go. Each warning is a question to the
   papers.
6. **Places last.** `certainty` is `field` if the papers name a field, otherwise `unknown`. For more, use
   [locate-plot](../locate-plot/SKILL.md).
7. **`metrikon land build`**, open `data/export/land/index.html`, read two stories aloud to somebody.
8. Into the tree, if the owner wants it: `deploy/gramps-web/add_land.sh --dry-run`, then without it
   ([publish-to-gramps](../publish-to-gramps/SKILL.md)).

Later papers: run `draft` again. It proposes only documents `land.toml` does not name yet.

## One event or several

One step is one *event*, not one paper. A sale leaves a contract, a copy, a decree of the court that enters it
in the register, and a receipt for the fee. They become **one step with several `documents`**. The date is the
day of the contract; the day of the entry goes into `note`.

Two steps, even in one paper: an inheritance divided among children and a sale by one of them; a sale and the
lease back.

## One plot or several

- The parcel number with its commune is the identity of a plot, the name of a field is not. The same number in
  another commune is another plot.
- `101` is later divided into `101/1` and `101/2`: one plot until the division, then two. Write a step
  `division` and say in `note` what became of it.
- A register **folio** is a property, often of many parcels. A contract about the folio does not say which
  parcels were meant; say so. A parcel can move to another folio without changing its owner.
- Numbers changed when the land was surveyed anew. Join an old and a new number only if a paper names both.
- No number: join two papers only if the size *and* two neighbours agree. Otherwise two plots, with a note.

## Reading the papers

- **A share is not a size.** "One third of two quarters of the folio" goes into `what`, in words. Do not
  calculate hectares from it.
- **Size** as the paper writes it, in `size`. The same word differs by country and time, and the seller
  rounded. If two papers disagree, keep both, and do not average.
- **Who gives and who receives** is what the machine mixes up most. Look at the verbs: "sells", "has bought
  from". In decrees the dead person gives, the heirs receive.
- **Neighbours are the best evidence** for the place, and for joining papers. Write all of them, with the side
  (north, east) if given.
- A tax book or a later register may keep the name of a dead owner. It proves the land stayed in the family, not
  that he was alive.
- House numbers were given anew. A number joins two papers only when they are close in time.
- Write a name in `from` and `to` as the paper has it, in the basic form. Whether two Jan Nowaks are one is a
  question for [resolve-identities](../resolve-identities/SKILL.md).

## What warnings usually mean

| Warning | Look for |
|---|---|
| gives the plot, but no earlier paper says this person had it | a lost inheritance (most often), a wife who sells with her husband, giver and receiver exchanged, two plots joined by mistake |
| parcel is also in another plot | one plot described twice, or a division without its step |
| size is not understood | another system of units, or a misread word |
| document is not in the archive | a typing mistake in the id. Copy ids from the draft |

Do not invent a step to silence a warning. A missing inheritance is an item for
[plan-archive-research](../plan-archive-research/SKILL.md).

## Where land went out of the family

Owners ask this most. Go through the plots and look at the last step: a receiver outside the family; or the
papers just stop. In the second case say "the papers end in 1930", not "lost". Collective farms, exchanges and
new surveys broke the line in many countries, and today's cadastre seldom leads back to the old number.

## Before you say "done"

- `metrikon land check`: 0 errors. Every warning that is left is explained in a `note` or told to the owner.
- No plot is `exact` or `likely` without a reason in `where` that a stranger would accept.
- In the page: every story reads in order of time, and each step names its paper.
- Tell the owner: plots, steps, how many are compared with the scan, what is missing, what you assumed.
- The page names real owners and prices: it stays in the family ([share-safely](../share-safely/SKILL.md)).
