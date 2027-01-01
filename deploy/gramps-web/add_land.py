"""Inside the Gramps Web container: write the plots of land into the tree.

    python add_land.py gramps-land.json     # plan, write, verify (add_land.sh runs this)
    python add_land.py --check              # only: can the live tree be opened?
    python add_land.py --snapshot FOLDER    # consistent copy of the tree and the users

``gramps-land.json`` comes from `metrikon land build`. GP_DRYRUN_DIR=<folder
with a copied tree> works on that copy instead of the live tree. Exit code 0
done, 2 refused (nothing written), 3 written but reading back differs.

Running it again is safe. Every place carries the code
``metrikon:land:<key>:<hash of what was written>``: a place that still matches
its hash is ours to update, a place a person changed in Gramps Web is left
alone. A tree reload (reimport.sh) drops the places; run this again after it.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import warnings
from abc import ABC, abstractmethod
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import astuple, dataclass, field
from itertools import product

warnings.filterwarnings("ignore")

from gramps.gen.db import DbTxn
from gramps.gen.db.utils import make_database
from gramps.gen.lib import Note, NoteType, Place, PlaceRef, PlaceType, StyledText, Tag
from gramps.gen.utils.id import create_id

CODE = "metrikon:land:"
TRANSACTION = "metrikon: land places"     # sync_tree.py knows our writes by "metrikon:"
# What a land paper makes of a person's role (gedcom.py EVENT_ROLE / EVENT_DOC). Not
# "Neighbouring plot": that event is about the plot next door.
LAND_EVENTS = {"Purchase", "Sale", "Inheritance", "Contract", "Land register"}


class Refused(Exception):
    """Nothing was written; the message says why."""


# ------------------------------------------------------------ what a place holds

@dataclass(frozen=True)
class Content:
    """The parts of a place that are ours; the hash in its code covers exactly these."""
    name: str
    type: str
    lat: str
    lon: str
    note: str
    parent: str                     # handle of the enclosing place, "" = none

    @property
    def hash(self) -> str:
        return hashlib.sha256(json.dumps(astuple(self)).encode()).hexdigest()[:10]


@dataclass(frozen=True)
class PlaceChange:
    """A place to create or update, and which of its note and parents are ours."""
    key: str
    handle: str
    content: Content
    new: bool = False
    note_handle: str | None = None
    old_parent: str = ""

    @property
    def code(self) -> str:
        return f"{CODE}{self.key}:{self.content.hash}"


@dataclass
class Plan:
    tag: str
    changes: list[PlaceChange] = field(default_factory=list)
    unchanged: int = 0
    left: int = 0
    links: list[tuple[str, str]] = field(default_factory=list)   # event handle, place handle
    remarks: list[str] = field(default_factory=list)


def match(db, place, stored: str) -> tuple[str | None, str] | None:
    """(our note, our parent) if the place still holds what was written, else None.

    A person may have added notes or parents of their own: any one of them may be ours.
    """
    notes = [(h, db.get_note_from_handle(h).get()) for h in place.get_note_list()] or [(None, "")]
    parents = [r.ref for r in place.get_placeref_list()] or [""]
    for (note_handle, note), parent in product(notes, parents):
        content = Content(place.get_name().get_value(), place.get_type().xml_str(),
                          place.get_latitude(), place.get_longitude(), note, parent)
        if content.hash == stored:
            return note_handle, parent
    return None


# ------------------------------------------------------------ planning (reads only)

class TreeIndex:
    """The questions the planner asks the tree."""

    def __init__(self, db):
        self.db = db
        self.ours: dict[str, list[tuple[Place, str]]] = defaultdict(list)   # key -> place, hash
        self.others: dict[str, list[Place]] = defaultdict(list)             # name -> places
        for place in db.iter_places():
            code = place.get_code()
            if code.startswith(CODE):
                key, _, stored = code[len(CODE):].rpartition(":")
                self.ours[key].append((place, stored))
            else:
                self.others[place.get_name().get_value()].append(place)
        self._by_document: dict[str, str] = {}
        self._by_title: dict[str, list[str]] = defaultdict(list)
        for source in db.iter_sources():
            self._by_title[source.get_title()].append(source.handle)
            for handle in source.get_note_list():
                for line in db.get_note_from_handle(handle).get().splitlines():
                    if line.startswith("Archive id: "):         # written by gedcom.py
                        self._by_document[line[len("Archive id: "):].strip()] = source.handle

    def source(self, document: str, title: str | None) -> str | None:
        """The archive id is exact; two documents may have the same file name."""
        if document in self._by_document:
            return self._by_document[document]
        found = self._by_title.get(title, [])
        return found[0] if len(found) == 1 else None

    def events_without_place(self, tag: str):
        """(event handle, its sources) of land events nobody has placed.

        An event that has our tag and no place had one removed by a person.
        """
        ours = self.db.get_tag_from_name(tag)
        for event in self.db.iter_events():
            if (event.get_type().xml_str() in LAND_EVENTS and not event.get_place_handle()
                    and not (ours and ours.handle in event.get_tag_list())):
                yield event.handle, {self.db.get_citation_from_handle(c).get_reference_handle()
                                     for c in event.get_citation_list()}


class Planner:
    """Decides what to create, update, link or leave alone."""

    def __init__(self, index: TreeIndex):
        self.index = index

    def plan(self, payload: dict) -> Plan:
        plan = Plan(payload["tag"])
        handles: dict[str, str] = {}            # key -> handle of the place in the tree
        for wanted in payload["places"]:
            self._place(wanted, plan, handles)
        self._links(payload["links"], plan, handles)
        plan.remarks = list(dict.fromkeys(plan.remarks))
        return plan

    def _place(self, wanted: dict, plan: Plan, handles: dict[str, str]) -> None:
        key, found = wanted["key"], self.index.ours.get(wanted["key"], [])
        if len(found) > 1:
            plan.left += 1
            plan.remarks.append(f"{key}: {len(found)} places carry this code, all left alone")
            return
        parent = self._parent(wanted["parent"], plan, handles)
        if not found:
            content = _content(wanted, parent or "")
            if any(content.parent in ([r.ref for r in p.get_placeref_list()] or [""])
                   for p in self.index.others.get(content.name, [])):
                plan.left += 1
                plan.remarks.append(f'{key}: a place "{content.name}" is already there,'
                                    " not created")
                return
            handles[key] = create_id()
            plan.changes.append(PlaceChange(key, handles[key], content, new=True))
            return
        place, stored = found[0]
        handles[key] = place.handle
        ours = match(self.index.db, place, stored)
        if ours is None:
            plan.left += 1
            plan.remarks.append(f"{key}: changed in Gramps Web, left alone")
            return
        note_handle, old_parent = ours
        # A parent we cannot tell now (the name became ambiguous) stays as it is.
        content = _content(wanted, old_parent if parent is None else parent)
        if content.hash == stored:
            plan.unchanged += 1
        else:
            plan.changes.append(PlaceChange(key, place.handle, content,
                                            note_handle=note_handle, old_parent=old_parent))

    def _parent(self, spec, plan: Plan, handles: dict[str, str]) -> str | None:
        """Handle of the parent, "" for none, None when it cannot be told."""
        if spec is None:
            return ""
        if isinstance(spec, str):
            return handles.get(spec)
        found = self.index.others.get(spec["name"], [])
        if len(found) == 1:
            return found[0].handle
        plan.remarks.append(f'community "{spec["name"]}": {len(found)} places of that name in'
                            " the tree, no parent set from it")
        return None

    def _links(self, links: list[dict], plan: Plan, handles: dict[str, str]) -> None:
        plots: dict[str, set[str]] = defaultdict(set)       # source -> plot keys
        missing = set()
        for link in links:
            source = self.index.source(link["document"], link["title"])
            if source:
                plots[source].add(link["place"])
            else:
                missing.add(link["document"])
        if missing:
            plan.remarks.append(f"{len(missing)} documents have no source in the tree")
        for event, sources in self.index.events_without_place(plan.tag):
            keys = set().union(*(plots.get(s, set()) for s in sources))
            # One paper about two plots does not say which of them the event was on.
            if len(keys) == 1 and (place := handles.get(keys.pop())):
                plan.links.append((event, place))


def _content(wanted: dict, parent: str) -> Content:
    return Content(wanted["name"], wanted["type"], wanted["lat"] or "", wanted["lon"] or "",
                   wanted["note"], parent)


# ------------------------------------------------------------ writing and reading back

class PlaceWriter:
    """Carries out a plan in one transaction."""

    def __init__(self, db):
        self.db = db

    def write(self, plan: Plan, transaction: str) -> None:
        with DbTxn(transaction, self.db) as trans:
            tag = self._tag(plan.tag, trans)
            for change in plan.changes:
                self._place(change, tag, trans)
            for event_handle, place_handle in plan.links:
                event = self.db.get_event_from_handle(event_handle)
                event.set_place_handle(place_handle)
                event.add_tag(tag)
                self.db.commit_event(event, trans)

    def _tag(self, name: str, trans) -> str:
        tag = self.db.get_tag_from_name(name)
        if tag is None:
            tag = Tag()
            tag.set_name(name)
            self.db.add_tag(tag, trans)
        return tag.handle

    def _place(self, change: PlaceChange, tag: str, trans) -> None:
        if change.new:
            place = Place()
            place.set_handle(change.handle)
        else:
            place = self.db.get_place_from_handle(change.handle)
        content = change.content
        name = place.get_name()             # keeps the language and date a person may have set
        name.set_value(content.name)
        place.set_name(name)
        place.set_type(PlaceType(content.type))
        place.set_latitude(content.lat)
        place.set_longitude(content.lon)
        place.set_code(change.code)
        place.add_tag(tag)
        if content.parent != change.old_parent:
            refs = [r for r in place.get_placeref_list() if r.ref != change.old_parent]
            if content.parent:
                ref = PlaceRef()
                ref.set_reference_handle(content.parent)
                refs.insert(0, ref)
            place.set_placeref_list(refs)
        self._note(place, change, trans)
        (self.db.add_place if change.new else self.db.commit_place)(place, trans)

    def _note(self, place, change: PlaceChange, trans) -> None:
        if change.note_handle:
            note = self.db.get_note_from_handle(change.note_handle)
            if note.get() != change.content.note:
                note.set_styledtext(StyledText(change.content.note))
                self.db.commit_note(note, trans)
        else:
            note = Note()
            note.set_styledtext(StyledText(change.content.note))
            note.set_type(NoteType.RESEARCH)
            place.add_note(self.db.add_note(note, trans))


def counts(db) -> dict[str, int]:
    return {"places": db.get_number_of_places(), "notes": db.get_number_of_notes(),
            "events": db.get_number_of_events()}


class Verifier:
    """Reads back what a plan should have left in the tree."""

    def __init__(self, db):
        self.db = db

    def problems(self, plan: Plan, before: dict[str, int]) -> list[str]:
        found = []
        for change in plan.changes:
            place = self.db.get_place_from_handle(change.handle)
            ours = match(self.db, place, change.content.hash)
            if place.get_code() != change.code or not ours or ours[1] != change.content.parent:
                found.append(f"{change.key}: the place is not as written")
        for event, place_handle in plan.links:
            if self.db.get_event_from_handle(event).get_place_handle() != place_handle:
                found.append(f"event {event}: no place")
        expected = dict(before)
        expected["places"] += sum(c.new for c in plan.changes)
        expected["notes"] += sum(not c.note_handle for c in plan.changes)
        found += [f"{kind}: {now}, expected {expected[kind]}"
                  for kind, now in counts(self.db).items() if now != expected[kind]]
        return found


# ------------------------------------------------------------ the two trees

class TreeSource(ABC):
    @abstractmethod
    def open(self, readonly: bool = False):
        """Context manager giving the database."""

    def written(self) -> None:
        """Called after a successful write."""


class CopiedTree(TreeSource):
    """A copy of the tree in a folder: the rehearsal."""

    def __init__(self, folder: str):
        self.folder = folder

    @contextmanager
    def open(self, readonly: bool = False):
        db = make_database("sqlite")
        db.load(self.folder)
        try:
            yield db
        finally:
            db.close()


class LiveTree(TreeSource):
    """The tree Gramps Web serves."""

    def __init__(self):
        if not os.environ.get("GRAMPSWEB_SECRET_KEY"):
            with open("/app/secret/secret", encoding="utf-8") as f:
                os.environ["GRAMPSWEB_SECRET_KEY"] = f.read().strip()
        from gramps_webapi.app import create_app
        from gramps_webapi.dbmanager import WebDbManager

        self._app = create_app()
        with self._app.app_context():
            manager = WebDbManager(name=self._app.config["TREE"])
            self._tree, self.folder = manager.dirname, manager.path
        # Write as the tree owner (highest role), like sync_tree.py.
        users = sqlite3.connect("/app/users/users.sqlite")
        self._user = users.execute("SELECT id FROM users ORDER BY role DESC LIMIT 1").fetchone()[0]
        users.close()

    @contextmanager
    def open(self, readonly: bool = False):
        from gramps_webapi.api.util import close_db, get_db_outside_request

        with self._app.app_context():
            db = get_db_outside_request(tree=self._tree, view_private=True, readonly=readonly,
                                        user_id=self._user)
            try:
                yield db
            finally:
                close_db(db)

    def written(self) -> None:
        """Make the new places findable; the slow semantic index is left to reimport.sh."""
        from gramps_webapi.api.tasks import _search_reindex_incremental

        print("updating the search index", flush=True)
        try:
            with self._app.app_context():
                _search_reindex_incremental(tree=self._tree, user_id=self._user, semantic=False)
        except Exception as exc:  # noqa: BLE001 - written already; search can be rebuilt
            print(f"search index not updated: {type(exc).__name__}: {exc}")

    def snapshot(self, folder: str) -> None:
        os.makedirs(folder, exist_ok=True)
        for source, name in ((f"{self.folder}/sqlite.db", "sqlite.db"),
                             (f"{self.folder}/undo.db", "undo.db"),
                             ("/app/users/users.sqlite", "users.sqlite")):
            if os.path.exists(source):
                copy = sqlite3.connect(os.path.join(folder, name))
                sqlite3.connect(source).backup(copy)    # consistent while the site runs
                copy.close()
        with open(os.path.join(folder, "database.txt"), "w", encoding="utf-8") as f:
            f.write("sqlite")


# ------------------------------------------------------------ the run

def load_payload(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
        keys = [p["key"] for p in payload["places"]]
        for p in payload["places"]:
            _content(p, ""), p["parent"]
        for link in payload["links"]:
            link["place"], link["document"], link["title"]
        if not payload["tag"] or len(set(keys)) != len(keys):
            raise ValueError("no tag, or a key twice")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refused(f"{path} is not a usable gramps-land.json: {exc!r}") from None
    return payload


def run(source: TreeSource, payload: dict) -> int:
    with source.open() as db:
        if not db.get_number_of_people():
            raise Refused("the tree has no people: is this the right tree?")
        plan = Planner(TreeIndex(db)).plan(payload)
        before = counts(db)
        writes = bool(plan.changes or plan.links)
        if writes:
            PlaceWriter(db).write(plan, TRANSACTION)
        problems = Verifier(db).problems(plan, before)
        after = counts(db)
    new = sum(c.new for c in plan.changes)
    print(f"places: {new} new, {len(plan.changes) - new} updated, {plan.unchanged} unchanged,"
          f" {plan.left} left alone")
    print(f"events given a place: {len(plan.links)}")
    for text in plan.remarks:
        print(f"  - {text}")
    for label, numbers in (("before", before), ("after", after)):
        print(f"{label}: " + ", ".join(f"{kind} {n}" for kind, n in numbers.items()))
    print("verify: " + ("; ".join(problems) or "ok"), flush=True)
    if writes and not problems:
        source.written()
    return 3 if problems else 0


def main(argv: list[str]) -> int:
    copy = os.environ.get("GP_DRYRUN_DIR")
    try:
        if argv == ["--check"]:
            with LiveTree().open(readonly=True) as db:
                print(f"the live tree opens: {db.get_number_of_people()} people")
            return 0
        if len(argv) == 2 and argv[0] == "--snapshot":
            LiveTree().snapshot(argv[1])
            return 0
        if len(argv) != 1:
            raise Refused("usage: add_land.py gramps-land.json | --check | --snapshot FOLDER")
        payload = load_payload(argv[0])
        return run(CopiedTree(copy) if copy else LiveTree(), payload)
    except Refused as exc:
        print(f"refused, nothing written: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
