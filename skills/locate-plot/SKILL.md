---
name: locate-plot
description: Narrow down where a plot of land or a house from old papers was, decide how sure the place is (exact, likely, field or unknown in land.toml), and test every claim against deliberately wrong alternatives before it goes on a map. Use when a contract gives parcel numbers, a sketch, neighbours, a field name, a house number or a distance and someone asks where it was, when an old outline seems to fit a modern parcel, or before setting certainty above "field".
---

# Where was this plot

Goal: the honest answer to "where", with its evidence. Most old papers allow "in this field" and no more, and
that is a good answer. A marker on a map looks like knowledge, and the family will drive there.

**The rule: no place without a control.** Whatever seems to point to a place, ask how often a wrong place would
have passed the same test. If you have not counted, you have a guess.

Paths below are relative to this folder. The scripts need numpy and OpenCV: metrikon's `.venv/bin/python` has them.

## Evidence, strongest first

| Evidence | Can prove | Cannot |
|---|---|---|
| The owner or a neighbour points at it on the map | the place, if they knew it themselves | what *their grandmother* said about the shape |
| Cadastral map with the number on it | outline and place, as good as the sheet is laid | that the number meant the same in another year or survey |
| Paper that ties it to a fixed thing ("by the chapel, along the stream") | one side of it | the rest of the outline |
| Two named neighbours whose place is known | the gap between them | anything, if the neighbours had several plots |
| Field name | the field | its borders: names wander and are written over empty space on maps |
| Numbers of the same series with known place | an area of some hundred metres to kilometres; measured below | a point |
| House number | nothing, before you know which numbering and that near numbers are near houses | a field far from the house |
| Shape or size that fits a modern parcel | little: see below | usually anything |
| Distance in a letter | a ring, if it is precise | round numbers are politeness, not measurement |

Ask the owner **first**. In our case two sentences from the owner settled what a day of computing had not. If you cannot
ask now, put the questions into your report and go on.

## Order of work

1. Collect from `land.toml` and the scans everything about the plot: numbers *with commune and year*, size,
   sides, neighbours with direction, field, distances, sketches. Mark what is read and what is guessed.
2. Ask the owner: known fields, chapels, the school, who remembers. Send a map with three questions, not
   thirty. Write the answer, the person and the date into `where`.
3. Fix the anchors yourself: church, school, mill. Check each on **two** maps. Village labels in public maps
   are set by hand: ours was several kilometres off, and every distance from it was worthless.
