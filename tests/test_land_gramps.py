"""The plots in Gramps Web: the payload, add_land.py on a scratch tree, add_land.sh.

Invented people and places only. The parts that need Gramps itself are skipped
where it is not installed; no real tree and no container is ever touched.
"""
import atexit
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-land-gramps-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
os.environ["GRAMPSHOME"] = str(_TMP / "gramps")                         # never a real tree
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest

from metrikon.land.gramps import GrampsExporter, source_titles
from metrikon.land.labels import table
from metrikon.land.model import Area, Land, Plot, Step
from metrikon.land.units import UnitSystem

TITLES = {"contracts/1904": "contract 1904.pdf", "court/1910": "court 1910.pdf"}


def land() -> Land:
    return Land(
        areas=[Area("hillside", "Hillside", (49.45, 21.35), community="Example Village")],
        plots=[
            Plot("meadow", title="Meadow", parcels=["101/1"], register=["7"], area="hillside",
                 size="1 morg", certainty="exact", at=(49.451, 21.351),
                 steps=[Step("1904-12-13", "sale", ["Jan Nowak"], ["Piotr Kowal"],
                             documents=["contracts/1904"]),
                        Step("1910", "court", documents=["court/1910"], checked=True)]),
            Plot("field", community="Example Village", certainty="field", at=(49.43, 21.32),
                 steps=[Step(kind="court", documents=["court/1910", "letters/1"])]),
        ])


def payload(data: Land | None = None) -> dict:
    exporter = GrampsExporter(table("en"), UnitSystem.named("austrian"), TITLES, "land")
    return exporter.payload(data or land())


# ------------------------------------------------------------ the payload

def test_places_parents_and_points():
    places = {p["key"]: p for p in payload()["places"]}
    assert list(places) == ["area:hillside", "plot:meadow", "plot:field"]
    assert places["area:hillside"]["type"] == "Field"
    assert places["area:hillside"]["parent"] == {"name": "Example Village"}
    meadow, field = places["plot:meadow"], places["plot:field"]
    assert (meadow["type"], meadow["parent"]) == ("Parcel", "area:hillside")
    assert (meadow["lat"], meadow["lon"]) == ("49.451000", "21.351000")
    # Only the name of the field is known: no point, even though the file has one.
    assert (field["lat"], field["lon"]) == (None, None)
    assert field["parent"] == {"name": "Example Village"}
    assert field["documents"] == ["court/1910", "letters/1"]


def test_outline_gives_its_centre_and_doubt_gives_nothing():
    data = Land(plots=[Plot("a", certainty="likely", outline=[(49.4, 21.2), (49.6, 21.2), (49.6, 21.6), (49.4, 21.6)]),
                       Plot("b", certainty="unknown", at=(49.4, 21.2))])
    a, b = payload(data)["places"]
    assert (a["lat"], a["lon"]) == ("49.500000", "21.400000")
    assert b["lat"] is None and table("en")["place"]["unknown"] in b["note"]


def test_the_note_tells_the_story_with_its_documents():
    note = payload()["places"][1]["note"]
    assert "101/1" in note and "0.58 ha (1 morg)" in note
    assert table("en")["place"]["exact"] in note
    sale, court = "13.12.1904, Sale: Jan Nowak → Piotr Kowal", "1910, Court case"
    assert note.index(sale) < note.index(court)
    assert "contract 1904\n" in note and ".pdf" not in note
    assert note.count(table("en")["page"]["not_compared"]) == 1


def test_links_and_the_written_file(tmp_path):
    links = payload()["links"]
    assert {"place": "plot:meadow", "document": "contracts/1904",
            "title": "contract 1904.pdf"} in links
    assert {"place": "plot:field", "document": "letters/1", "title": None} in links
    exporter = GrampsExporter(table("en"), UnitSystem.named("austrian"), TITLES, "land")
    file = exporter.export(land(), [], tmp_path)
    assert file.name == "gramps-land.json" and json.loads(file.read_text()) == payload()


def test_source_titles_as_the_tree_has_them():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE document (id TEXT, filename TEXT)")
    conn.execute("INSERT INTO document VALUES ('contracts/1904', 'contract  1904.pdf')")
    assert source_titles(conn) == {"contracts/1904": "contract 1904.pdf"}
    assert source_titles(None) == {}


# ------------------------------------------------------------ add_land.py on a scratch tree

