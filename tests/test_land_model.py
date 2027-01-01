"""`metrikon land`: measures, dates, the land file and the rules that check it.

Invented people and places only. Works under pytest and as a script.
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("METRIKON_CONFIG", str(Path(tempfile.gettempdir()) / "no-metrikon.toml"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon.land.check import ArchiveDocumentsRule, LandChecker, default_rules
from metrikon.land.dates import HistoricDate
from metrikon.land.model import Land, LandError, LandFile, Plot, Step
from metrikon.land.names import same_person
from metrikon.land.units import SYSTEMS, UnitSystem, format_area

AUSTRIAN = UnitSystem.named("austrian")
JOCH, FATHOM = AUSTRIAN.parse("1 morg"), 1.896484 ** 2


# ------------------------------------------------------------ units

@pytest.mark.parametrize("text, m2", [
    ("14 morgów 1050 sążni", 14 * JOCH + 1050 * FATHOM),
    ("3 1/2 morga", 3.5 * JOCH), ("3½ morga", 3.5 * JOCH), ("½ morga", JOCH / 2),
    ("2 морги 300 сажнів", 2 * JOCH + 300 * FATHOM),
    ("2 ha 22 a 55 m²", 22255), ("2 ha 22 a 55 m2", 22255), ("2,2255 ha", 22255), ("55 кв. м", 55),
    ("1 050 sążni", 1050 * FATHOM), ("1.050 sążni", 1050 * FATHOM),     # thousands
    ("1050 kw. sążni", 1050 * FATHOM), ("1050 sążni kw.", 1050 * FATHOM),
    ("1050 □ sążni", 1050 * FATHOM), ("1050 □Klafter", 1050 * FATHOM), ("1050 □°", 1050 * FATHOM),
    ("1 Joch 120 Quadratklafter", JOCH + 120 * FATHOM),
])
def test_sizes(text, m2):
    assert AUSTRIAN.parse(text) == pytest.approx(m2, abs=0.05)


@pytest.mark.parametrize("text", [
    None, "", "morg", "14", "kawałek pola", "14 morgów 1050",
    "5 3 morgi",                # not 53
    "r. 1904 2 morgi",          # not 19042
    "2-3 morgi", "1/0 morga", "3 morgi parc. 101",
])
def test_half_a_size_is_no_size(text):
    assert AUSTRIAN.parse(text) is None


def test_one_word_different_countries():
    sizes = {name: s.parse("1 morg") for name, s in SYSTEMS.items() if name != "russian"}
    assert sizes == pytest.approx(
        {"austrian": 5754.64, "polish": 5598.72, "prussian": 2553.22}, abs=0.05)
    assert SYSTEMS["prussian"].parse("3 Morgen 90 □R.") == pytest.approx(3.5 * 2553.22, abs=0.05)
    assert SYSTEMS["russian"].parse("1 десятина") == pytest.approx(10925.4, abs=0.1)
    with pytest.raises(ValueError, match="austrian"):
        UnitSystem.named("martian")


def test_format_area():
    assert [format_area(x) for x in (84341, 2990, 79, None)] == ["8.43 ha", "29.9 a", "79 m²", ""]
    assert format_area(84341, comma=True) == "8,43 ha"


# ------------------------------------------------------------ dates

@pytest.mark.parametrize("text, edtf", [
    ("dnia 20 maja 1884", "1884-05-20"), ("13/12 904", "1904-12-13"), ("6. V. 1910", "1910-05-06"),
    ("20/5/1884", "1884-05-20"), ("1884-05-20", "1884-05-20"), ("den 3. März 1842", "1842-03-03"),
    ("5 січня 1905", "1905-01-05"), ("5 января 1905", "1905-01-05"),
    ("1905 roku, dnia 3 lutego", "1905-02-03"), ("maja 1884", "1884-05"), ("r. 1884", "1884"),
    ("20 maja 1884 i 5 czerwca 1884", "1884-05-20"),        # the first, not the longest month name
    ("5 stycznia 1905 r. L. 12/05", "1905-01-05"),          # a file number after the date
    ("L. 842, dnia 5 maja 1884", "1884-05-05"),             # 842 is the number of the letter
    ("1 i 2 maja 1884", "1884-05-02"),                      # "i" is "and", not January
    ("30/2 1884", "1884"), ("3. 8bris 1790", "1790"),       # better short than wrong
])
def test_date_as_written(text, edtf):
    assert str(HistoricDate.from_text(text, 1700, 1950)) == edtf


def test_year_outside_the_archive_is_a_misread():
    assert HistoricDate.from_text("5 maja 1984", 1700, 1950) is None
    assert HistoricDate.from_text("bez daty", 1700, 1950) is None
    assert HistoricDate.from_text(None, 1700, 1950) is None


@pytest.mark.parametrize("text", ["1904-12-13", "1904-12", "1904", "1904~", "1843/1845", "../1863",
                                  "1863/..", "1904-05/1904"])
def test_edtf_round_trip(text):
    assert str(HistoricDate.parse(text)) == text


@pytest.mark.parametrize("text", ["", "190?", "1904-13", "1904-02-30", "13.12.1904", "1910/1904",
                                  "../..", "/1904"])
def test_not_a_date(text):
    with pytest.raises(ValueError):
        HistoricDate.parse(text)


def test_dates_sort_and_speak():
    dates = ["1863/..", "1862-12-31", "../1863", "1863-02", "1863"]
    assert sorted(dates, key=lambda d: HistoricDate.parse(d).sort_key) == [
        "1862-12-31", "../1863", "1863/..", "1863", "1863-02"]
    words = {"date_prefix": {"BEF": "before ", "AFT": "after ", "ABT": "c. "}}
    human = {d: HistoricDate.parse(d).human(words) for d in (
        "1904-12-13", "../1863", "1904~", "1843/1845")}
    assert list(human.values()) == ["13.12.1904", "before 1863", "c. 1904", "1843–1845"]


# ------------------------------------------------------------ the land file

def _load(tmp_path, text, encoding="utf-8") -> Land:
    file = tmp_path / "land.toml"
    file.write_bytes(text.encode(encoding))
    return LandFile(file).load()


def test_land_file(tmp_path):
    land = _load(tmp_path, """
