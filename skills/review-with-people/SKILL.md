---
name: review-with-people
description: Plan and run review rounds in metrikon so that people's limited time has the largest effect. Use when filling or sorting the review queue, when asked which cards or how many to create, when inviting or briefing reviewers, when the queue is too long or people skip cards, or when answers must take effect in texts, facts and the tree.
---

# Review with people

Goal: each hour of a reviewer removes the most mistakes from the tree, and every answer takes effect.

The site hands out the most important open card by itself. You decide **which cards exist, how many, and in
which order the rounds go**.

## Rounds, in this order

An early mistake spoils everything built on it, so finish one round before you create cards of the next.

| Round | Cards | Made by | Why now |
|---|---|---|---|
| 1. Sheets | stitching, duplicates; orientation once `segment` has run | `metrikon run` | a wrong join mixes two documents |
| 2. Classes | script, language, type | `metrikon run`, at most 120 at a time | the class picks the engine for the whole sheet |
| 3. Yardstick | lines without a draft | `metrikon blocks --eval-unseen <class>` | without it engines cannot be compared |
| 4. Text | blocks with a draft | `metrikon blocks --groups <class> --blocks 5` | training lines, and correct names |
| 5. Facts | rejected values, by sheet | `metrikon fact-cards` | only values the machine could not place on the page |
| 6. People | surnames, same person, namesakes in the tree, deceased but acting, year of a document | `metrikon identity --cards` | needs correct names and years |
| 7. Wording | rejected modern spellings | `metrikon layers --cards` | changes only reading comfort. Last, or never |

## How many

- Create what will be answered in the next sitting or two, not everything you can: a queue of thousands
  stops people. Roughly, a class card takes seconds, a block of 12 lines several minutes, an identity
  card a minute or two.
- Classes: the contradictions and the lowest confidence come first by themselves. The next `run` brings
  the next ones.
- Text: prefer blocks to single lines. Choose documents that name the family, and lines on which two engines
  disagree. Correcting tax receipts line by line brings little to a tree.
- Identity: surname cards before person cards. One answer "these are one surname" settles many pairs.

## Who answers what

- The reading of a letter needs someone who knows the script. Who a person was needs someone from the
  family. Say so when you hand out links, because the queue does not separate them.
- One personal link per person: `metrikon invite add "Anna Kowalska"`. The name signs the decisions, and a
  decision of a relative is evidence in itself. `--owner` also lets a person stop jobs and manage invites.
- Yourself: `metrikon serve --dev-user <name>`. Others:
  [Deployment](../../docs/DEPLOY.md#exposing-the-review-ui-safely).

Tell reviewers:

1. Type the line exactly as written: old spelling, abbreviations and mistakes included. No translation.
2. `[?]` for what cannot be read. "Don't know" is a good answer; the card stays for someone else.
3. In identity cards compare the father's name, the years and the house number before the surname.
4. What the family remembers goes into the comment.
5. A wrong answer can be corrected: go back to the card, the latest answer counts.

## How answers take effect

Text, surname and fact answers work at once. For everything else `metrikon run` after the round is enough:
it applies sheets, classes, orientation and identity, and runs what became due. What was *built on* a
changed text is listed under "After a change" in [run-archive](../run-archive/SKILL.md).

An answer is never lost: decisions are only added, and the latest one counts. That holds for joined
sheets too: "different" after "same sheet" takes the sheet apart at the next `run`. What was read on the joined
image goes with it, so look at `metrikon status` before you run. If an answer seems to have no
effect, look for a later one on the same card (also a later "don't know", which sets it aside), or for a
stage that has not run yet.

## You are not a reviewer

- **Never answer cards in a person's name**, and never write into `review_decision`. Adding a question is
  allowed ([ask_same.py](../resolve-identities/ask_same.py) does it for two persons). If the owner wants a
  model to answer evaluation cards, that is `metrikon cloud --answer-blocks`, signed as the model.
- You may prepare: open the scan, say what you see and how sure you are, and let the person click.
- If people always answer one kind of card the same way, say so and propose a setting
  (for example `[identity] receipt_payers`, `[classify] filename_types`).

## Before you say "done"

- `metrikon status` shows the open cards; you know what kind they are and why they stay open.
- After `metrikon run` you checked two or three answers in the result: the class, the line, the person.
- The reviewers were told what their work changed. They come back for that.

Typical mistakes: identity cards while surnames are still misread; only cards with drafts, so that nothing
can be measured; treating "don't know" as unfinished work.
