# Forest sources: addresses, licences, reading a window

Checked on the providers' pages on 2027-01-01. Look at the linked page again before you publish: versions and
addresses change every year.

| Source | What it holds | Licence and credit |
|---|---|---|
| [CORONA, ARGON, LANYARD](https://www.usgs.gov/centers/eros/science/usgs-eros-archive-declassified-data-declassified-satellite-imagery-1) | photographs 1960-1972, best ground resolution 6-40 ft (ARGON 460 ft) | public domain |
| [KH-7, KH-9 mapping camera](https://www.usgs.gov/centers/eros/science/usgs-eros-archive-declassified-data-declassified-satellite-imagery-2) and [KH-9](https://www.usgs.gov/centers/eros/science/usgs-eros-archive-declassified-data-declassified-satellite-imagery-3) | 1963-1980 (2-4 ft; mapping camera 20-30 ft) and 1971-1984 (2-4 ft) | public domain |
| [Landsat Collection 2 Level-2](https://planetarycomputer.microsoft.com/api/stac/v1/collections/landsat-c2-l2) | 30 m reflectance; [Landsat 5](https://www.usgs.gov/landsat-missions/landsat-5) flew from March 1984 to 2013 | [no restrictions](https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data); "Landsat-5 image [courtesy of the U.S. Geological Survey](https://www.usgs.gov/centers/eros/data-citation)" |
| [Global Forest Change 2000-2025, v1.13](https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13/download.html) | `treecover2000` (0-100 %, plants above 5 m), `lossyear` (0 none, else year minus 2000), `gain` (2000-2012 only); 1 arc-second | CC BY 4.0; "Source: Hansen/UMD/Google/USGS/NASA", cite Hansen et al. 2013 |
| [Canopy Height Maps v2](https://registry.opendata.aws/dataforgood-fb-forestsv2/) (Meta, World Resources Institute, 2026) | height in metres, about 1.2 m; [10 m versions](https://dataforgood-fb-data.s3.amazonaws.com/forests/v2/global/dinov3_global_chm_v2_ml3_10m_mean/README.md) `10m_mean` and `10m_p95`, 255 = no data | CC BY 4.0; cite as the page asks |
| [Global canopy height 2020](https://langnico.github.io/globalcanopyheight/) (ETH Zurich) | 10 m, one year for the whole world, with its uncertainty | CC BY 4.0; cite Lang et al. 2023 |

What the pages warn about, or we ran into:

- **Spy photographs** are free only where a scan exists; others cost a fee per frame. Search "Declassified Data"
  in EarthExplorer. They are not georeferenced: fit them like a map sheet (`[[maps]]`, points). Draw the forest
  by hand, the grey of a wood and of a wet meadow are the same.
- **Global Forest Change:** losses after 2011 were found with another method than the earlier ones, and the makers warn
  of inconsistencies between them. `gain` ends in 2012, and "cover 2000 minus loss" is not the forest of today. Use it for
  the year 2000 and for felled places.
- **Canopy height:** the day of the picture differs within one tile and can be years old (we met 2011).
  `forests/v2/global/dinov3_global_chm_v2_ml3/metadata/<quadkey of level 10>.geojson` in the same bucket has
  `acq_date`. Two height models never show growth: they were made differently. Water is 0 m.
- Trees above 5 m make forest here. Young plantings and dwarf pine are missing in all three global sets.

## Read only your window

The files are cloud-optimised GeoTIFF: a program can fetch the few blocks it needs. Outside metrikon's own
dependencies: `uv pip install rasterio requests` in an environment of its own. Checked with rasterio 1.5; see
[virtual warping](https://rasterio.readthedocs.io/en/stable/topics/virtual-warping.html) and
[WarpedVRT](https://rasterio.readthedocs.io/en/stable/api/rasterio.vrt.html).

```python
import json, math
import numpy as np, rasterio, requests
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

SHEET = json.load(open("data/export/land/maps/survey1880.json"))["result"]
south, west, north, east = SHEET["bounds"]
box = transform_bounds("EPSG:4326", "EPSG:3857", west, south, east, north)
M_PER_PX = 10                       # on the ground; Web Mercator stretches by 1/cos(latitude)
step = M_PER_PX / math.cos(math.radians((south + north) / 2))
COLS, ROWS = round((box[2] - box[0]) / step), round((box[3] - box[1]) / step)
GRID = from_bounds(*box, COLS, ROWS)


def window(url, how=Resampling.bilinear):
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"), rasterio.open(url) as src:
        with WarpedVRT(src, crs="EPSG:3857", transform=GRID, width=COLS, height=ROWS,
                       resampling=how) as v:
            return v.read(1, masked=True)


API = "https://planetarycomputer.microsoft.com/api"


def landsat(years, months=(6, 7, 8, 9), cloud=20):      # years: "1984-01-01/1988-12-31"
    hits = requests.post(f"{API}/stac/v1/search", timeout=60, json={
        "collections": ["landsat-c2-l2"], "bbox": [west, south, east, north], "datetime": years,
        "limit": 500, "query": {"eo:cloud_cover": {"lt": cloud}}}).json()["features"]
    hits = [h for h in hits if int(h["properties"]["datetime"][5:7]) in months]
    return sorted(hits, key=lambda h: h["properties"]["eo:cloud_cover"])


def scene(item):
    token = requests.get(f"{API}/sas/v1/token/landsat-c2-l2", timeout=60).json()["token"]
    href = {k: v["href"] + "?" + token for k, v in item["assets"].items()}
    bands = np.ma.stack([window(href[b]) for b in ("green", "red", "nir08", "swir16", "swir22")])
    qa = window(href["qa_pixel"], Resampling.nearest)
    bad = (qa.filled(1) & 0b111111) > 0     # fill, near cloud, cirrus, cloud, shadow, snow
    out = (bands * 2.75e-5 - 0.2).filled(np.nan).astype(np.float32)     # scale of Collection 2
    out[:, bad] = np.nan
    return out


for item in landsat("1984-01-01/1988-12-31")[:6]:       # clear over the scene is not clear over you
    s = scene(item)
    print(item["id"], item["properties"]["view:sun_elevation"], f"{np.isnan(s[0]).mean():.0%} missing")
```

Keep the scene with the fewest missing pixels and a high sun: `np.save("scene1985.npy", s)`. As a picture, forest
dark green, meadows light green, bare ground pink:
`cv2.imwrite("scene.png", (np.nan_to_num(s[[1, 2, 3]]).transpose(1, 2, 0) * 600).clip(0, 255))`. The months are for
the northern temperate zone.

Forest cover and height, on the same grid (the corner in the file name is the *top left* of a 10 degree tile;
quadkey level 7 for the 10 m heights):

```python
GFC = "https://storage.googleapis.com/earthenginepartners-hansen/GFC-2025-v1.13/Hansen_GFC-2025-v1.13_{}_50N_010E.tif"
cover = window(GFC.format("treecover2000"), Resampling.nearest).filled(0)
loss = window(GFC.format("lossyear"), Resampling.nearest).filled(0)


def quadkey(lat, lon, zoom):
    n = 2 ** zoom
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return "".join(str((x >> i & 1) + 2 * (y >> i & 1)) for i in range(zoom - 1, -1, -1))


CHM = ("https://dataforgood-fb-data.s3.amazonaws.com/forests/v2/global/"
       "dinov3_global_chm_v2_ml3_10m_p95/chm/{}.tif")
height = window(CHM.format(quadkey((south + north) / 2, (west + east) / 2, 7))).filled(0)

import cv2

ring = np.ones((3, 3), np.uint8)                # one pixel less on every side
for name, sure in (("forest", (cover > 85) & (loss == 0) & (height > 10)),
                   ("open", (cover < 10) & (height < 1.5))):
    cv2.imwrite(f"sure_{name}.png", cv2.erode(sure.astype(np.uint8), ring) * 255)
cv2.imwrite("2000.png", (cover >= 50).astype(np.uint8) * 255)
```

Without heights leave the two conditions on `height` out. For a
scene of the 1980s add `& old` and `& ~old`, the mask of the old map. These requests tell the providers which region you look at.

A mask for `--inside`, for a field given as centre and radius in `land.toml`:

```python
x = (lon - west) / (east - west) * COLS
m = lambda v: math.asinh(math.tan(math.radians(v)))
y = (m(north) - m(lat)) / (m(north) - m(south)) * ROWS
field = cv2.circle(np.zeros((ROWS, COLS), np.uint8), (round(x), round(y)), round(radius / M_PER_PX), 255, -1)
```
