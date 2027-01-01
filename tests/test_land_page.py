"""The land page, plots.csv and plots.geojson: what is shown, and above all what is not.

Invented people and places; no network and no browser.
"""
import base64
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
from itertools import pairwise
from pathlib import Path

os.environ.setdefault("METRIKON_CONFIG",
                      str(Path(tempfile.gettempdir()) / "metrikon-no-such-config.toml"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon.books import labels as book_labels
from metrikon.land import labels, page
from metrikon.land.export import WarpedMap
from metrikon.land.model import CERTAINTY, KINDS, Area, Land, LandError, Plot, Step
from metrikon.land.units import UnitSystem

UNITS = UnitSystem.named("austrian")
EVIL = '</script><script>alert(1)</script> @@data@@ <img src=x onerror="alert(2)">'
SQUARE = [(50.0, 20.0), (50.0, 20.1), (50.1, 20.1), (50.1, 20.0)]     # counterclockwise
MAP = WarpedMap(id="survey", title="Survey map", year="1880", source="A & B <office>", note="",
                file="maps/survey.jpg", bounds=(49.9, 19.9, 50.2, 20.2), width=10, height=10,
                residual_m=12.4)


def build(land, out, lang="en", maps=(), tiles=()):
    """The page and the data inside it."""
    file = page.PageExporter(labels.table(lang), UNITS, list(tiles)).export(land, list(maps), out)
    text = file.read_text(encoding="utf-8")
    inside = re.search(r'<script type="application/json" id="data">(.*?)</script>', text, re.DOTALL)
    return text, json.loads(inside.group(1))


def geojson(land, out):
    return json.loads(page.GeoJsonExporter(UNITS).export(land, [], out).read_text("utf-8"))


def table(land, out, lang="en"):
    file = page.CsvExporter(labels.table(lang), UNITS).export(land, [], out)
    with file.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f, delimiter=";" if lang == "uk" else ","))


# ------------------------------------------------------------ a guess never looks like knowledge

@pytest.mark.parametrize("certainty", CERTAINTY)
def test_only_known_places_get_coordinates(certainty, tmp_path):
    plot = Plot(id="p1", title="Meadow", certainty=certainty, at=(50.123456, 20.654321), radius=321)
    text, data = build(Land(plots=[plot]), tmp_path)
    features = geojson(Land(plots=[plot]), tmp_path)["features"]
    if certainty in ("exact", "likely"):
        assert data["plots"][0]["drawing"]["at"] == [50.123456, 20.654321]
        assert features[0]["geometry"] == {"type": "Point", "coordinates": [20.654321, 50.123456]}
        assert features[0]["properties"]["certainty"] == certainty
    else:
        assert data["plots"][0]["drawing"] is None and features == []
        assert "50.123456" not in text and "321" not in json.dumps(data)


def test_distance_belongs_to_likely_places_only():
    likely = page.Drawing.of(Plot(id="p", certainty="likely", at=(50, 20), radius=300))
    exact = page.Drawing.of(Plot(id="p", certainty="exact", at=(50, 20), radius=300))
    assert (likely.radius, exact.radius) == (300, None)


def test_two_corners_are_no_outline():
    assert page.Drawing.of(Plot(id="p", certainty="exact", outline=SQUARE[:2])) is None


def test_page_says_why_a_plot_is_not_on_the_map(tmp_path):
    land = Land(areas=[Area("hill", "Hillside", (50, 20))], plots=[
        Plot(id="unknown", area="hill"),
        Plot(id="field", certainty="field", area="hill"),
        Plot(id="nowhere", certainty="field"),
        Plot(id="undrawn", certainty="exact", area="hill"),
        Plot(id="likely", certainty="likely", at=(50, 20), radius=300,
             where="Next to the chapel.")])
    _, data = build(land, tmp_path)
    plots = {p["id"]: p for p in data["plots"]}
    assert "not on the map" in plots["unknown"]["where"][0]
    assert "only the field: Hillside" in plots["field"]["where"][0]
    assert "not on the map" in plots["nowhere"]["where"][0]
    assert "Nobody has marked it" in plots["undrawn"]["where"][0]
    assert "300 m" in plots["likely"]["where"][0]
    assert plots["likely"]["where"][1] == "Next to the chapel."
    # The name of the field is all the map may show, and for an unknown place not even that.
    assert {i for i, p in plots.items() if p["named"]} == {"field", "undrawn"}


