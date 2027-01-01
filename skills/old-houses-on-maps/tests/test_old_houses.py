"""The scripts on drawn maps with a known answer. Run: pytest skills/old-houses-on-maps/tests"""
import csv
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import compare
import detect
import learn
import score


def write(file, header, rows):
    with open(file, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def read(file):
    with open(file, newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture
def sheet(tmp_path):
    """48 houses (black, or half filled) on a grid with some play, plus letters and crosses."""
    def draw(half):
        rng = np.random.default_rng(3)
        img = np.full((620, 820, 3), (190, 215, 228), np.uint8)
        houses = []
        for i in range(8):
            for j in range(6):
                x, y = 60 + i * 100 + rng.integers(-15, 15), 60 + j * 100 + rng.integers(-15, 15)
                box = cv2.boxPoints(((float(x), float(y)), (11, 15), float(rng.uniform(0, 90))))
                if half:
                    cv2.polylines(img, [box.round().astype(int)], True, (35, 35, 35), 2)
                    cv2.fillPoly(img, [np.array([box[0], box[1], box[2]]).round().astype(int)],
                                 (35, 35, 35))
                    cv2.line(img, (int(x) - 40, int(y) + 8), (int(x) + 40, int(y) + 9),
                             (35, 35, 35), 3)           # the road it stands on
                else:
                    cv2.fillPoly(img, [box.round().astype(int)], (35, 35, 35))
                houses.append((int(x), int(y), "house"))
        for i in range(7):
            cv2.putText(img, "Aw", (95 + i * 100, 112), cv2.FONT_HERSHEY_COMPLEX, 1, (35,) * 3, 2)
            cv2.drawMarker(img, (110 + i * 100, 310), (35,) * 3, cv2.MARKER_CROSS, 16, 3)
        cv2.imwrite(str(tmp_path / "sheet.png"), cv2.GaussianBlur(img, (0, 0), 0.7))
        write(tmp_path / "marks.csv", ("x", "y", "kind"), houses)
        return tmp_path
    return draw


def test_detect_by_size_and_shape(sheet, capsys):
    folder = sheet(half=False)
    base = [str(folder / "sheet.png"), "--marks", str(folder / "marks.csv")]
    detect.main([*base, "--measure"])
    assert "proposed from 48 houses" in capsys.readouterr().out
    detect.main([*base, "--area", "90,280", "--out", str(folder / "found")])
    result = score.Comparison(score.read_points(folder / "found.csv"),
                              score.read_points(folder / "marks.csv"), 8)
    assert len(result.missed) <= 2 and len(result.false) <= 2


def test_learn_finds_half_filled_marks_on_a_road(sheet, capsys):
    folder = sheet(half=True)
    learn.main([str(folder / "sheet.png"), "--marks", str(folder / "marks.csv"), "--symbol", "14",
                "--box", "0,0,820,620", "--keep", "0.5", "--out", str(folder / "l")])
    assert "learned on one half" in capsys.readouterr().out
    result = score.Comparison(score.read_points(folder / "l.csv"),
                              score.read_points(folder / "marks.csv"), 8)
    assert result.hits >= 45


def test_a_find_counts_for_one_house_only():
    two = [score.Point(0, 0), score.Point(3, 0)]
    result = score.Comparison([score.Point(1, 0)], two, 5)
    assert result.hits == 1 and result.missed == [two[1]] and not result.false


def test_pixels_of_a_sheet_laid_straight():
    sheet = compare.Sheet((49.0, 20.0, 50.0, 21.0), 1000, 1000)
    assert sheet.place(-0.5, -0.5) == pytest.approx((50, 20))
    assert sheet.place(999.5, 999.5) == pytest.approx((49, 21))
    assert 49.501 < sheet.place(499.5, 499.5)[0] < 49.505   # the middle of the image, not of 49-50


def test_compare_sees_a_shifted_sheet(tmp_path, capsys):
    rng = np.random.default_rng(4)
    old = np.stack([50 + rng.uniform(0, .03, 60), 20 + rng.uniform(0, .05, 60)], 1)
    new = old[:40] + [80 / 111_200, 0]              # two thirds still stand, drawn 80 m too far south
    write(tmp_path / "old.csv", ("lat", "lon"), old)
    write(tmp_path / "new.csv", ("lat", "lon"), new)
    args = [str(tmp_path / "old.csv"), str(tmp_path / "new.csv"), "--error", "40",
            "--out", str(tmp_path / "c.csv")]
    compare.main(args)
    assert "the sheet may be shifted" in capsys.readouterr().out
    compare.main([*args, "--shift", "0,80"])
    status = [r["status"] for r in read(tmp_path / "c.csv")]
    assert status[:40] == [compare.NEAR] * 40
    assert status[40:].count(compare.GONE) >= 15
