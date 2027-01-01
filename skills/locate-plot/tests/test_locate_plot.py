"""The scripts on invented parcels with a known answer. Run: pytest skills/locate-plot/tests"""
import csv
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import decoys
import numbering

LAT, LON = 50.0, 20.0
K = np.array([111_320 * np.cos(np.radians(LAT)), 111_200])


def write(file, header, rows):
    with open(file, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


@pytest.fixture
def village(tmp_path):
    """An uneven net of 8 x 8 four-cornered parcels of about 3 ha."""
    rng = np.random.default_rng(5)
    net = np.stack(np.meshgrid(np.arange(9) * 160., np.arange(9) * 200.), -1)
    net += rng.normal(0, 32, net.shape)
    rings = [np.array([net[j, i], net[j, i + 1], net[j + 1, i + 1], net[j + 1, i]])
             for j in range(8) for i in range(8)]
    features = [{"type": "Feature", "properties": {"id": f"p{n}"}, "geometry": {
        "type": "Polygon", "coordinates": [[list(c / K + [LON, LAT]) for c in [*r, r[0]]]]}}
        for n, r in enumerate(rings)]
    (tmp_path / "parcels.geojson").write_text(json.dumps({"features": features}))
    return tmp_path, rings


def run(folder, outline, capsys):
    write(folder / "o.csv", ("x", "y"), outline)
    decoys.main([str(folder / "o.csv"), str(folder / "parcels.geojson"), "--north", "known",
                 "--decoys", "39"])
    return capsys.readouterr().out


def test_surveyed_outline_is_found(village, capsys):
    folder, rings = village
    out = run(folder, decoys.Outline(rings[27]).turned(4).points, capsys)
    assert out.splitlines()[1].endswith("p27")
    assert "worth naming together with a second, independent clue" in out


def test_outline_from_elsewhere_proves_nothing(village, capsys):
    folder, _ = village
    out = run(folder, np.array([[0, 0], [150, 0], [180, 200], [-10, 190.]]), capsys)
    assert "worth naming" not in out


def test_decoys_keep_size_and_style():
    real = decoys.Outline(np.array([[0, 0], [150, -15], [190, 90], [165, 240], [60, 262],
                                    [-20, 130]], float))
    wrong = decoys.DecoyMaker(real, north_known=False).make(1)
    assert wrong.area == pytest.approx(real.area, rel=1e-6)
    assert not wrong.crosses_itself
    assert decoys.Outline(np.array([[0, 0], [1, 1], [1, 0], [0, 1.]])).crosses_itself


def test_weight_and_chance_of_a_fit():
    good = decoys.Verdict(decoys=99, as_good=0, parcels_as_good=0)
    assert good.weight == pytest.approx(100) and good.probability > 0.95
    bad = decoys.Verdict(decoys=99, as_good=79, parcels_as_good=199)
    assert "says nothing" in str(bad) and bad.probability == pytest.approx(0.2)


def test_numbers_that_follow_the_ground(tmp_path, capsys):
    rows = [(n, LAT + (n // 20) * 0.004, LON + (n % 20) * 0.001) for n in range(1, 200, 7)]
    write(tmp_path / "k.csv", ("number", "lat", "lon"), rows)
    numbering.main([str(tmp_path / "k.csv"), "100/2"])
    out = capsys.readouterr().out
    assert "100/2: around 50.0166, 20.0171" in out and "next to 99 and 106, 1031 m" in out


def test_numbers_without_order_are_refused(tmp_path, capsys):
    rng = np.random.default_rng(6)
    rows = [(n, LAT + rng.uniform(0, .05), LON + rng.uniform(0, .05)) for n in range(1, 31)]
    write(tmp_path / "k.csv", ("number", "lat", "lon"), rows)
    numbering.main([str(tmp_path / "k.csv"), "12"])
    assert "do not use them" in capsys.readouterr().out
