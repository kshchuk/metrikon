# Today's buildings: sources, licences, code

Checked on the providers' pages on 2027-01-01.

| Source | Where | What to know | Licence and credit |
|---|---|---|---|
| [OpenStreetMap](https://www.openstreetmap.org/copyright) | world | drawn by volunteers; a village is either nearly complete or nearly empty | ODbL; credit OpenStreetMap and say that the data is under the ODbL |
| [Microsoft building footprints](https://github.com/microsoft/GlobalMLBuildingFootprints) | world, with gaps | found by a program on pictures since 2014; in Europe it finds 86 % of the buildings, 94 % of its finds are right (the makers' numbers) | CDLA Permissive 2.0 |
| [Google Open Buildings v3](https://sites.research.google/gr/open-buildings/) | Africa, South and South-East Asia, Latin America, Caribbean; **not Europe** | confidence from 0.65 up, thresholds per tile are given | CC BY 4.0 or ODbL |

An official building register or a cadastral map with buildings, where it is open, is better than all three.

OpenStreetMap is asked through [Overpass](https://wiki.openstreetmap.org/wiki/Overpass_API); the page lists the
public servers and their rules. Ask once for your rectangle and keep the file. Order of the rectangle: south,
west, north, east. The address of the Microsoft index contains a date and changes: take the current one from
their page. Your request tells these servers which region you look at.

```python
import csv, gzip, io, json, math, urllib.parse, urllib.request

SHEET = json.load(open("data/export/land/maps/survey1880.json"))["result"]
south, west, north, east = SHEET["bounds"]
AGENT = {"User-Agent": "old-map-comparison"}


def get(url, data=None):
    return urllib.request.urlopen(urllib.request.Request(url, data, AGENT), timeout=180).read()


query = f'[out:json][timeout:90];nwr["building"]({south},{west},{north},{east});out center;'
answer = json.loads(get("https://overpass-api.de/api/interpreter",
                        urllib.parse.urlencode({"data": query}).encode()))
osm = [(e.get("lat") or e["center"]["lat"], e.get("lon") or e["center"]["lon"])
       for e in answer["elements"]]


def quadkey(lat, lon, zoom=9):              # the map tile, as the index names it
    n = 2 ** zoom
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return "".join(str((x >> i & 1) + 2 * (y >> i & 1)) for i in range(zoom - 1, -1, -1))


INDEX = "https://bfppub.blob.core.windows.net/%24web/2026-11-12/dataset-links.csv"
tiles = {quadkey(a, b) for a in (south, north) for b in (west, east)}
found = []
for row in csv.DictReader(io.StringIO(get(INDEX).decode())):
    if row["QuadKey"] in tiles:             # near a border the same tile exists for two countries
        for line in gzip.decompress(get(row["Url"])).decode().splitlines():
            ring = json.loads(line)["geometry"]["coordinates"][0][:-1]
            lon, lat = (sum(v) / len(ring) for v in zip(*ring))
            if south < lat < north and west < lon < east:
                found.append((lat, lon))

with open("modern.csv", "w", newline="") as f:
    csv.writer(f).writerows([("lat", "lon"), *osm, *found])
print(len(osm), "from OpenStreetMap,", len(found), "from the picture analysis")
```

The same building comes from both sources. For "how far is the nearest one" this does no harm.
