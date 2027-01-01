"""A first draft of the land file, proposed from the facts of the archive.

One document becomes one step; steps that speak of the same parcel become one
plot. Everything here is deterministic: no model is asked, so the same archive
always gives the same draft.

The draft is wrong in places, and it says where. Handwriting is read with
errors, sellers and buyers get mixed up, one contract exists in several copies.
So every doubt is written into ``check`` of its step in plain words, nothing is
marked as compared with the scan, and no plot gets a place on the map: these
three are for people.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from itertools import chain, count
from typing import ClassVar

from ..translit import slug
from .archive import LandArchive
from .dates import HistoricDate
from .grouping import CopyMerger, Group, PlotGrouper, note_divided
from .model import Plot, Step
from .names import PersonName, same_person
from .papers import Paper, PaperReader, by_number
from .units import UnitSystem


class PlotBuilder:
    """Papers of a group -> a plot of the land file."""

    def __init__(self, units: UnitSystem):
        self.units = units

    def build(self, group: Group, ident: str) -> Plot:
        parcels = sorted(group.numbers, key=by_number)
        steps = [self._step(p, parcels) for p in group.papers]
        # A paper about some of the parcels tells nothing about the size of all of them.
        sizes = [s.size for p, s in zip(group.papers, steps) if s.size and p.parcels == parcels]
        folios = sorted({f for p in group.papers for f in p.folios}, key=int)
        return Plot(ident, self._title(group, parcels), parcels=parcels, register=folios,
                    community=group.commune.name, size=self._one_size(sizes), steps=steps)

    @staticmethod
    def _title(group: Group, parcels: list[str]) -> str:
        if parcels:
            return f"Parcel{'s' * (len(parcels) > 1)} {', '.join(parcels)}"
        return f"Register folio {min(group.folios)}" if group.folios else f"Land in {group.first}"

    def _one_size(self, sizes: list[str]) -> str:
        """The size all papers agree on; a share or a strip among them leaves it open."""
        by_m2 = {self.units.parse(s): s for s in sizes}
        return next(iter(by_m2.values())) if len(by_m2) == 1 and None not in by_m2 else ""

    def _step(self, p: Paper, parcels: list[str]) -> Step:
        what, doubts = [], list(p.doubts)
        giver, receiver, neighbours = (self._people(names, doubts)
                                       for names in (p.giver, p.receiver, p.neighbours))
        if not giver and p.kind != "register":      # a register only says who owns it
            doubts.append("nobody read as giving the land")
        if not receiver:
            doubts.append("nobody read as receiving the land")
        doubts += [f"{n} is read both as giving and as receiving the land" for n in giver
                   if any(same_person(n, m) for m in receiver)]
        if p.parcels and p.parcels != parcels:
            what.append(f"parcel {', '.join(p.parcels)}")
        if p.houses:
            what.append(f"house no. {', '.join(p.houses)}")
        sizes = list({self.units.parse(s) or s: s for s in p.sizes}.values())
        if len(sizes) == 1 and self.units.parse(sizes[0]) is None:
            doubts.append(f"size “{sizes[0]}” is not understood")
        for name, values in (("sizes", sizes), ("prices", p.prices)):
            if len(values) > 1:
                what.append(f"{name} read: {'; '.join(values)}")
                doubts.append(f"several {name} read; which one belongs to this plot?")
        return Step(
            date=p.date, kind=p.kind, giver=giver, receiver=receiver, what="; ".join(what),
            size=sizes[0] if len(sizes) == 1 else "",
            price=p.prices[0] if len(p.prices) == 1 else "",
            neighbours=neighbours, documents=p.documents, lines=p.lines, check=doubts)

    @staticmethod
    def _people(names: list[str], doubts: list[str]) -> list[str]:
        """One entry per person, in the fullest spelling; merged readings go to the doubts."""
        out: list[str] = []
        for name in names:
            new = PersonName.parse(name)
            i = next((i for i, n in enumerate(out) if new.may_be(PersonName.parse(n))), None)
            if i is None:
                out.append(name)
                continue
            old = PersonName.parse(out[i])
            if new != old:
                doubts.append(f"“{out[i]}” and “{name}” taken as one person")
            if (len(new.words), bool(new.father)) > (len(old.words), bool(old.father)):
                out[i] = name
        return out


class PlotDrafter:
    """Archive -> proposed plots, each with its history and its doubts."""

    def __init__(self, conn: sqlite3.Connection, known: set[str], units: UnitSystem,
                 years: tuple[int, int]):
        self.archive, self.known = LandArchive(conn), known
        self.reader, self.grouper = PaperReader(units, years), PlotGrouper()
        self.copies, self.builder = CopyMerger(), PlotBuilder(units)

    def propose(self) -> list[Plot]:
        papers = [self.reader.read(d) for d in self.archive.documents(self.known)]
        groups = self.grouper.group(papers)
        for g in groups:
            g.papers.sort(key=lambda p: (_when(p.date), p.documents))
            g.papers = self.copies.merge(g.papers)
            g.papers.sort(key=lambda p: _when(p.date))
        groups.sort(key=self._order)
        idents = self._idents(groups)
        note_divided(groups, idents)
        return [self.builder.build(g, i) for g, i in zip(groups, idents)]

    @staticmethod
    def _order(g: Group) -> tuple:
        """Parcels by number, then folios, then papers that name neither."""
        if g.numbers:
            return (0, by_number(min(g.numbers, key=by_number)), g.first)
        if g.folios:
            return (1, (int(min(g.folios)),), g.first)
        return (2, _when(g.papers[0].date), g.first)

    @staticmethod
    def _idents(groups: list[Group]) -> list[str]:
        out: list[str] = []
        for g in groups:
            if g.numbers:
                number = min(g.numbers, key=by_number)
                ident = slug(number if number.startswith("bld") else f"p{number}")
            else:
                ident = f"folio{min(g.folios)}" if g.folios else slug(g.first)
            out.append(next(i for i in chain([ident], (f"{ident}-v{n}" for n in count(2)))
                            if i not in out))
        return out


def _when(date: str) -> tuple:
    """Undated papers last, as in the land file."""
    return HistoricDate.parse(date).sort_key if date else (9999, 0, 0, 0)


# ------------------------------------------------------------ the draft as a file

class DraftWriter:
    HEADER = """\
