"""`metrikon land draft`: from land facts to proposed plots.

Runs on a tiny invented archive with the troubles of real ones: misread words,
copies of one contract, sellers and buyers mixed up, villages that share parcel
numbers. Works under pytest and as a script.
"""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-land-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon import config, db
from metrikon.land.archive import LandArchive
from metrikon.land.draft import DraftWriter, PlotDrafter
from metrikon.land.grouping import PlotGrouper
from metrikon.land.model import LandFile
from metrikon.land.papers import KindReader, ParcelReader, register_folios
from metrikon.land.units import UnitSystem

AUSTRIAN = UnitSystem.named("austrian")
GAZETTEER = """name,variants,lat,lon,admin
Example Village,Exampelów|Exampelowo,0.001,0.002,
Sample Town,Samplowice,0.003,0.004,
"""


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    (tmp_path / "places.csv").write_text(GAZETTEER, encoding="utf-8")
    settings = config._merge(config.DEFAULTS, {"paths": {"places": str(tmp_path / "places.csv")}})
    monkeypatch.setattr(config, "settings", lambda: settings)
    return db.init(tmp_path / "archive.db")


def add(conn, doc, lines, facts, people=(), year=None, kind="contract"):
    """A one-sheet document. ``facts``: (field, value, line number[, grounded]);
    ``people``: (as written, role, line number[, normalised given, surname])."""
    sheet = f"{doc}/000"
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint, n_pdf_pages,"
                 " sha256, bytes) VALUES (?,'x',?,?,?,1,?,1)", (doc, f"{doc}.pdf", doc, year, doc))
    conn.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?,?,0)", (sheet, doc))
    for i, text in enumerate(lines, 1):
        conn.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
                     " VALUES (?,?,?,'[]','[]','t')", (f"{sheet}/l{i}", sheet, i))
        conn.execute("INSERT INTO line_text (line_id, text, engine, routed_by)"
                     " VALUES (?,?,'t','kind')", (f"{sheet}/l{i}", text))
    for field, value, line, *grounded in facts:
        conn.execute("INSERT INTO fact (sheet_id, doc_type, field, value, line_id, grounded, model)"
                     " VALUES (?,?,?,?,?,?,'t')",
                     (sheet, kind, field, value, f"{sheet}/l{line}", *(grounded or [1.0])))
    for name, role, line, *normal in people:
        mid = conn.execute("INSERT INTO person_mention (sheet_id, local_id, name, role, line_id,"
                           " grounded, model) VALUES (?,0,?,?,?,1,'t')",
                           (sheet, name, role, f"{sheet}/l{line}")).lastrowid
        if normal:
            conn.execute("INSERT INTO mention_name (mention_id, given, surname, model)"
                         " VALUES (?,?,?,'t')", (mid, *normal))
    conn.commit()


def sale(conn, doc, date, giver, receiver, parcel, place="w Exampelowie", **more):
    """The plain contract most tests need."""
    facts = [("date", date, 2), ("seller", giver, 3), ("buyer", receiver, 4), ("place", place, 5),
             ("parcel_no", parcel, 6)]
    add(conn, doc, ["Kontrakt kupna i sprzedaży", f"zawarty dnia {date}", giver, receiver, place,
                    f"parc. {parcel}"], [f for f in facts if f[1]], **more)


def propose(conn, known=()):
    return PlotDrafter(conn, set(known), AUSTRIAN, (1700, 1950)).propose()


def shape(plots):
    """{plot id: its documents, step by step}."""
    return {p.id: [s.documents for s in p.steps] for p in plots}


def doubts(plots):
    return "\n".join(d for p in plots for s in p.steps for d in s.check)


# ------------------------------------------------------------ one document