@pytest.fixture(scope="module")
def add_land():
    pytest.importorskip("gramps")
    spec = importlib.util.spec_from_file_location(
        "add_land", ROOT / "deploy" / "gramps-web" / "add_land.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Tree:
    """An invented family tree in a folder."""

    def __init__(self, add_land, folder: Path):
        self.add_land, self.folder = add_land, folder
        folder.mkdir()
        (folder / "database.txt").write_text("sqlite")

    def open(self):
        return self.add_land.CopiedTree(str(self.folder)).open()

    def edit(self, change):
        """What a person does in Gramps Web."""
        from gramps.gen.db import DbTxn

        with self.open() as db, DbTxn("edit", db) as trans:
            return change(db, trans)

    def place(self, key: str):
        with self.open() as db:
            code = f"metrikon:land:{key}:"
            found = [p for p in db.iter_places() if p.get_code().startswith(code)]
            assert len(found) <= 1
            return found[0] if found else None

    def note(self, key: str) -> list[str]:
        place = self.place(key)
        with self.open() as db:
            return [db.get_note_from_handle(h).get() for h in place.get_note_list()]

    def event(self, handle: str):
        with self.open() as db:
            return db.get_event_from_handle(handle)


def new_place(db, trans, name: str) -> str:
    from gramps.gen.lib import Place, PlaceName

    place = Place()
    place.set_name(PlaceName(value=name))
    return db.add_place(place, trans)


def fill(db, trans) -> dict[str, str]:
    from gramps.gen.lib import Citation, Event, EventType, Note, Person, Source, StyledText

    handles = {"village": new_place(db, trans, "Example Village")}
    handles["elsewhere"] = new_place(db, trans, "Sample Town")
    db.add_person(Person(), trans)
    citations = {}
    for document, title in TITLES.items():
        note = Note()
        note.set_styledtext(StyledText(f"Archive id: {document}"))
        source = Source()
        source.set_title(title)
        source.add_note(db.add_note(note, trans))
        citation = Citation()
        citation.set_reference_handle(db.add_source(source, trans))
        citations[document] = db.add_citation(citation, trans)
    for name, kind, document, place in (
            ("purchase", "Purchase", "contracts/1904", None),
            ("witness", "Witness", "contracts/1904", None),
            ("placed", "Sale", "contracts/1904", "elsewhere"),
            ("two_plots", "Inheritance", "court/1910", None)):
        event = Event()
        event.set_type(EventType(kind))
        event.add_citation(citations[document])
        if place:
            event.set_place_handle(handles[place])
        handles[name] = db.add_event(event, trans)
    return handles


@pytest.fixture
def tree(add_land, tmp_path, monkeypatch):
    t = Tree(add_land, tmp_path / "tree")
    t.handles = t.edit(fill)
    monkeypatch.setenv("GP_DRYRUN_DIR", str(t.folder))
    return t


@pytest.fixture
def run(add_land, tmp_path, capsys):
    def run(data: dict | None = None) -> tuple[int, str]:
        file = tmp_path / "gramps-land.json"
        file.write_text(json.dumps(data or payload()))
        capsys.readouterr()
        code = add_land.main([str(file)])
        return code, capsys.readouterr().out
    return run


def test_first_run(tree, run):
    code, out = run()
    assert code == 0, out
    assert "places: 3 new, 0 updated, 0 unchanged, 0 left alone" in out
    assert "events given a place: 1" in out and "verify: ok" in out
    assert "before: places 2, notes 2, events 4" in out
    assert "after: places 5, notes 5, events 4" in out
    area, meadow = tree.place("area:hillside"), tree.place("plot:meadow")
    assert area.get_placeref_list()[0].ref == tree.handles["village"]
    assert meadow.get_placeref_list()[0].ref == area.handle
    assert (meadow.get_latitude(), meadow.get_type().xml_str()) == ("49.451000", "Parcel")
    purchase = tree.event(tree.handles["purchase"])
    assert purchase.get_place_handle() == meadow.handle
    with tree.open() as db:
        tag = db.get_tag_from_name("land").handle
    assert tag in purchase.get_tag_list() and tag in meadow.get_tag_list()
    # Not a land event, already placed, and a paper about two plots: all as they were.
    assert not tree.event(tree.handles["witness"]).get_place_handle()
    assert tree.event(tree.handles["placed"]).get_place_handle() == tree.handles["elsewhere"]
    assert not tree.event(tree.handles["two_plots"]).get_place_handle()


def test_second_run_touches_nothing(tree, run):
    run()
    before = tree.place("plot:meadow").serialize()
    code, out = run()
    assert code == 0, out
    assert "places: 0 new, 0 updated, 3 unchanged, 0 left alone" in out
    assert "events given a place: 0" in out
    assert tree.place("plot:meadow").serialize() == before


def test_a_persons_edit_wins_and_new_data_updates_the_rest(tree, run):
    from gramps.gen.lib import Note, StyledText

    run()
    meadow, field = tree.place("plot:meadow"), tree.place("plot:field")

    def person(db, trans):
        note = db.get_note_from_handle(meadow.get_note_list()[0])
        note.set_styledtext(StyledText("It is behind the barn."))
        db.commit_note(note, trans)
        own = Note()
        own.set_styledtext(StyledText("A note of my own."))
        place = db.get_place_from_handle(field.handle)
        place.add_note(db.add_note(own, trans))
        db.commit_place(place, trans)

    tree.edit(person)
    data = land()
    for plot in data.plots:
        plot.note = "Seen on the old map."
    data.plots[0].at = data.plots[1].at = (49.5, 21.5)
    data.plots[1].certainty = "likely"
    code, out = run(payload(data))
    assert code == 0, out
    assert "places: 0 new, 1 updated, 1 unchanged, 1 left alone" in out
    assert "plot:meadow: changed in Gramps Web, left alone" in out
    assert tree.note("plot:meadow") == ["It is behind the barn."]
    assert tree.place("plot:meadow").get_latitude() == "49.451000"
    notes = tree.note("plot:field")
    assert "Seen on the old map." in notes[0] and notes[1] == "A note of my own."
    assert tree.place("plot:field").get_latitude() == "49.500000"
    assert "2 unchanged" in run(payload(data))[1]


def test_a_place_removed_by_a_person_from_an_event_stays_removed(tree, run):
    run()

    def person(db, trans):
        event = db.get_event_from_handle(tree.handles["purchase"])
        event.set_place_handle("")
        db.commit_event(event, trans)

    tree.edit(person)
    assert "events given a place: 0" in run()[1]
    assert not tree.event(tree.handles["purchase"]).get_place_handle()


def test_two_places_of_one_name_are_never_guessed_between(tree, run):
    run()
    tree.edit(lambda db, trans: new_place(db, trans, "Example Village"))
    data = land()
    data.areas.append(Area("brook", "Brook", (48.1, 24.1), community="Example Village"))
    code, out = run(payload(data))
    assert code == 0, out
    assert 'community "Example Village": 2 places of that name' in out
    assert not tree.place("area:brook").get_placeref_list()
    # The parent chosen earlier stays.
    assert tree.place("area:hillside").get_placeref_list()[0].ref == tree.handles["village"]


def test_a_place_a_person_made_is_not_doubled(tree, run):
    tree.edit(lambda db, trans: new_place(db, trans, "Meadow"))
    data = land()
    data.plots[0].area = ""                     # a plot with no parent, like theirs
    code, out = run(payload(data))
    assert code == 0, out
    assert 'plot:meadow: a place "Meadow" is already there, not created' in out
    assert tree.place("plot:meadow") is None
    assert not tree.event(tree.handles["purchase"]).get_place_handle()


def test_planning_writes_nothing(tree, add_land):
    with tree.open() as db:
        before = add_land.counts(db)
        plan = add_land.Planner(add_land.TreeIndex(db)).plan(payload())
        assert len(plan.changes) == 3 and len(plan.links) == 1
        assert add_land.counts(db) == before


def test_verify_failure_and_refusals(tree, run, add_land, tmp_path, monkeypatch, capsys):
    broken = payload()
    del broken["places"][0]["name"]
    assert run(broken)[0] == 2
    empty = Tree(add_land, tmp_path / "empty")
    monkeypatch.setenv("GP_DRYRUN_DIR", str(empty.folder))
    assert run()[0] == 2
    monkeypatch.setenv("GP_DRYRUN_DIR", str(tree.folder))
    monkeypatch.setattr(add_land.PlaceWriter, "_note", lambda *_: None)
    code, out = run()
    assert code == 3 and "the place is not as written" in out


# ------------------------------------------------------------ add_land.sh with a fake docker

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$*" in
    "cp "*:*) [ -d "$3" ] && echo x > "$3sqlite.db" ;;
    *GP_DRYRUN_DIR*) exit ${FAKE_REHEARSAL:-0} ;;
    *" /tmp/metrikon-land/gramps-land.json") exit ${FAKE_WRITE:-0} ;;
