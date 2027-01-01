"""Contradictions and gaps in the land file: ``metrikon land check``.

Every check is one ``Rule``. An *error* means the page would be wrong or cannot
be built; a *warning* is something a person should look at, and it may well
turn out to be right: old papers are incomplete.
"""
from __future__ import annotations

import re
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass

from .dates import HistoricDate
from .model import CERTAINTY, KINDS, Land, Plot, Step
from .names import same_person
from .units import UnitSystem


@dataclass(frozen=True)
class Problem:
    level: str                          # error | warning
    where: str                          # "plot p101"
    text: str


class Rule(ABC):
    """One thing that can be wrong in a land file."""

    @abstractmethod
    def problems(self, land: Land) -> Iterator[Problem]:
        ...


class LandChecker:
    def __init__(self, rules: list[Rule]):
        self.rules = rules

    def problems(self, land: Land) -> list[Problem]:
        """What all rules found, errors first."""
        found = [p for rule in self.rules for p in rule.problems(land)]
        return sorted(found, key=lambda p: p.level != "error")


def default_rules(units: UnitSystem, year_max: int) -> list[Rule]:
    return [MapFileRule(), AreaRule(), WordsRule(), CertaintyRule(), DateRule(year_max),
            OwnerRule(), SizeRule(units), ParcelOnceRule(), SourceRule(), ComparedRule()]


# ------------------------------------------------------------ rules

def _date(step: Step) -> HistoricDate | None:
    try:
        return HistoricDate.parse(step.date)
    except ValueError:
        return None


def _label(step: Step) -> str:
    """How a person finds the step in the file."""
    return step.date or f"undated step ({', '.join(step.documents) or 'no document'})"


def _steps(land: Land) -> Iterator[tuple[str, Plot, Step]]:
    for plot in land.plots:
        for step in plot.steps:
            yield f"plot {plot.id}", plot, step


class MapFileRule(Rule):
    def problems(self, land):
        for m in land.maps:
            if not m.file.is_file():
                yield Problem("error", f"map {m.id}", f"there is no file {m.file}")


class AreaRule(Rule):
    def problems(self, land):
        for p in land.plots:
            if p.area and not land.area(p.area):
                yield Problem("error", f"plot {p.id}", f"there is no area {p.area!r} in [[areas]]")


class WordsRule(Rule):
    """Words the page has a translation and a drawing for."""

    def problems(self, land):
        for p in land.plots:
            if p.certainty not in CERTAINTY:
                yield Problem("error", f"plot {p.id}", f"certainty {p.certainty!r} is not known;"
                              f" use one of: {', '.join(CERTAINTY)}")
        for where, _, s in _steps(land):
            if s.kind not in KINDS:
                yield Problem("error", where, f"{_label(s)}: kind {s.kind!r} is not known;"
                              f" use one of: {', '.join(KINDS)}")


class CertaintyRule(Rule):
    """The place on the map and the certainty have to say the same."""

    def problems(self, land):
        for p in land.plots:
            where, drawn = f"plot {p.id}", bool(p.at or p.outline)
            if p.certainty in ("field", "unknown") and drawn:
                yield Problem("error", where, f"a place is given, but certainty is {p.certainty!r}:"
                              " remove `at` and `outline`, or say how sure the place is")
            elif p.certainty == "exact" and not drawn:
                yield Problem("error", where, "certainty is 'exact', but there is no `at` or"
                              " `outline`")
            elif p.certainty == "likely" and not drawn:
                yield Problem("warning", where, "certainty is 'likely', but there is no `at` or"
                              " `outline`, so the map shows nothing")
            elif p.certainty == "field" and not p.area:
                yield Problem("warning", where, "certainty is 'field', but `area` does not say"
                              " which field, so the map shows nothing")


class DateRule(Rule):
    def __init__(self, year_max: int):
        self.year_max = year_max

    def problems(self, land):
        for where, _, s in _steps(land):
            if not s.date:
                continue
            d = _date(s)
            if d is None:
                yield Problem("error", where, f"{s.date!r} is not a date; write 1904-12-13,"
                              " 1904-12, 1904, 1904~ (about), 1843/1845 or ../1863 (before)")
            elif (d.last or d.first).year > self.year_max:
                yield Problem("warning", where, f"{s.date}: later than the last year of the archive"
                              f" ({self.year_max})")