# ------------------------------------------------------------ the page

def test_names_from_files_stay_text(tmp_path):
    land = Land(title=EVIL, about=EVIL, areas=[Area("a", EVIL, (50, 20), note=EVIL)], plots=[
        Plot(id="p1", title=EVIL, area="a", people=[EVIL], note=EVIL, where=EVIL,
             steps=[Step(what=EVIL, giver=[EVIL], receiver=[EVIL], check=[EVIL], note=EVIL)])])
    text, data = build(land, tmp_path, maps=[MAP])
    assert data["title"] == data["plots"][0]["title"] == data["plots"][0]["people"][0] == EVIL
    assert "<script>alert" not in text and "<img" not in text
    assert text.count("</script>") == 3                     # the data, Leaflet, the page
    assert data["sheets"][0]["attribution"] == "A &amp; B &lt;office&gt;"
    template = (Path(page.__file__).parent / "page.html").read_text("utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", template)


def test_everything_is_inside_the_file(tmp_path):
    text, _ = build(Land(title="Land of the Nowak family"), tmp_path)
    assert '<meta name="robots" content="noindex' in text
    assert "<title>Land of the Nowak family</title>" in text
    assert "Leaflet 1.9.4" in text and "BSD 2-Clause License" in text
    assert not re.search(r"<link|<script[^>]+src=|@import|url\(['\"]?http", text)
    assert "sourceMappingURL" not in text and "@@" not in text


def test_leaflet_is_the_published_one():
    """Hashes of leaflet@1.9.4 in the npm registry."""
    for name, published in (("leaflet.js", "20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="),
                            ("leaflet.css", "p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=")):
        data = (Path(page.__file__).parent / "vendor" / name).read_bytes()
        assert base64.b64encode(hashlib.sha256(data).digest()).decode() == published


def test_story_of_a_plot(tmp_path):
    steps = [Step(date="../1863", kind="register", receiver=["Jan Nowak"], checked=True),
             Step(date="1904-12-13", kind="sale", giver=["Jan Nowak"], receiver=["Piotr Kowal"],
                  size="300 sążni", price="600 crowns", neighbours=["Anna Wrona", "the brook"],
                  documents=["contracts/1904"], check=["the price is hard to read"]),
             Step(date="soon", kind="other")]
    plot = Plot(id="p1", title="Meadow", parcels=["101/1", "102"], size="14 morgów 1050 sążni",
                steps=steps)
    _, data = build(Land(plots=[plot]), tmp_path)
    story = data["plots"][0]
    assert story["years"] == "1863–1904"
    assert ["Size", "14 morgów 1050 sążni = 8.43 ha"] in story["facts"]
    first, sale, odd = story["steps"]
    assert (first["date"], first["kind"], first["checked"]) == (
        "before 1863", "Entry in the land register", True)
    assert (sale["from"], sale["to"]) == ("Jan Nowak", "Piotr Kowal")
    assert sale["rows"] == [["Size", "300 sążni = 10.8 ares"], ["Price", "600 crowns"],
                            ["Neighbours", "Anna Wrona; the brook"],
                            ["Document", "contracts/1904"]]
    assert sale["doubts"] == ["the price is hard to read"] and not sale["checked"]
    assert odd["date"] == "soon"


def test_old_maps_say_how_far_they_are_off(tmp_path):
    _, data = build(Land(), tmp_path, maps=[MAP])
    sheet = data["sheets"][0]
    assert sheet["title"] == "Survey map, 1880" and sheet["file"] == "maps/survey.jpg"
    assert sheet["bounds"] == [[49.9, 19.9], [50.2, 20.2]]
    assert any("12 m" in n for n in sheet["notes"])


