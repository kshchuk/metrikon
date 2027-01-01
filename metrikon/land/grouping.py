"""Which papers tell of one event, and which events belong to one plot."""
from __future__ import annotations

from collections.abc import Iterable

from .names import same_person
from .papers import Paper, base_number, by_number


class CopyMerger:
    """Several papers about one event: the contract, its copy, the decree that approves it.

    They are one step when the full date and the parcels are the same and the
    people agree on at least one side. The last condition keeps apart two deals
    of one day in which the buyer of the first sells in the second. A year alone
    is not enough, and neither are equal names: families sold to each other often.
    """

    def merge(self, papers: list[Paper]) -> list[Paper]:
        out: list[Paper] = []
        # The contract itself leads, a decree or a register entry follows it.
        for p in sorted(papers, key=lambda p: p.kind in ("inheritance", "register")):
            original = next((q for q in out if self._one_event(q, p)), None)
            if original:
                original.absorb(p)
            else:
                out.append(p)
        return out

    @staticmethod
    def _one_event(a: Paper, b: Paper) -> bool:
        if len(a.date) != len("1904-12-13") or a.date != b.date or not a.parcels or (
                a.parcels != b.parcels):
            return False
        def agree(xs: list[str], ys: list[str]) -> bool:
            return any(same_person(x, y) for x in xs for y in ys)
        return (not (a.giver or a.receiver) or not (b.giver or b.receiver)
                or agree(a.giver, b.giver) or agree(a.receiver, b.receiver)
                # The same two people with their roles mixed up in one of the papers.
                or (agree(a.giver, b.receiver) and agree(a.receiver, b.giver)))


class Group:
    """Papers about one plot."""

    def __init__(self, paper: Paper):
        self.papers = [paper]
        self.numbers = set(paper.parcels)
        # Only the folio of the papers that made the plot: a paper that joins by a
        # folio and names another one must not pull in the papers of that one too.
        self.folios = set(paper.folios if paper.parcels else paper.folios[:1])
        self.commune = paper.commune

    def take(self, other: Group) -> None:
        self.papers += other.papers
        self.numbers |= other.numbers
        self.folios |= other.folios
        self.commune = self.commune if self.commune.name else other.commune

    @property
    def first(self) -> str:
        """How a doubt refers to the plot before it has an id."""
        return self.papers[0].documents[0]


class PlotGrouper:
    """Which papers speak of the same plot.

    Only the full parcel number in the same commune ties papers together; for
    papers without one, the register folio does. Chains are the danger here: one
    decree that lists everything a family owned would glue all its plots into
    one. So a plot never grows beyond MAX_PARCELS numbers, and a folio, which
    covers many parcels, never joins two plots that already exist.
    """
    # More than that is a list of property, not a plot. Measured on the plots of one real
    # archive, put together by hand (39 papers, 46 pairs about the same plot): a limit of 8
    # finds 25 pairs, 12 finds 32, neither joins anything wrong; 20 finds 40 and 4 wrong ones.
    MAX_PARCELS = 12

    def group(self, papers: Iterable[Paper]) -> list[Group]:
        # Sure and narrow papers first: they make the plots, the others find theirs.
        order = sorted(papers, key=lambda p: (
            not p.commune.name, len(p.parcels), p.date, p.documents))
        plots: list[Group] = []
        for p in order:
            if p.parcels:
                self._by_parcel(p, plots)
        by_folio: list[Group] = []
        for p in order:
            if not p.parcels:
                self._by_folio(p, plots, by_folio)
        return plots + by_folio

    def _by_parcel(self, paper: Paper, plots: list[Group]) -> None:
        new = Group(paper)
        near = [g for g in plots if g.numbers & new.numbers and g.commune.may_be(new.commune)]
        if not self._one_commune(near):
            paper.doubts.append("the same parcel number is known in several villages, and this"
                                " paper names none of them: see "
                                + ", ".join(g.first for g in near))
            near = []
        if near and not new.commune.name:
            paper.doubts.append("put here by the parcel number alone, without the village")
        for g in sorted(near, key=lambda g: -len(g.numbers & new.numbers)):
            shared = ", ".join(sorted(g.numbers & new.numbers, key=by_number))
            if g.numbers == new.numbers or len(g.numbers | new.numbers) <= self.MAX_PARCELS:
                new.take(g)
                plots.remove(g)
            else:
                paper.doubts.append(f"parcel {shared} is also in the plot of {g.first}; not joined,"
                                    " because together they list too many parcels for one plot")
        plots.append(new)

    def _by_folio(self, paper: Paper, plots: list[Group], by_folio: list[Group]) -> None:
        new = Group(paper)
        for groups in (plots, by_folio):
            near = [g for g in groups if g.folios & new.folios and g.commune.may_be(new.commune)]
            if len(near) == 1:
                paper.doubts.append(f"put here only by the register folio {paper.folios[0]}")
                near[0].papers.append(paper)
                return
            if near:
                paper.doubts.append(f"register folio {paper.folios[0]} covers several plots: see "
                                    + ", ".join(g.first for g in near))
        by_folio.append(new)

    @staticmethod
    def _one_commune(groups: list[Group]) -> bool:
        return all(a.commune.may_be(b.commune) for a in groups for b in groups)


def note_divided(groups: list[Group], idents: list[str]) -> None:
    """101/2 may be a part of 101. They stay two plots, and the first step says so."""
    families: dict[str, list[tuple[str, str, Group]]] = {}
    for g, ident in zip(groups, idents):
        for number in sorted(g.numbers, key=by_number):
            families.setdefault(base_number(number), []).append((number, ident, g))
    for base, family in families.items():
        for number, _, g in family:
            akin = [(n, i) for n, i, other in family
                    if n not in g.numbers and other.commune.may_be(g.commune)]
            whole = [x for x in akin if x[0] == base]
            listed = ", ".join(f"{n} (plot {i})" for n, i in whole or akin)
            paper = next(p for p in g.papers if number in p.parcels)
            if whole:
                paper.doubts.append(f"{number} may be part of {listed}")
            elif akin and number == base:
                paper.doubts.append(f"{number} may have been divided into {listed}")
            elif akin:
                paper.doubts.append(f"{number} may have been one parcel with {listed}")
