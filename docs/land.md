# Plots of land

Family papers are full of land: contracts, inheritance decrees, register extracts, tax books. `metrikon land` turns them into the history of each plot and puts the plots on a map, as exactly as the papers allow and no more exactly than that.

```bash
metrikon land draft     # what the archive says about land, as a file to correct
metrikon land check     # contradictions and gaps in what you kept
metrikon land build     # map page, tables, places for Gramps Web
```

Try it without an archive, on an invented village:

```bash
python examples/make_land_example.py
metrikon land build --file examples/land-example/land.toml --out /tmp/land
```

![The land page: the story of a plot on the left, the plot on an old map sheet on the right (invented example)](assets/land-page.jpg)

## From facts to a history

`draft` reads the facts that `metrikon facts` found in contracts, inheritance papers and land registers (seller, buyer, parcel number, size, price, neighbours, date), adds register folio numbers from the text, and groups documents that speak of the same parcel. The result is `data/export/land/draft.toml`. Every doubt is written next to the step it belongs to, and nothing in the draft counts as checked.

A person compares each step with the scan and moves what is right into `config/land.toml`. No command ever changes that file. The next `draft` proposes only documents the file does not mention yet.

```toml
title = "Land of the Nowak family"

[[areas]]                       # a field or hamlet the papers name
id = "hillside"
name = "Hillside"
at = [49.45, 21.35]             # always latitude, longitude
radius = 600                    # metres

[[plots]]
id = "p101"
title = "The inherited meadow"
parcels = ["101/1", "102"]
register = ["40"]
size = "3 morgs 200 sążni"      # as the papers write it
area = "hillside"
certainty = "field"
where = "The contract of 1904 names the field and two neighbours."

[[plots.steps]]
date = "1904-12-13"
kind = "sale"
from = ["Jan Nowak"]
to = ["Piotr Kowal"]
what = "the eastern half"
price = "345 crowns"
documents = ["contracts/1904"]
checked = true                  # compared with the scan
```

**Dates** follow [EDTF](https://www.loc.gov/standards/datetime/): `1904-12-13`, `1904-12`, `1904`, `1904~` (about), `1843/1845` (between), `../1863` (before), `1863/..` (after).

**Kinds**: `sale`, `gift`, `inheritance`, `dowry`, `exchange`, `lease`, `division`, `register`, `court`, `mortgage`, `building`, `demolition`, `other`.

**Sizes** are turned into hectares by `[land] units` in `metrikon.toml`. The same word meant different things: an Austrian morg (Joch) is 0.575 ha, a Polish one 0.560 ha, a Prussian one 0.255 ha. Known systems: `austrian`, `polish`, `prussian`, `russian`.

## How sure is the place

Most old contracts name a field and the neighbours, never a point. A marker on a map looks like knowledge, so `certainty` decides what is drawn:

| certainty | what you know | on the map |
|---|---|---|
| `exact` | the place itself: a cadastral map, or someone who remembers it | point or outline |
| `likely` | one place is far more probable than others, and you can say why | dashed circle |
| `field` | only the name of the field or hamlet | the name of the field |
| `unknown` | nothing | nothing; the story says so |

`draft` never goes beyond `field`. Before you set `likely` because a shape or a distance "fits", try the same with deliberately wrong shapes; see the skill [`locate-plot`](https://github.com/kshchuk/metrikon/tree/main/skills/locate-plot).

## Old maps

A scanned map sheet can be laid over the modern map. Give the pixel position of its corners and the coordinates printed there:

```toml
[[maps]]
id = "survey1880"
title = "Survey map 1:25 000"
year = "1880"
file = "../maps/sheet.jpg"      # relative to this file
meridian = "ferro"              # greenwich, ferro, paris, warsaw, pulkovo, or degrees
points = [[120, 95, 49.5, 39.0], [7930, 88, 49.5, 39.1667],
          [7941, 6020, 49.4167, 39.1667], [131, 6027, 49.4167, 39.0]]   # x, y, latitude, longitude
shift = [-120, -115]            # metres east and north
bounds = [49.43, 21.35, 49.48, 21.45]    # south, west, north, east; the part you need
source = "Military Geographical Institute; scan: name of the library"
```

`build` prints how far the worst control point is from where the fit puts it. With exactly four points that number is always 0 and proves nothing, so add a church or a bridge as a fifth.

`shift` corrects the old datum. Lay the map over the modern one, compare streams and crossroads (not roads, they move), and enter the difference. Sheets of one series in one region share nearly the same shift.

## The page

`data/export/land/index.html` opens from disk, with the list of plots, their stories, the old maps with a slider, and two maps side by side. Next to it are `plots.csv` and `plots.geojson`. The background map comes from OpenTopoMap or from the servers in `[land] tiles`; they see which region you look at. Everything else works without a network. The standard OpenStreetMap tiles do not work in a page opened from disk: their server refuses requests that name no site.

!!! warning "Private by default"
    The page names real owners, neighbours and prices. Keep it in the family, or behind a login.

## Gramps Web

```bash
deploy/gramps-web/add_land.sh --dry-run    # rehearsal on a copy of the tree
deploy/gramps-web/add_land.sh
```

Plots and fields become places with the story as a note. Events that cite the same document get the plot as their place if they have none. The script makes a backup, rehearses on a copy and stops if anything is off. Run it again after every change: it updates what it wrote and leaves alone every place a person has edited since.

## Forest and old houses

Two more questions can be answered from maps and satellite images: when forest grew over a field, and where houses stood that are gone. The right settings depend on the map, so metrikon has no command for them, only step-by-step skills for an agent or a patient person: [`forest-age`](https://github.com/kshchuk/metrikon/tree/main/skills/forest-age) and [`old-houses-on-maps`](https://github.com/kshchuk/metrikon/tree/main/skills/old-houses-on-maps).
