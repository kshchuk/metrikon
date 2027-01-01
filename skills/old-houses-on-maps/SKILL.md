---
name: old-houses-on-maps
description: Find the house marks on an old map sheet and tell which of them stand where there is no building today, with measured precision and recall. Use when asked where old houses, farms or hamlets stood, which of them disappeared, to list the buildings of a scanned map as points, or to compare an old map with OpenStreetMap or building footprints. Does not say whose house it was.
---

# Old houses on a map sheet

Goal: a list of points "a house was drawn here", checked by eye, each with "a building stands near it today",
"maybe gone" or "gone", and the error of the map next to it.

What the map does **not** say: whose house it was; whether every house was drawn (on small scales one mark can
stand for a farm with three buildings, and huts, barns and poor houses were often left out); in which year
between survey and printing it stood. Never connect a mark with a family because it is near their field. A name
needs a paper: a house number with a plan, a cadastral map, or somebody who remembers.

## By hand or by program

Under about 150 houses a person is as fast as the program. **Look at every tile anyway** and use the program as a
second reader that shows what you missed; one round of settings is enough. In our own case the finished list had
about 140 houses; the program had found about half of them, some 70 were added and 14 removed by hand. For hundreds of
houses, or several sheets of one series, the program pays off, and the list is still checked by eye.

Paths are relative to this folder; metrikon's `.venv/bin/python` has the libraries the scripts need.

## 1. How does this sheet draw a house?

1. Read the legend of the series; if there is none, compare twenty marks and write down what you take for a house. Filled, hollow, half filled, with a yard around it, red for stone, black for
   wood. Church, mill, inn, shelter and ruin have their own signs: decide whether you want them.
2. Measure. A mark of 0.8 mm at 300 dpi is 0.8 / 25.4 x 300 = 9 pixels. **You need 10 pixels at least**; scan
   again at 600 dpi or enlarge twice with `cv2.INTER_CUBIC`.
3. What the mark covers on the ground: millimetres x scale / 1000. At 1:100 000 it covers 80 m, at 1:25 000
   20 m, at 1:2880 the house is drawn in its true size. Half of this is part of the error in step 5.
4. Work on the sheet `metrikon land build` has laid straight (`data/export/land/maps/<id>.jpg` and `.json`), so
   that pixels can be turned into coordinates later. For a sheet straightened elsewhere write the `.json` yourself:
   `{"result": {"bounds": [south, west, north, east], "width": 2400, "height": 1800}}`.

## 2. Mark the test box

Choose a box with 30-40 houses: some in the village, some lonely, one place name, a road, rocks or relief
shading. Write `x,y,kind`: **every** house in the box (`house`), and 10-20 things that only look like one
(`other`): letters (the middle of each), crosses, bridges, rock ticks, road ticks, mile stones, single trees. A mark
belongs to the box when its middle is inside. A house you forget counts later as a false find, so go over the box twice, in enlarged tiles.

## 3. The loop

**Filled marks that stand free:** by size and shape.

```
python scripts/detect.py sheet.jpg --marks marks.csv --measure
python scripts/detect.py sheet.jpg --marks marks.csv --box 400,300,1600,1200 --area 70,260 --aspect 1.9
```

`--measure` prints what your examples measure and proposes settings from them. Then run, read the misses (each
with the condition that refused it) and the false finds, change **one** setting, run again.

| Setting | Meaning | Set it from |
|---|---|---|
| `--dark`, `--chroma` | how black and how colourless ink is | the darkness level most houses are measured at |
| `--cut` | lines up to this width are cut off the mark | wider than a road line, narrower than half a house |
| `--area` | pixels | 0.7 x the small ones, 1.4 x the large ones |
| `--solidity` | share of the convex hull; letters and ticks are low | just below the worst house |
| `--rect` | share of the smallest box around it; a full circle has 0.79, so dots pass | just below the worst house |
| `--aspect` | length to width; bridges and dashes are long | just above the longest house |

**Hollow or half-filled marks, or marks that touch roads:** size and shape do not work, and no setting will
save them. Learn from the examples:

```
python scripts/learn.py sheet.jpg --marks marks.csv --box 400,300,1600,1200 --symbol 14
```

It prints precision and recall for several limits, learned on one half of the box and tested on the other. Take
the limit that still finds nearly everything, even if only one find in four is a house: throwing out is quick,
finding a missed one is not. `--keep <limit>` then searches the whole sheet.