title = "Land of the Nowak family"
[[areas]]
id = "hillside"
at = [48.2, 24.9]
[[maps]]
id = "sheet"
file = "maps/sheet.jpg"
meridian = "ferro"
points = [[0, 0, 48.25, 42.5], [9, 0, 48.25, 42.6], [9, 9, 48.2, 42.6], [0, 9, 48.2, 42.5]]
[[plots]]
id = "p101"
parcels = "101/1, 102"
area = "hillside"
[[plots.steps]]
date = 1910
price = 200
documents = "contracts/1910"
[[plots.steps]]
date = 1904-12-13
from = "Nowak, Jan"
to = ["Piotr Kowal"]
documents = ["contracts/1904"]
""")
    plot = land.plots[0]
    assert plot.parcels == ["101/1", "102"]
    assert [s.date for s in plot.steps] == ["1904-12-13", "1910"]        # in the order of events
    assert plot.steps[0].giver == ["Nowak, Jan"]
    assert plot.steps[1].price == "200"
    assert land.documents() == {"contracts/1904", "contracts/1910"}
    assert land.area("hillside").name == "hillside" and land.area("elsewhere") is None
    assert land.maps[0].file == (tmp_path / "maps" / "sheet.jpg").resolve()


def test_windows_editors(tmp_path):
    assert _load(tmp_path, '[[plots]]\nid = "p1"\n', "utf-8-sig").plots[0].id == "p1"
    with pytest.raises(LandError, match="UTF-8"):
        _load(tmp_path, '[[plots]]\nid = "p1"\ntitle = "Łąka"\n', "cp1250")


@pytest.mark.parametrize("text, says", [
    ('[[plots]]\nid = "P 1"', "lower-case"),
    ('[[plots]]\nid = "p1"\n[[plots]]\nid = "p1"', "twice"),
    ('[[plots]]\nid = "p1"\nparcel = "101"', "unknown key parcel"),
    ('[[plots]]\nid = "p1"\nat = [48.2]', "expected 2 numbers"),
    ('[[plots]]\nid = "p1"\nat = [148.2, 24.9]', "lat, lon"),
    ('[[plots]]\nid = "p1"\nradius = "600 m"', "radius: expected a number"),
    ('[plots]\nid = "p1"', "double brackets"),
    ('[[plots]]\nid = "p1"\n[plots.steps]\ndate = "1904"', "double brackets"),
    # Any text would count as "yes", also this one.
    ('[[plots]]\nid = "p1"\n[[plots.steps]]\nchecked = "no"', "checked: expected true or false"),
    ('[[maps]]\nid = "m"\nfile = "m.jpg"', "at least 4 points"),
    ('title = "no end', "Unterminated string"),
])
def test_mistakes_are_named(tmp_path, text, says):
    with pytest.raises(LandError, match=says):
        _load(tmp_path, text)


def test_no_file_yet(tmp_path):
    assert not LandFile(tmp_path / "land.toml").exists()
    with pytest.raises(LandError, match="land draft"):
        LandFile(tmp_path / "land.toml").load()


# ------------------------------------------------------------ names

@pytest.mark.parametrize("a, b", [
    ("Jan Nowak", "Jana Nowaka"), ("Jan Nowak", "Nowak Jan"), ("Jan Nowak", "Ян Новак"),
    ("Jan Nowak", "Nowak"), ("Jan Nowak", "J. Nowak"), ("Jan Nowak", "Jan Nowok"),
    ("Jan Nowak", "Jan Nowak syn Piotra"), ("Jan syn Piotra Nowak", "Jan Nowak s. Piotra"),
    ("Maria Nowakowa", "Марія Новак"), ("Maria z Kowalów Nowak", "Maria Kowal"),
    ("Jan Kowalski", "Janowi Kowalskiemu"), ("heirs of Jan Nowak", "Jan Nowak"),
    ("Paweł Kowal", "Pawła Kowala"),
])
def test_same_person(a, b):
    assert same_person(a, b) and same_person(b, a)


@pytest.mark.parametrize("a, b", [
    ("Jan Nowak", "Piotr Nowak"), ("Jana Nowak", "Anna Nowak"), ("Jan Nowak", "Jan Kowal"),
    ("Jan Kowal", "Jan Kowalski"), ("Jan Nowak syn Piotra", "Jan Nowak syn Pawła"),
    ("Jan Nowak syn Piotra", "Piotr Nowak"), ("Jan Nowak", ""), ("Maria Nowak", "Marta Nowak"),
])
def test_different_people(a, b):
    assert not same_person(a, b) and not same_person(b, a)


# ------------------------------------------------------------ the rules

def _problems(land: Land, *extra) -> list[tuple[str, str, str]]:
    found = LandChecker([*default_rules(AUSTRIAN, 1950), *extra]).problems(land)
    return [(p.level, p.where, p.text) for p in found]


def _texts(*steps: Step, **plot) -> list[str]:
    """What is said about one plot, without the "not compared" and "no document" lines."""
    for s in steps:
        s.checked, s.documents = True, s.documents or ["contracts/1"]
    return [t for _, _, t in _problems(Land(plots=[Plot("p1", steps=list(steps), **plot)]))]


def _deal(date, giver, receiver, **more) -> Step:
    return Step(date, more.pop("kind", "sale"), giver, receiver, **more)


def test_a_good_file_has_no_problems():
    assert _texts(_deal("1890-05-01", ["Jan Nowak"], ["Piotr Kowal"], size="2 morgi"),
                  _deal("1905-07-17", ["Piotr Kowal"], ["Anna Kowal"]), size="2 morgi") == []


def test_gives_what_was_never_theirs():
    steps = [_deal("1890-05-01", ["Piotr Kowal"], ["Maria Kowal"]),
             _deal("1905-07-17", ["Jan Nowak"], ["Anna Nowak"]),
             _deal("1910-01-02", ["Jan Nowak"], ["Adam Nowak"])]      # once is enough
    (said,) = _texts(*steps)
    assert said == ("1905-07-17: Jan Nowak gives the plot, but no earlier paper says"
                    " this person had it")


def test_owners_who_are_no_surprise():
    first = _deal("1890", ["Jan Nowak"], ["Piotr Kowal syn Adama"])
    # Gave a share and still has the rest; spelled in another way; received it earlier that year.
    assert _texts(first, _deal("1891", ["Jana Nowaka"], ["Anna Nowak"])) == []
    assert _texts(first, _deal("1891", ["Kowal Piotr"], ["Anna Nowak"])) == []
    assert _texts(first, _deal("1890-02-01", ["Piotr Kowal"], ["Anna Nowak"])) == []
    # An undated paper may be older than all others.
    assert _texts(first, _deal("", [], ["Ewa Lis"]),
                  _deal("1895", ["Ewa Lis"], ["Anna Nowak"])) == []
    # A register entry names an owner nobody gave it to.
    assert _texts(_deal("1880", [], ["Ewa Lis"], kind="register"),
                  _deal("1895", ["Ewa Lis"], ["Anna Nowak"])) == []


def test_a_tenant_is_no_owner():
    steps = [_deal("1890", ["Jan Nowak"], ["Ewa Lis"], kind="lease"),
             _deal("1895", ["Ewa Lis"], ["Anna Nowak"])]
    assert "Ewa Lis gives the plot" in _texts(*steps)[0]


@pytest.mark.parametrize("plot, level, says", [
    ({"area": "nowhere"}, "error", "area 'nowhere'"),
    ({"certainty": "sure"}, "error", "certainty 'sure'"),
    ({"certainty": "exact"}, "error", "no `at`"),
    ({"certainty": "unknown", "at": (48.2, 24.9)}, "error", "a place is given"),
    ({"certainty": "field", "outline": [(48.2, 24.9)] * 3}, "error", "a place is given"),
    ({"certainty": "likely"}, "warning", "the map shows nothing"),
    ({"certainty": "field"}, "warning", "does not say which field"),
    ({"size": "a big piece"}, "warning", "“a big piece” is not understood"),
    ({"steps": [Step("1904-31-12", documents=["c/1"], checked=True)]}, "error", "not a date"),
    ({"steps": [Step("1904", "theft", documents=["c/1"], checked=True)]}, "error", "kind 'theft'"),
    ({"steps": [Step("1984", documents=["c/1"], checked=True)]}, "warning", "(1950)"),
    ({"steps": [Step("1904", size="5 big", documents=["c/1"], checked=True)]}, "warning",
     "1904: the size"),
    ({"steps": [Step("1904", checked=True)]}, "warning", "no document"),
])
def test_one_problem_each(plot, level, says):
    (found,) = _problems(Land(plots=[Plot("p1", **plot)]))
    assert found[:2] == (level, "plot p1") and says in found[2]


def test_steps_not_compared_make_one_line_per_plot():
    steps = [Step(str(y), documents=["c/1"], checked=y == 1900) for y in range(1900, 1905)]
    assert _problems(Land(plots=[Plot("p1", steps=steps)])) == [
        ("warning", "plot p1", "4 of 5 steps not yet compared with the scan")]


def test_parcel_in_two_plots():
    a, b = Plot("a", parcels=["101/1", "7"]), Plot("b", parcels=["101 / 1", "bld 7"])
    assert _problems(Land(plots=[a, b])) == [
        ("warning", "plot b", "parcel 101 / 1 is also in plot a")]
    a.community, b.community = "Example Village", "Sample Town"
    assert _problems(Land(plots=[a, b])) == []


def test_missing_map_file_and_errors_first(tmp_path):
    land = _load(tmp_path, """
[[maps]]
id = "sheet"
file = "sheet.jpg"
points = [[0, 0, 48.25, 42.5], [9, 0, 48.25, 42.6], [9, 9, 48.2, 42.6], [0, 9, 48.2, 42.5]]
[[plots]]
id = "p1"
size = "big"
area = "nowhere"
""")
    assert [(level, where) for level, where, _ in _problems(land)] == [
        ("error", "map sheet"), ("error", "plot p1"), ("warning", "plot p1")]
    (tmp_path / "sheet.jpg").touch()
    assert len(_problems(land)) == 2


def test_document_not_in_the_archive():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE document (id TEXT)")
    conn.execute("INSERT INTO document VALUES ('contracts/1904')")
    step = Step("1904", documents=["contracts/1904", "contracts/1940"], checked=True)
    land = Land(plots=[Plot("p1", steps=[step])])
    assert _problems(land) == []
    assert _problems(land, ArchiveDocumentsRule(conn)) == [
        ("warning", "plot p1", "1904: document 'contracts/1940' is not in the archive")]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
