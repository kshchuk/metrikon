---
name: forest-age
description: Find out when forest grew over a field, meadow or farmstead by comparing an old map, satellite scenes since 1984, global forest-change data and canopy height, and draw the result as a map of intervals ("became forest between 1933 and 1985"). Use when asked how old a wood is, whether a plot was open land in some year, how much of a field is overgrown, or to turn the green of a scanned map into a forest layer. Not for the age of single trees.
---

# When did forest grow over the field

Goal: for each place an **interval** between two dated sources, and a list of places where nothing can be said.
Never "the forest is 60 years old": you know when the ground was last seen open and when it was first seen
wooded, nothing between.

No setting here is right for every map. Each step is the same loop: mark places by eye, run, count what came
out right, change **one** setting, run again. The scripts are in `scripts/` (run them with metrikon's
`.venv/bin/python`); each explains itself with `--help`.

## 1. Choose the dates

Take the oldest source that shows forest, one scene from the mid 1980s, one of the last years, and anything
between that closes a long gap. More dates mean more edges that do not fit each other: three to five are enough.

| Source | From | Smallest thing it shows | Note |
|---|---|---|---|
| old map | its survey year, not the year of printing | depends on the scale | forest as tint, tree signs or both |
| declassified spy photographs | 1960-1984 | 1-12 m | grey, not georeferenced, read by eye |
| Landsat 5 and later | 1984 | 30 m | the first one you can classify by itself |
| Global Forest Change | 2000 | 30 m | cover in 2000, year of each later loss |
| canopy height models | today, some places years old | 1-10 m | tall forest or young trees |

Addresses, band names, licences, a tested way to read only your window: [references/data.md](references/data.md).

## 2. One grid

All masks must have the same size and cover the same rectangle. `metrikon land build` lays the old sheet
straight; beside `data/export/land/maps/<id>.jpg` lies `<id>.json` with its bounds. Use this rectangle for
everything, in Web Mercator, 10 m per pixel. `references/data.md` has the code for the satellite side; the mask
of the old map (always made at the full size of the sheet) is brought there with
`cv2.resize(mask, (COLS, ROWS), interpolation=cv2.INTER_AREA) > 127`. Masks: white forest, black open,
grey (128) no data. If sheet and scenes already share a rectangle, this step is done.

## 3. The old map