def test_a_clear_contract(conn):
    add(conn, "contracts/1904",
        ["Kontrakt kupna i sprzedaży", "zawarty dnia 13 grudnia 1904", "między Janem Nowakiem",
         "a Piotrem Kowalem z Exampelowa", "parcela gr. 101/1 objęta whl. 40",
         "2 morgi 300 sążni za 345 koron", "graniczy z Anną Lis", "świadek Adam Wilk"],
        [("date", "13 grudnia 1904", 2), ("seller", "Janem Nowakiem", 3),
         ("buyer", "Piotrem Kowalem", 4), ("place", "Exampelowa", 4), ("parcel_no", "101/1", 5),
         ("area", "2 morgi 300 sążni", 6), ("price", "345 koron", 6), ("neighbour", "Anną Lis", 7),
         ("witness", "Adam Wilk", 8, 0.6)],
        [("Janem Nowakiem", "seller", 3, "Jan", "Nowak"),
         ("Piotrem Kowalem", "buyer", 4, "Piotr", "Kowal"),
         ("Adam Wilk", "witness", 8, "Adam", "Wilk")])
    (plot,) = propose(conn)
    assert (plot.id, plot.parcels, plot.register) == ("p101-1", ["101/1"], ["40"])
    assert (plot.title, plot.community) == ("Parcel 101/1", "Example Village")
    assert plot.size == "2 morgi 300 sążni"
    assert (plot.certainty, plot.at, plot.area) == ("unknown", None, "")    # that is for people
    (step,) = plot.steps
    assert (step.date, step.kind) == ("1904-12-13", "sale")
    assert (step.giver, step.receiver) == (["Jan Nowak"], ["Piotr Kowal"])    # normalised
    assert step.neighbours == ["Anną Lis"]                                    # as written
    assert (step.size, step.price, step.what) == ("2 morgi 300 sążni", "345 koron", "")
    assert step.documents == ["contracts/1904"]
    assert [x[-2:] for x in step.lines] == ["l2", "l3", "l4", "l5", "l6", "l7"]    # no witness
    assert not step.checked and step.check == []


def test_doubts_are_said_in_words(conn):
    add(conn, "contracts/a", ["Umowa", "Jan Nowak i Jan Nowok", "parc. 1034/l", "około 5 korców"],
        [("seller", "Jan Nowak", 2), ("seller", "Jan Nowok", 2, 0.7), ("parcel_no", "1034/l", 3),
         ("area", "około 5 korców", 4)])
    (plot,) = propose(conn)
    (step,) = plot.steps
    assert plot.id == "contracts-a" and plot.parcels == [] and step.giver == ["Jan Nowak"]
    for words in ("no date read", "no word says what kind", "“1034/l” is not fully understood",
                  "nobody read as receiving", "size “około 5 korców” is not understood",
                  "“Jan Nowak” and “Jan Nowok” taken as one person", "weak reading",
                  "no parcel number and no register folio"):
        assert words in doubts([plot])
    assert "neighbour" not in doubts([plot])            # having none is normal


def test_several_values_are_not_chosen_from(conn):
    sale(conn, "contracts/b", "5/6 1890", "Jan Nowak", "Piotr Kowal", "101")
    conn.executemany("INSERT INTO fact (sheet_id, doc_type, field, value, grounded, model)"
                     " VALUES ('contracts/b/000', 'contract', ?, ?, 1, 't')",
                     [("area", "2 morgi"), ("area", "300 sążni"),
                      ("price", "90 zł"), ("price", "40 zł"),
                      ("date", "7 maja 1890"), ("buyer", "Jana Nowaka")])
    (plot,) = propose(conn)
    (step,) = plot.steps
    assert (step.size, step.price, plot.size) == ("", "", "")
    assert step.what == "sizes read: 2 morgi; 300 sążni; prices read: 90 zł; 40 zł"
    for words in ("several sizes", "several prices", "several dates read, also 1890-05-07",
                  "Jan Nowak is read both as giving and as receiving"):
        assert words in doubts([plot])


def test_date_against_the_year_of_the_document(conn):
    sale(conn, "a", "3 maja 1842", "Jan Nowak", "Piotr Kowal", "1/1", year=1905)
    sale(conn, "b", "brak", "Jan Nowak", "Piotr Kowal", "2/1", year=1905)
    sale(conn, "c", "", "Jan Nowak", "Piotr Kowal", "3/1")
    sale(conn, "d", "12 maja 1887", "Jan Nowak", "Piotr Kowal", "4/1")
    conn.execute("INSERT INTO document_year (document_id, year, precision, source)"
                 " VALUES ('c', 1895, 'decade', 'human'), ('d', 1885, 'decade', 'human')")
    a, b, c, d = (p.steps[0] for p in propose(conn))
    assert a.date == "1905" and "the text reads 1842-05-03 (“3 maja 1842”)" in a.check[0]
    assert b.date == "1905" and "“brak”" in b.check[0]
    assert c.date == "1890/1899" and "no date read" in c.check[0]
    assert d.date == "1887-05-12" and d.check == []