4. Cadastral map: if one exists, everything below is a stopgap. Look for it before computing. Some are online
   ([Czech lands](https://ags.cuzk.gov.cz/archiv/),
   [Upper Austria](https://www.doris.at/themen/basiskarten/pdf/Detailinfo_Urmappe.pdf),
   [Galicia, partly](https://maps.geshergalicia.org/)), most must be asked for:
   [plan-archive-research](../plan-archive-research/SKILL.md).
5. Field names and neighbours. Look for the name on all old sheets, in every spelling and alphabet. Write the
   centre of the lettering as `[[areas]]`, with a radius that covers the lettering and the slope it stands
   on; if in doubt the larger one.
6. Number order (below), then shape (below), each with its control.
7. Write down the result, also the negative one: what was compared, how many decoys, what came out.

## The control: what a finding weighs

Weight = chance of such a fit if the place is right / share of wrong alternatives that fit at least as well.

- If 60-96 % of wrong shapes fit as well, as in our case, the weight is about 1. The finding says nothing,
  however good it looks.
- Words, by convention: **1-3 nothing, about 10 a hint, 20 and more worth naming.** On invented parcels the best
  fit was right in 0 of 31 cases up to weight 3, in 7 of 25 between 3 and 20, in 27 of 34 from 20 on. So even 20
  needs a second clue: 20 and another 5 make 100, and that is a place one may name.
- **Count the places you searched.** 250 fields, all equally likely: 1 to 249. A test that 5 % of wrong *fields*
  pass has weight 20: 20 to 249, or 7 %. A dozen wrong fields passed as well. That is why "the best of 261" proves
  nothing. (`decoys.py` gives every decoy the whole search, so there the number is already counted.)
- **Multiply weights only of independent clues.** Size and outline of one sketch are one clue. So are two
  papers of which one copies the other.
- **Every variant you tried is one more chance to be fooled.** Three versions of the outline and two search areas:
  divide the weight by 6. Above three variants take `--decoys 999`, otherwise no weight can survive it.

Decoys for your own method: at least 39, better 99; same size and style; the same freedom (turns, shifts, search
area, settings); made before you see the result. For a distance or a description the decoys are *other places*:
count how many parcels (for a house: houses) pass the same test.

**Where to look next:** where an answer would change most for the effort. An enquiry is worth making only if some
possible answer would change `certainty`. And a search that found nothing lowers a place only as far as the search
would have found it: "not on the map" means little when the map shows half of the houses.

## Number order

In many cadastres the numbers were given along a walk, so near numbers are near plots. In the Austrian one the
walk went field by field from the village outwards; building parcels are a separate series. Rules and sources:
[references/austrian-numbers.md](references/austrian-numbers.md).

Collect parcels of the same commune *and survey* whose place is known, 8 at least, better 20, spread over the
numbers. Then `python scripts/numbering.py known.csv 131 164/2` (`number,lat,lon`):

- It asks whether number neighbours are closer than in a random order. If not, it refuses. Do not argue.
- It hides each known parcel, guesses it from the others and prints the error. **This error is your radius**,
  not the one you would like; it holds in about four of five cases. Where the two known numbers around yours lie
  far apart, the walk jumped between them and the radius is half their distance.
- As a second clue for a shape: weight = parcels of similar size in the whole area / those of them inside the
  radius. If the parcel found by shape lies outside, the clues contradict each other.

The same test works for house numbers, which often follow the order of building or registration, not the street.
Put the house number into the column `number`.
Houses were renumbered, and the tax office may have had its own numbers: a number counts only with its year and
its book.

## Shape

An outline with measured sides can be laid over modern parcels (or over field edges on an old map). It always
fits somewhere.

`python scripts/decoys.py outline.csv parcels.geojson --north known --decoys 99`

It gives wrong outlines (same size, number of corners, length and bulk; other sides and angles; the real one
turned or mirrored) the same search, and prints their share, the weight, and the chance that the best parcel is
the right one. Add `--mirror` when the drawing was traced from the back or you do not know from which side.

- Weight below 20: do not show the best fit to anybody, it stays in people's heads.
- Corners must be known well. On invented parcels about 200 m long the right one came first in nearly all cases
  with an error of 2 to 8 m, in about half with 15 m. A pencil sketch is worse than 15 m. An outline from nowhere
  still reached weight 20 in one of ten.
- The old borders must still exist. Where land was collectivised, exchanged or surveyed anew, ask first whether
  they do; if nobody knows, a shape alone never goes above `unknown`.

## How we fooled ourselves

- A shape that fitted one modern parcel in size and form. It was in another field.
- A letter gave a round number of kilometres to the school. A dozen houses were at that distance. The real
  house, shown later by the owner, was a quarter nearer. Take a distance from a letter as a ring from two thirds to
  one and a half times the number; then see how many places are left.
- Changing the search area after seeing the first result. That is one more variant; count it.

## Writing it into land.toml

| You have | `certainty` | Also fill |
|---|---|---|
| somebody who knew the place pointed at it, or the number read on a cadastral map laid with an error below half the width of the plot | `exact` | `at` or `outline` |
| two independent clues pointing to the same place, weights multiplied 100 or more, the weaker one at least 2 (it may support a strong clue, never replace one) | `likely` | `at` and `radius`: the error of the clue that gives the point (number order: as printed; a parcel found by shape: half its length) |
| a field or hamlet named by a paper and found on a map | `field` | `area`; no `at` |
| number order alone, one clue without a second, or nothing | `unknown` | the area in words, in `where` |

`where` says how it is known, in words a stranger can check: "Field named in the contract of 1904; name found on
the map of 1880. Shape compared with 200 modern parcels, 40 of 99 wrong shapes fit as well: not used." Then
`metrikon land check`.

## Symptom and next step

| You see | Do |
|---|---|
| best fit is good, second best nearly as good | nothing found; look for a clue that separates the two |
| decoys fit as well | outline too simple or too rough: measured sides instead of the sketch, or give up shape |
| real outline fits worse than the decoys | wrong size (check the unit), mirrored tracing, north wrong |
| number order refused | two surveys or two communes mixed; building and land parcels mixed; a wrong anchor |
| two clues contradict | one is about another plot or year. Keep both in `note`, certainty goes down |
| everything hangs on one anchor | check the anchor on a second map |

## Stop

Stop and write to an archive when the owner has been asked, names and numbers are used, and the next step would be
another threshold or another variant of the same outline. More computing on the same
facts only raises the chance of a false hit. Name the sheet and the numbers you need
([plan-archive-research](../plan-archive-research/SKILL.md)); one sheet of the cadastral map ends the question.