1. **Look at the sheet first**, at full size, in five places: dark slope, light slope, village, river, margin.
   Say in one sentence how forest is drawn *here*: which tint, which signs, is there an outline of dots. Read
   the legend: orchard, scrub and dwarf pine often share the green, and green is not always forest. On the
   original Austrian cadastral maps [meadows are green and forest is grey](https://www.doris.at/themen/basiskarten/pdf/Detailinfo_Urmappe.pdf).
2. **Mark 20-30 points of forest and 20-30 of open ground** (`x,y,kind` in pixels of the straightened sheet).
   Half of them hard ones: open ground in relief shading, on yellowed paper, near lettering and near green
   river lines; forest on dark slopes, thin strips. Easy marks give a beautiful score and a bad map. Every second
   mark of a kind is kept back for checking, so mix easy and hard ones in the file.
3. **Compare the contrasts:** `python scripts/tint.py sheet.jpg marks.csv --m-per-px 2.5`. The table shows, for
   each smoothing, how well each measure separates the two: `L` lightness, `a` green to red, `b` blue to yellow,
   `b-a` (green *and* yellow, good for a classic green tint), `ink` (share of dark strokes, for maps that show
   forest only by signs), `fit` (the best mixture of them).
   - Take the simplest column within 0.03 of the best. The best column differs from sheet to sheet.
   - `--sigma`: start with the smallest after which the numbers stop rising. Go up while there are holes at tree
     signs and letters, go down when strips and clearings vanish. Never above half the width of your field.
4. **Make the mask** with `--sigma` and `--channel`, and **look at `<out>-view.jpg`** at full size.
   - Check each "wrong at x,y" on the map first. Every second time the mark is wrong, not the mask: correct it.
   - Otherwise add five marks of the kind that failed and go back to 3.
5. `--threshold`: halfway between the marks is the default. Otsu (`--threshold otsu`) finds the *strongest*
   split of the picture, whatever it is: margin and paper, shaded and lit slope, a stain. It also "finds" forest
   on a sheet without any. Trust it only when it agrees with the marks.
6. `--min-ha`: find the smallest patch that the mapmaker clearly drew as forest (own outline, or a sign inside),
   measure it, and take half.

Ready when, on the checking marks, forest and open ground are both right in 0.9 or more, and in the picture you
find no wrong patch larger than the plot you care about.

## 4. A satellite scene

Do not use a fixed NDVI number: it moves with the sensor, the month, the haze and the slope. Let the scene
teach you on places that are certain.

1. **Scene:** full-leaf season, high sun, no cloud over *your* window (the percentage is for the whole scene).
   Same season for all years. Avoid Landsat 7 after 2002, it has gaps in stripes.
2. **Certain places:** forest = cover in 2000 above 85 %, no loss since, canopy above 10 m; open = cover below
   10 %, canopy below 1.5 m. For a scene of the 1980s ask the old map to agree as well. Shrink both masks by a
   pixel, edges are mixed. Code: end of `references/data.md`. Without canopy heights use cover and loss alone and
   say that open land of today may hide young trees. The masks need not be complete, only right. Ground in forest shadow and
   every kind of open land (meadow, field, bare) must be among them.
3. `python scripts/separate.py scene1985.npy --forest sure_forest.png --open sure_open.png --out 1985`. It
   learns on half of the squares and tests on the other half.
4. Look at the result beside the scene as a picture (code in `references/data.md`). "In doubt" are young trees, scrub, gardens: do not read much into them.

Ready at 0.95 or more for both kinds.

## 5. Intervals

`python scripts/intervals.py 1880:old.png:60 1985:1985.png:30 2024:2024.png:30 --m-per-px 10 --inside field.png`

The forest of 2000 is one more date: the mask `cover >= 50`, error 30.

The third number is the **error in metres**, and it decides how honest the map is. Every old map is a little
off, so along each edge a false strip of "new forest" appears. Inside the error nothing is claimed.

- Old map: take 8 things that were *not* used to fit the sheet (church, bridge, mouth of a stream, peak; not roads,
  they moved) and measure how far east and north the true place lies. The median is the shift of the whole sheet. The
  error is the second largest distance that is left after the shift. If the shift is longer than a third of this
  error, put it into `shift` in `land.toml` (metres east and north, from where the sheet shows a thing to where it
  is) and build again, or move the mask by it.
- Satellite and forest data: 30 m, one original pixel, also on a finer grid.

Repeat with the error of the old map 1.5 times larger. A share that changes by more than 5 points hangs on the
error: give it as a range. `--inside` counts one field only; a mask for centre and radius is in `references/data.md`.

## Ours, as one example

A 1:100 000 sheet of the 1930s with relief shading, scanned at about 4 m per pixel: `b`, `b-a` and `fit` were
equally good (0.83-0.87), `a` alone was no better than chance; after correcting four wrong marks, 0.92 of the
forest and all open checking marks were right. Error of the sheet 30-60 m after removing a common shift of over
100 m. On a drawn test sheet with a yellowish forest it was the other way round: `a` 1.00, `b-a` 0.80. Landsat
1985, learned as above: 0.98 and 0.98 on the squares kept back. Shares inside a field moved by up to 20 points
when the field was outlined more widely, so name the outline with every percentage.

## Symptom and setting

| You see | Change |
|---|---|
| all contrasts below 0.8 | marks wrong, or forest is drawn by signs only: look at `ink`; yellowed sheet: cut it into parts and do each with its own marks |
| dark slopes become forest | add open marks on dark slopes; then a column without `L` |
| holes at letters and tree signs | larger `--sigma`, then larger `--min-ha` |
| strips and clearings vanish | smaller `--sigma`, smaller `--min-ha` |
| rivers with a green or blue band become forest | add open marks beside rivers; smaller `--ink-step` |
| forest and open both right on marks, wrong in the picture | marks too easy: add hard ones |
| satellite: shaded slopes become forest | a scene with a higher sun; add shaded open places to the certain ones |
| satellite: green meadows become forest | certain open places have no meadows; or another month |
| thin belts of "new forest" along all old edges | error too small, or the sheet is shifted |
| much "forest again by ..." | the middle date is classified badly; check it before you believe in clearings |
| nearly everything "too close to an old edge" | the sheet is too coarse for a field this small: say so |

## Stop

- Three rounds without gain: keep the best, write its score beside the map, draw the few remaining patches by
  hand on the mask. For one family field this is often faster than another round.
- The plot is narrower than twice the error of the sheet: no statement from that sheet about this plot.
- Marks disagree because you cannot tell forest from scrub yourself: nobody can, take the class "in doubt".

## Say it honestly

- Legend entries are the lines the script prints, with their colours: "became forest between 1933 and 1985". A range of years may
  be added ("so 40 to 90 years ago"), never a single age.
- With the map: the dates and names of all sources, cell size, error, and "narrow belts at forest edges may be
  wrong". Percentages without decimals, with the area they refer to.
- Forest on both ends of a long gap may have been cut and grown again between them. Say "on every date we have".
- Credit lines are an obligation: [references/data.md](references/data.md).
- To show it on the land page, add the coloured picture as one more `[[maps]]` entry whose four `points` are its
  corners ([Plots of land](../../docs/land.md)).