def test_name_from_another_line_of_the_sheet(conn):
    """The fact and the person list may point at different lines of one signature."""
    add(conn, "a", ["sprzedaje Jan Nowak", "podpisano Jana Nowaka", "świadek Jan Nowak"],
        [("seller", "Jana Nowaka", 2)],
        [("Jan Nowak", "seller", 1, "Jan", "Nowak"), ("Jan Nowak", "witness", 3, "Jan", "Nowok")])
    assert propose(conn)[0].steps[0].giver == ["Jan Nowak"]


def test_corrections_of_people_win(conn):
    add(conn, "a", ["sprzedaje Jan Nowag", "kupuje Ewa Lis", "granica Stara Droga"],
        [("seller", "Jan Nowag", 1), ("buyer", "Ewa Lis", 2)],
        [("Jan Nowag", "seller", 1, "Jan", "Nowag"), ("Ewa Lis", "buyer", 2, "Ewa", "Lis"),
         ("Stara Droga", "neighbour", 3, "Stara", "Droga")])
    conn.execute("INSERT INTO surname_canon (variant, canonical) VALUES ('Nowag', 'Nowak')")
    conn.execute("CREATE TABLE mention_fix (mention_id INTEGER, given TEXT, surname TEXT,"
                 " drop_it INTEGER)")
    conn.execute("INSERT INTO mention_fix VALUES (2, 'Ewelina', NULL, 0), (3, NULL, NULL, 1)")
    (step,) = propose(conn)[0].steps
    assert (step.giver, step.receiver, step.neighbours) == (["Jan Nowak"], ["Ewelina Lis"], [])


def test_inheritance_and_register(conn):
    add(conn, "decree", ["po Janie Nowaku dziedziczy Anna", "parc. 7/1"], [("parcel_no", "7/1", 2)],
        [("Janie Nowaku", "deceased", 1, "Jan", "Nowak"), ("Anna", "heir", 1, "Anna", "Nowak")],
        year=1900, kind="inheritance")
    add(conn, "extract", ["właściciel Piotr Kowal", "parc. 8/1"], [("parcel_no", "8/1", 2)],
        [("Piotr Kowal", "owner", 1)], year=1880, kind="land-register")
    decree, extract = (p.steps[0] for p in propose(conn))
    assert decree.kind == "inheritance"
    assert (decree.giver, decree.receiver) == (["Jan Nowak"], ["Anna Nowak"])
    assert decree.lines == ["decree/000/l2", "decree/000/l1"]           # also where the names stand
    assert (extract.kind, extract.giver, extract.receiver) == ("register", [], ["Piotr Kowal"])
    assert "giving" not in " ".join(extract.check)


@pytest.mark.parametrize("lines, kind, sure", [
    (["Kontrakt darowizny"], "gift", True), (["Schenkungsvertrag"], "gift", True),
    (["Договір дарування"], "gift", True), (["Umowa dzierżawy"], "lease", True),
    (["Pachtvertrag"], "lease", True), (["Umowa zamiany gruntów"], "exchange", True),
    (["Tauschvertrag"], "exchange", True), (["tytułem posagu"], "dowry", True),
    (["Kaufvertrag"], "sale", True), (["Contractus emptionis et venditionis"], "sale", True),
    (["Купчий контракт"], "sale", True),
    # How the giver once got the land stands further down.
    (["Kontrakt darowizny", *["…"] * 8, "nabyty kontraktem kupna"], "gift", True),
    (["Umowa", "sprzedaje i daruje"], "sale", False), (["Umowa"], "sale", False),
    (["darowizna tytułem posagu"], "gift", False),
])
def test_kind_of_a_contract(conn, lines, kind, sure):
    add(conn, "a", lines, [("seller", "Jan", 1)])
    (doc,) = LandArchive(conn).documents(set())
    read, doubt = KindReader().read(doc)
    assert (read, doubt == "") == (kind, sure)