class OwnerRule(Rule):
    """Somebody gives a plot away that, as far as the file tells, was never theirs.

    The givers of the first step are taken at their word. After that an owner
    is whoever received the plot. Nobody stops being an owner by giving: people
    gave shares and strips, and papers rarely say how much was left.
    """
    # The land is used or pledged, not handed over.
    NOT_OWNERS = ("lease", "mortgage")

    def problems(self, land):
        for p in land.plots:
            yield from self._plot(p)

    def _plot(self, plot: Plot) -> Iterator[Problem]:
        dated = [(s, d) for s in plot.steps if (d := _date(s)) and (s.giver or s.receiver)]
        if not dated:
            return
        # An undated paper may be older than any other.
        trusted = list(dated[0][0].giver) + [
            n for s in plot.steps if not _date(s) for n in self._owners(s)]
        for s, d in dated[1:]:
            had = trusted + [n for t, e in dated if t is not s and self._may_precede(e, d)
                             for n in self._owners(t)]
            for giver in s.giver:
                if any(same_person(giver, n) for n in had):
                    continue
                yield Problem("warning", f"plot {plot.id}", f"{_label(s)}: {giver} gives the plot,"
                              " but no earlier paper says this person had it")
                trusted.append(giver)               # once is enough

    def _owners(self, step: Step) -> list[str]:
        return [] if step.kind in self.NOT_OWNERS else step.receiver

    @staticmethod
    def _may_precede(a: HistoricDate, b: HistoricDate) -> bool:
        """Whether a can be before b: "1904" can be earlier than "1904-03-05"."""
        if a.first is None or b.last is None:
            return True
        return ((a.first.year, a.first.month, a.first.day)
                <= (b.last.year, b.last.month or 12, b.last.day or 31))


class SizeRule(Rule):
    def __init__(self, units: UnitSystem):
        self.units = units

    def problems(self, land):
        for p in land.plots:
            sizes = [("", p.size)] + [(f"{_label(s)}: ", s.size) for s in p.steps]
            for prefix, size in sizes:
                if size and self.units.parse(size) is None:
                    yield Problem("warning", f"plot {p.id}", f"{prefix}the size “{size}” is not"
                                  f" understood ([land] units = {self.units.name!r})")


class ParcelOnceRule(Rule):
    """One parcel number in one commune is one piece of land."""

    def problems(self, land):
        seen: dict[str, list[Plot]] = {}
        for p in land.plots:
            for number in p.parcels:
                others = seen.setdefault(re.sub(r"\s*/\s*", "/", number.strip().casefold()), [])
                for o in others:
                    if o is not p and self._one_commune(o, p):
                        yield Problem("warning", f"plot {p.id}",
                                      f"parcel {number} is also in plot {o.id}")
                others.append(p)

    @staticmethod
    def _one_commune(a: Plot, b: Plot) -> bool:
        x, y = a.community.strip().casefold(), b.community.strip().casefold()
        return not x or not y or x == y


class SourceRule(Rule):
    def problems(self, land):
        for where, _, s in _steps(land):
            if not s.documents:
                yield Problem("warning", where, f"{s.date or 'undated step'}: no document,"
                              " so nobody can verify it")


class ComparedRule(Rule):
    """One line per plot: a fresh draft would otherwise drown everything else."""

    def problems(self, land):
        for p in land.plots:
            n = sum(not s.checked for s in p.steps)
            if n:
                yield Problem("warning", f"plot {p.id}",
                              f"{n} of {len(p.steps)} steps not yet compared with the scan")


class ArchiveDocumentsRule(Rule):
    """A mistyped document id would break the link to the scan silently."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def problems(self, land):
        known = {r[0] for r in self.conn.execute("SELECT id FROM document")}
        for where, _, s in _steps(land):
            for d in s.documents:
                if d not in known:
                    yield Problem("warning", where,
                                  f"{_label(s)}: document {d!r} is not in the archive")