If you have found points in another way, `scripts/score.py found.csv marks.csv` gives the same numbers.

Both search the whole sheet; the box only limits the counting.

**Enough** when recall in the box is 0.9 and precision 0.8 by shape (0.25 is fine by learning), or when two
rounds brought nothing. Do not tune further on the same box. For a second sheet, or paper of another tone, mark
a second box and see whether the numbers hold.

What to expect: on drawn test sheets `detect.py` with the proposed settings found 0.94-1.00 of the houses at
precision 0.89-0.97. On a real 1:100 000 sheet with half-filled squares it found 0.4 at precision 0.08, and
`learn.py` 0.95 at 0.26.

## 4. Look at every find

Not optional. Go over the sheet in tiles of about 800 x 600 pixels, enlarged twice, with the finds drawn on
them; remove what is no house, add what was missed. Keep your changes in two small files (`x,y`), `add.csv` and
`remove.csv`, and apply them to every new `found.csv` (a find within 8 pixels of a removed point goes out); write
the result to `checked.csv`. Otherwise the next run
loses them. Report how many you added
and removed: this is the real quality of the program.

## 5. What stands there today?

1. Get today's buildings from **two** sources: each of them misses some, most often small wooden houses under
   trees. With one source only, say so in the answer. Addresses, licences and code: [references/modern-buildings.md](references/modern-buildings.md).
2. **First the shift, then the error.** Measure on 8 known things (church, bridge, mouth of a stream; not those
   used for fitting, not roads) how far east and north the true place lies from where the sheet shows it.
   - They mostly point the same way: the median is the **shift** of the sheet. Put it into `shift` in
     `land.toml` and build again, or pass it as `--shift east,north`. Never both.
   - What is left after the shift: take the second largest distance, **plus** half the long side of the mark on the
     ground. This is
     the `--error`. Without removing the shift the error is two or three times too large and hardly
     anything is "gone".
3. `python scripts/compare.py checked.csv modern.csv --map data/export/land/maps/survey1880.json --error 40`
   (plus `--shift` if the map was not built again).

It calls a house "gone" beyond **twice** the error, "maybe gone" between one and two. Then it moves your points
away at random and looks again:

- 54 % near a building, 8 % by chance: the comparison means something.
- 54 % and 45 % by chance: a dense village. "A building stands there" then proves nothing; only "gone" counts.
- If it reports that a shift would bring many more houses together, go back to 2. The known things decide, never
  the houses: a shift chosen *because* the houses fit better finds houses that are not there.

Look at each "gone" on a current aerial picture: a ruin, a terrace, old fruit trees are worth a note. If you have
no picture, say that this was not done.

## Symptom and setting

| You see | Change |
|---|---|
| "nothing dark here" at many houses | `--dark 46,54,62`; brown or grey ink: higher `--chroma` |
| "grown together with something larger" | lower `--dark`, larger `--cut`; still many: `learn.py` |
| refused for solidity or rect, mark looks fine | too few pixels: enlarge the sheet; or `--soft` lower |
| letters are found | narrower `--area`, higher `--solidity`; or remove them by hand, they stand in rows |
| bridges and road ticks are found | lower `--aspect`; larger `--cut` |
| good in the box, bad elsewhere | another tone of paper there: second box, own settings for that part |
| `learn.py`: both halves bad | fewer than 30 good examples, wrong `--symbol`, or two kinds of mark mixed |
| all houses "gone" | sheet shifted, or latitude and longitude exchanged |

## Stop

- You cannot tell a house from a letter yourself at full enlargement: leave it out and say so.
- The error is larger than the distance between neighbouring houses: no single house can be identified, only
  "about so many houses in this part".
- The question is *whose* house: this map cannot answer it. Go on with
  [plan-archive-research](../plan-archive-research/SKILL.md): cadastral map, house numbers, registers.

## Say it honestly

"House on the map of 1933. Nearest building today about 150 m away. The mark is a symbol; the true place may be
up to 60 m from it." Distances of single
houses are rounded to 10 m.

For the whole sheet: "127 marks; 48 have no building within 80 m today, 17 are doubtful, 62 have one; by chance 7 %
would have one." Count "gone" and "maybe gone" separately. "Gone" means: not in today's two
sources, farther than twice the error; not: burnt, deported or sold.