@pytest.mark.parametrize("text, numbers, clear", [
    ("1034/1, 1035/2", ["1034/1", "1035/2"], True),
    ("l. kat. 1034 / 1 i 1036", ["1034/1", "1036"], True),
    ("1050-1052", ["1050", "1051", "1052"], True), ("parc. bud. 163", ["bld 163"], True),
    ("Bauparzelle 163, Parzelle 1034/1", ["bld 163", "1034/1"], True),
    ("буд. парц. 163, 164", ["bld 163", "bld 164"], True),
    ("pb.163; pgr. 1034", ["bld 163", "1034"], True),
    ("1034/1a", ["1034/1a"], True), ("parc. 101 obszaru 2 morgi 300 sążni", ["101"], True),
    ("parc. 101 z r. 1884 r. za 90 zł", ["101"], True),
    ("1050-1090", ["1050", "1090"], False),             # too long to believe every number
    ("1050-2", [], False),                              # 1050 to 1052, or 1050/2?
    ("1034/1-3", ["1034/1"], False), ("1034/l", [], False), ("10?4, 1035", ["1035"], False),
    ("1/3 części parceli 1034", ["1034"], False), ("łąka", [], False),
])
def test_parcel_numbers(text, numbers, clear):
    assert ParcelReader(AUSTRIAN).read(text) == (numbers, clear)


@pytest.mark.parametrize("text, folios", [
    ("objęta whl. 401 ks. gr.", ["401"]), ("w. h. l. 401", ["401"]), ("lwh 401", ["401"]),
    ("wykazem hipotecznym l. 401", ["401"]), ("wyk. hyp. 401 i wyk. hip. 402", ["401", "402"]),
    ("Einlagezahl 401", ["401"]), ("Einl. Z. 401", ["401"]), ("E.Z. 401", ["401"]),
    ("вкл. 401", ["401"]),
    ("вкладка ч. 401", ["401"]), ("виказ іпотечний ч. 401", ["401"]),
    ("whl. 401/2", []), ("вклад 500 зл.", []), ("Einlage 500 Kronen", []), ("іпотека 500 зл.", []),
    ("hipoteka 401", []), ("parc. 401", []),
])
def test_register_folios(text, folios):
    assert list(register_folios([("l1", text)])) == folios


def test_folio_number_on_the_next_line():
    lines = [("l1", "objęta wykazem hipotecznym"), ("l2", "liczba 401 gminy"), ("l3", "inne")]
    assert register_folios(lines) == {"401": "l1"}


# ------------------------------------------------------------ which documents are one plot

def test_same_parcel_same_village(conn):
    sale(conn, "b/1905", "17/7 1905", "Piotr Kowal", "Anna Lis", "101/1")
    sale(conn, "a/1890", "1/5 1890", "Jan Nowak", "Piotr Kowal", "101/1, 102", place="Exampelów")
    sale(conn, "c/1910", "1/5 1910", "Jan Nowak", "Ewa Wilk", "205")
    plots = propose(conn)
    assert shape(plots) == {"p101-1": [["a/1890"], ["b/1905"]], "p205": [["c/1910"]]}
    assert plots[0].parcels == ["101/1", "102"]
    assert plots[0].steps[1].what == "parcel 101/1"         # only a part of this plot
    assert doubts(plots) == ""
    assert propose(conn) == plots                           # the same archive, the same draft
    assert shape(propose(conn, known={"a/1890", "c/1910"})) == {"p101-1": [["b/1905"]]}


def test_size_of_a_plot_is_not_that_of_a_part(conn):
    sale(conn, "a", "1/5 1890", "Jan Nowak", "Piotr Kowal", "101/1, 102")
    sale(conn, "b", "1/5 1895", "Piotr Kowal", "Anna Lis", "101/1")
    conn.execute("INSERT INTO fact (sheet_id, doc_type, field, value, grounded, model)"
                 " VALUES ('b/000', 'contract', 'area', '1 morg', 1, 't')")
    (plot,) = propose(conn)
    assert (plot.size, plot.steps[1].size) == ("", "1 morg")


def test_places_without_a_gazetteer(conn, tmp_path):
    (tmp_path / "places.csv").unlink()
    places = {"a": "w Exampelowie", "b": "gmina Exampelów", "c": "Samplowice"}
    for doc, place in places.items():
        sale(conn, doc, f"1/5 {1890 + ord(doc)}", "Jan Nowak", "Piotr Kowal", "101", place=place)
    assert shape(propose(conn)) == {"p101": [["a"], ["b"]], "p101-v2": [["c"]]}


def test_different_villages_never_join(conn):
    sale(conn, "a", "1/5 1890", "Jan Nowak", "Piotr Kowal", "101/1", place="w Exampelowie")
    sale(conn, "b", "1/5 1891", "Jan Nowak", "Piotr Kowal", "101/1", place="Samplowice")
    sale(conn, "c", "1/5 1892", "Jan Nowak", "Piotr Kowal", "101/1", place="")
    plots = propose(conn)
    assert shape(plots) == {"p101-1": [["a"]], "p101-1-v2": [["b"]], "p101-1-v3": [["c"]]}
    assert "known in several villages" in doubts(plots)