esac
exit 0
"""


def add_land_sh(tmp_path, *args, **env) -> tuple[int, str, list[str]]:
    """Exit code, output and the writes to the live tree."""
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    file, log = tmp_path / "gramps-land.json", tmp_path / "docker.log"
    file.write_text("{}")
    log.write_text("")
    done = subprocess.run(
        ["bash", str(ROOT / "deploy" / "gramps-web" / "add_land.sh"), *args, str(file)],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}",
             "BACKUP_DIR": str(tmp_path / "backups"), "FAKE_LOG": str(log), **env})
    writes = [line for line in log.read_text().splitlines()
              if line.endswith("gramps-land.json") and line.startswith("exec")
              and "GP_DRYRUN_DIR" not in line]
    return done.returncode, done.stdout + done.stderr, writes


def test_a_failed_rehearsal_writes_nothing(tmp_path):
    code, out, writes = add_land_sh(tmp_path, FAKE_REHEARSAL="3")
    assert code == 3 and not writes and "nothing written" in out


def test_dry_run_stops_after_the_rehearsal(tmp_path):
    code, out, writes = add_land_sh(tmp_path, "--dry-run")
    assert code == 0 and not writes, out
    assert list((tmp_path / "backups").glob("pre-land-*/sqlite.db"))


def test_a_good_run_writes_once(tmp_path):
    code, out, writes = add_land_sh(tmp_path)
    assert code == 0 and len(writes) == 1, out
    assert "4/4 writing" in out and "done" in out