def test_background_maps(tmp_path):
    _, data = build(Land(), tmp_path)
    assert ["opentopomap" in t["url"] for t in data["tiles"]] == [True]
    own = {"title": "Mine", "url": "https://tiles.example/{z}/{x}/{y}.png",
           "attribution": "&copy; <a href='https://x.example'>X & Y</a>"}
    _, data = build(Land(), tmp_path, tiles=[own])
    assert [(t["title"], t["attribution"]) for t in data["tiles"]] == [("Mine", "© X &amp; Y")]
    with pytest.raises(LandError):
        build(Land(), tmp_path, tiles=[{"title": "no address"}])


def test_ukrainian_page(tmp_path):
    plot = Plot(id="p1", title="Сіножать", size="14 morgów 1050 sążni", steps=[Step(date="1904~")])
    text, data = build(Land(plots=[plot]), tmp_path, lang="uk")
    assert '<html lang="uk">' in text and data["title"] == "Земля родини"
    assert data["plots"][0]["size"] == "8,43 га"
    assert data["plots"][0]["steps"][0]["date"] == "бл. 1904"


# ------------------------------------------------------------ plots.geojson and plots.csv

@pytest.mark.parametrize("outline", [SQUARE, SQUARE[::-1], [*SQUARE, SQUARE[0]]])
def test_geojson_ring_is_closed_and_counterclockwise(outline, tmp_path):
    plot = Plot(id="p1", certainty="exact", outline=outline)
    (ring,) = geojson(Land(plots=[plot]), tmp_path)["features"][0]["geometry"]["coordinates"]
    assert ring[0] == ring[-1] and len(ring) == 5
    assert sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(ring)) > 0
    assert {tuple(p) for p in ring} == {(lon, lat) for lat, lon in SQUARE}


def test_csv_has_a_row_per_step(tmp_path):
    land = Land(areas=[Area("hill", "Hillside", (50, 20))], plots=[
        Plot(id="p1", title="Meadow", area="hill", size="1 ha", certainty="field", steps=[
            Step(date="1884-05-20", kind="sale", giver=["Nowak, Jan", "Anna"], checked=True),
            Step(date="1904", kind="gift", note="=1+1")]),
        Plot(id="p2", title="Nobody knows", note="from a letter")])
    rows = table(land, tmp_path)
    assert (tmp_path / "plots.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    assert [r["Id"] for r in rows] == ["p1", "p1", "p2"]
    assert (rows[0]["Date"], rows[0]["Year"], rows[0]["From"]) == (
        "20.05.1884", "1884", "Nowak, Jan; Anna")
    assert rows[0]["How well the place is known"] == "only the field is known"
    assert [r["Compared with the scan"] for r in rows] == ["yes", "no", ""]
    assert rows[1]["Note"] == "'=1+1"                       # text, not a formula
    assert rows[2]["Event"] == "" and rows[2]["Note on the plot"] == "from a letter"
    assert table(land, tmp_path, "uk")[0]["Площа, га"] == "1,0000"


# ------------------------------------------------------------ labels

def flat(t: dict, path: str = "") -> dict[str, str]:
    return {k: v for key, value in t.items() for k, v in (
        flat(value, f"{path}{key}.") if isinstance(value, dict) else {path + key: value}).items()}


def test_both_languages_are_complete():
    en, uk = flat(labels.EN), flat(labels.UK)
    assert en.keys() == uk.keys()
    for key in en:
        assert set(re.findall(r"{\w+}", en[key])) == set(re.findall(r"{\w+}", uk[key])), key
    assert set(labels.EN["kinds"]) == set(KINDS)
    assert set(labels.EN["certainty"]) == set(CERTAINTY)
    assert not set(labels.EN) & set(book_labels.EN)         # one dictionary holds both


def test_page_asks_only_for_words_that_exist():
    template = (Path(page.__file__).parent / "page.html").read_text("utf-8")
    assert set(re.findall(r"\bwords\.(\w+)", template)) <= set(labels.EN["page"])


def test_unknown_language_falls_back_to_english():
    t = labels.table("xx")
    assert t["lang"] == "en" and t["kinds"]["sale"] == "Sale" and "date_prefix" in t