def test_village_not_named_joins_with_a_doubt(conn):
    sale(conn, "a", "1/5 1890", "Jan Nowak", "Piotr Kowal", "101/1")
    sale(conn, "b", "1/5 1892", "Piotr Kowal", "Anna Lis", "101/1", place="")
    plots = propose(conn)
    assert shape(plots) == {"p101-1": [["a"], ["b"]]}
    assert plots[0].steps[1].check == ["put here by the parcel number alone, without the village"]


def test_notary_town_is_not_the_village(conn):
    add(conn, "a", ["Kontrakt kupna", "Działo się w Samplowicach 5 maja 1890",
                    "parc. 101 w Exampelowie"],
        [("place", "Samplowicach", 2), ("date", "5 maja 1890", 2), ("parcel_no", "101", 3),
         ("place", "Exampelowie", 3)])
    assert propose(conn)[0].community == "Example Village"


def test_divided_parcel_is_only_mentioned(conn):
    for doc, parcel in zip("abcde", ("101", "101/2", "205/1", "205/2", "bud. 101")):
        sale(conn, doc, "1/5 1890", "Jan Nowak", "Piotr Kowal", parcel)
    plots = propose(conn)
    assert [p.id for p in plots] == ["p101", "p101-2", "p205-1", "p205-2", "bld-101"]
    assert [s.check for p in plots for s in p.steps] == [
        ["101 may have been divided into 101/2 (plot p101-2)"],
        ["101/2 may be part of 101 (plot p101)"],
        ["205/1 may have been one parcel with 205/2 (plot p205-2)"],
        ["205/2 may have been one parcel with 205/1 (plot p205-1)"], []]


def test_folio_joins_only_papers_without_a_parcel(conn):
    def paper(doc, text, parcel=None):
        add(conn, doc, ["Kontrakt kupna", text, "w Exampelowie"],
            [("seller", "Jan Nowak", 1), ("place", "Exampelowie", 3)]
            + ([("parcel_no", parcel, 2)] if parcel else []), year=1890)
    paper("a", "parc. 101 whl. 40", "101")
    paper("b", "grunt z whl. 40 i whl. 77")             # joins a, but must not bring d along
    paper("c", "parc. 205 whl. 50", "205")
    paper("d", "grunt z whl. 77")
    paper("e", "parc. 300 whl. 60", "300")
    paper("f", "parc. 301 whl. 60", "301")              # one folio, two parcels: two plots
    paper("g", "grunt z whl. 60")                       # which of them?
    paper("h", "pole pod lasem")
    paper("i", "pole za potokiem")
    plots = propose(conn)
    assert shape(plots) == {
        "p101": [["a"], ["b"]], "p205": [["c"]], "p300": [["e"]], "p301": [["f"]],
        "folio60": [["g"]], "folio77": [["d"]], "h": [["h"]], "i": [["i"]]}
    assert "put here only by the register folio 40" in doubts(plots)
    assert "register folio 60 covers several plots: see e, f" in doubts(plots)


def test_no_chain_glues_the_archive_together(conn):
    # Every contract shares one parcel with the next one.
    for i in range(1, 41):
        sale(conn, f"chain/{i:02}", f"1/5 {1850 + i}", "Jan Nowak", "Piotr Kowal", f"{i}, {i + 1}")
    # And one decree lists everything the family ever had.
    sale(conn, "decree", "1/5 1900", "Jan Nowak", "Anna Nowak", ", ".join(map(str, range(1, 42))))
    plots = propose(conn)
    assert sorted(d for p in plots for s in p.steps for d in s.documents) == sorted(
        [f"chain/{i:02}" for i in range(1, 41)] + ["decree"])           # nothing is lost
    assert len(plots) > 41 // PlotGrouper.MAX_PARCELS
    for p in plots:
        assert len(p.parcels) <= PlotGrouper.MAX_PARCELS or shape([p]) == {p.id: [["decree"]]}
    assert "not joined, because together they list too many parcels" in doubts(plots)


# ------------------------------------------------------------ several papers, one event

