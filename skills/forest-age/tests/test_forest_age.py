"""The scripts on drawn maps with a known answer. Run: pytest skills/forest-age/tests"""
import csv
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import intervals
import separate
import tint


@pytest.fixture
def sheet(tmp_path):
    """Yellowish paper, a greener forest in the left half, brown lines and black signs on both."""
    rng = np.random.default_rng(1)
    forest = np.zeros((400, 600), bool)
    forest[60:340, 40:280] = True
    rgb = np.where(forest[..., None], (206, 212, 166), (228, 216, 188)).astype(np.uint8)
    for y in range(10, 400, 14):
        cv2.line(rgb, (0, y), (599, y + 20), (168, 120, 84), 1)
    for x, y in rng.integers(20, 380, (40, 2)):
        cv2.circle(rgb, (int(x * 1.5), int(y)), 4, (60, 60, 50), 1)
    rgb = (rgb + rng.normal(0, 3, (400, 600, 1))).clip(0, 255).astype(np.uint8)
    cv2.imwrite(str(tmp_path / "sheet.png"), rgb[..., ::-1])
    with open(tmp_path / "marks.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["x", "y", "kind"])
        w.writerows([x, y, "forest"] for x in range(60, 270, 40) for y in range(80, 330, 60))
        w.writerows([x, y, "open"] for x in range(310, 590, 50) for y in range(20, 390, 70))
    return tmp_path, forest


def test_tint_finds_the_forest(sheet, capsys):
    folder, forest = sheet
    base = [str(folder / "sheet.png"), str(folder / "marks.csv"), "--m-per-px", "5"]
    tint.main(base)
    assert "sigma px" in capsys.readouterr().out
    tint.main([*base, "--sigma", "4", "--channel", "b-a", "--out", str(folder / "old")])
    mask = cv2.imread(str(folder / "old.png"), cv2.IMREAD_GRAYSCALE) > 127
    assert (mask & forest).sum() / (mask | forest).sum() > 0.93


def test_separate_learns_from_certain_places(tmp_path, capsys):
    rng = np.random.default_rng(2)
    forest = np.zeros((200, 200), bool)
    forest[:, :90] = True
    dark, light = np.array([.04, .03, .24, .12]), np.array([.08, .08, .30, .24])
    scene = np.where(forest, dark[:, None, None], light[:, None, None])
    scene = scene * rng.normal(1, 0.1, scene.shape) * np.linspace(0.8, 1.2, 200)[None, :, None]
    scene[:, :10, :10] = np.nan
    np.save(tmp_path / "scene.npy", scene)
    for name, part in (("f", np.s_[:, 5:60]), ("o", np.s_[:, 120:190])):
        m = np.zeros((200, 200), np.uint8)
        m[part] = 255
        cv2.imwrite(str(tmp_path / f"{name}.png"), m)
    separate.main([str(tmp_path / "scene.npy"), "--forest", str(tmp_path / "f.png"),
                   "--open", str(tmp_path / "o.png"), "--out", str(tmp_path / "out")])
    got = cv2.imread(str(tmp_path / "out.png"), cv2.IMREAD_GRAYSCALE)
    assert (got[:10, :10] == 128).all()
    assert ((got > 200) == forest)[20:].mean() > 0.97


def dated(*masks, error=0):
    """What is said about each pixel, for masks of 1900, 1960, 2000 ..."""
    found = intervals.IntervalMap([intervals.Source(d, m, error if i == 0 else 0) for i, (d, m)
                                   in enumerate(zip(("1900", "1960", "2000"), masks))])
    return np.array(found.legend)[found.classes]


def test_intervals_claims_nothing_inside_the_error():
    old = np.zeros((100, 100), np.uint8)
    old[:, :40] = 255
    later = np.zeros_like(old)
    later[:, :80] = 255                             # 40 columns grew, the first 6 are in doubt
    later[:10, :10] = 0                             # and a corner was cleared
    text = dated(old, later, error=6)
    assert text[50, 20] == "forest on every date since 1900"
    assert text[50, 43] == "forest now, too close to an old edge to say since when"
    assert text[50, 60] == "became forest between 1900 and 1960"
    assert text[50, 95] == "open now, no forest known before"
    assert text[3, 3] == "forest in 1900, open by 1960"


def test_intervals_tells_regrowth_and_missing_data():
    yes, no, blank = (np.full((50, 50), v, np.uint8) for v in (255, 0, 128))
    assert dated(yes, no, yes)[25, 25] == "forest before 1960, open in 1960, forest again by 2000"
    assert dated(no, blank, yes)[25, 25] == "became forest between 1900 and 2000"
    assert dated(no, yes, blank)[25, 25] == "no data for 2000"