# Plots proposed from the papers of the archive. This is a DRAFT: the machine made
# it from recognised handwriting, and some of it is wrong.
#
# What to do with it, one step at a time:
#   1. Open the document of the step and compare names, date, parcels and size.
#   2. `check` lists what is doubtful. Settle each point, then delete it.
#   3. Correct what is wrong and set `checked = true`.
#   4. Move the plot to your land file (config/land.toml). No command changes that
#      file, and the next draft leaves out the documents it already refers to.
#
# Plots may be joined or taken apart: move the [[plots.steps]] blocks.
# `certainty` stays "unknown" until you know where the plot was.
# Then run `metrikon land check`.
"""
    # Keys of the file that are called otherwise in Python (``from`` is a reserved word).
    _KEYS: ClassVar = {"giver": "from", "receiver": "to"}
    # Shown even when empty: a person has to fill them in.
    _ALWAYS = ("date", "giver", "receiver", "checked")

    def to_toml(self, plots: list[Plot]) -> str:
        out = [self.HEADER]
        for p in plots:
            out += ["\n[[plots]]", *self._pairs(p)]
            for s in p.steps:
                out += ["\n[[plots.steps]]", *self._pairs(s)]
        return "\n".join(out) + "\n"

    def _pairs(self, item: Plot | Step) -> Iterator[str]:
        for name in item.__dataclass_fields__:
            v = getattr(item, name)
            if name != "steps" and (v or name in self._ALWAYS):
                yield f"{self._KEYS.get(name, name)} = {self._value(v, tall=name == 'check')}"

    def _value(self, v, tall: bool = False) -> str:
        if isinstance(v, bool):
            return str(v).lower()
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, (list, tuple)):
            items = [self._value(x) for x in v]
            tall_list = "[\n" + "".join(f"  {x},\n" for x in items) + "]"
            return tall_list if tall else f"[{', '.join(items)}]"
        # A JSON string is a TOML string, except that TOML also escapes DEL.
        return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")