def test_copies_of_a_contract_are_one_step(conn):
    sale(conn, "original", "13 grudnia 1904", "Jana Nowaka", "Piotr Kowal", "101/1, 102")
    sale(conn, "copy", "13/12 904", "Jan Nowok", "", "102, 101/1")
    sale(conn, "swapped", "13.12.1904", "Piotr Kowal", "Jan Nowak", "101/1, 102")
    sale(conn, "extract", "13.12.1904", "", "Piotr Kowal", "101/1, 102", kind="land-register")
    (plot,) = propose(conn)
    (step,) = plot.steps
    assert sorted(step.documents) == ["copy", "extract", "original", "swapped"]
    assert step.kind == "sale" and "extract looks like “register”" in doubts([plot])
    assert "taken as one event" in doubts([plot])
    assert "read both as giving and as receiving" in doubts([plot])
    assert "nobody read" not in doubts([plot])              # one copy names the buyer
    assert {x.split("/")[0] for x in step.lines} == {"copy", "extract", "original", "swapped"}


@pytest.mark.parametrize("date, giver, receiver, parcel", [
    ("13/12 1904", "Piotr Kowal", "Anna Lis", "101/1"),     # the buyer sells on the same day
    ("14/12 1904", "Jan Nowak", "Piotr Kowal", "101/1"),    # another day
    ("grudzień 1904", "Jan Nowak", "Piotr Kowal", "101/1"),     # no full date
    ("13/12 1904", "Jan Nowak", "Piotr Kowal", "101/1, 102"),   # other parcels
])
def test_what_is_not_a_copy(conn, date, giver, receiver, parcel):
    sale(conn, "a", "13/12 1904", "Jan Nowak", "Piotr Kowal", "101/1")
    sale(conn, "b", date, giver, receiver, parcel)
    (plot,) = propose(conn)
    assert sorted(s.documents for s in plot.steps) == [["a"], ["b"]]


# ------------------------------------------------------------ the file

def test_draft_reads_back(conn, tmp_path):
    sale(conn, "a", "13/12 1904", 'Jan "Długi" Nowak', "Piotr \\ Kowal\x7f", "101/1")
    sale(conn, "b", "", "Nowak, Jan", "", "łąka")
    plots = propose(conn)
    text = DraftWriter().to_toml(plots)
    file = tmp_path / "draft.toml"
    file.write_text(text, encoding="utf-8")
    assert LandFile(file).load().plots == plots
    assert text.startswith("# ") and "DRAFT" in text and "checked = false" in text
    file.write_text(DraftWriter().to_toml([]), encoding="utf-8")
    assert LandFile(file).load().plots == []


def test_command_line(tmp_path):
    """draft -> a person copies it -> draft leaves it out -> check finds what is wrong."""
    (tmp_path / "metrikon.toml").write_text('[archive]\nname = "Test"\n', encoding="utf-8")
    conn = db.init(tmp_path / "data" / "archive.db")
    sale(conn, "a", "13/12 1890", "Jan Nowak", "Piotr Kowal", "101/1")
    sale(conn, "b", "13/12 1904", "Ewa Wilk", "Anna Lis", "101/1")
    conn.close()
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    env |= {"METRIKON_PROJECT": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1])}

    def land(*args):
        r = subprocess.run([sys.executable, "-m", "metrikon.cli", "land", *args], env=env,
                           cwd=tmp_path, capture_output=True, encoding="utf-8", check=False)
        return r.returncode, r.stdout + r.stderr

    code, said = land("check")
    assert code == 2 and "land draft" in said               # nothing kept yet
    code, said = land("draft")
    assert code == 0 and "plots 1, steps 2, with doubts 0" in said
    draft = tmp_path / "data" / "export" / "land" / "draft.toml"
    (tmp_path / "config").mkdir()
    kept = tmp_path / "config" / "land.toml"
    text = draft.read_text(encoding="utf-8").replace('["a"]', '["a", "lost"]')
    kept.write_text(text, encoding="utf-8")
    assert "plots 0, steps 0" in land("draft")[1]
    assert "plots 1, steps 2" in land("draft", "--all")[1]
    code, said = land("check")
    assert code == 0 and "errors 0, warnings 3" in said
    assert "1904-12-13: Ewa Wilk gives the plot" in said
    assert "document 'lost' is not in the archive" in said and "2 of 2 steps" in said
    kept.write_text(text.replace('"unknown"', '"exact"'), encoding="utf-8")
    code, said = land("check")
    assert code == 1 and said.startswith("error   plot p101-1: certainty is 'exact'")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
