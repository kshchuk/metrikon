"""From a document to what it says: kind, parcels, folio, village, date and people.

Each reader knows one of these and returns a doubt in plain words when it is not sure.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from .. import places
from ..facts import NEAR_MIN
from .archive import Document
from .dates import Day, HistoricDate
from .names import close, same_person
from .units import UnitSystem

_KIND_BY_TYPE = {"inheritance": "inheritance", "land-register": "register"}
# Polish, German, Ukrainian, Latin stems of the words by which a contract names itself.
_KIND_WORDS = {k: re.compile(rf"\b(?:{p})\w*", re.IGNORECASE) for k, p in {
    "gift": r"darow|daruj|donacj|schenkung|schenkt|geschenk|дарув|дарую|дарова|подарув|donatio",
    "dowry": r"posag|wian(?:o|a|em|nego)\b|mitgift|heirath?sgut|посаг|придане|віно\b|віна\b|dotal",
    "exchange": r"zamian|zamieni|tausch|vertausch|обмін|заміню|permutat|commutat",
    "lease": r"(?:wy)?dzier[żz]aw|naj(?:em|mu)\b|arend|(?:ver)?pacht|оренд|аренд|дзержав|locatio",
    "sale": r"kupn|kupuj|sprzeda|kauf|verkauf|verkäuf|купівл|купч|купує|прода|empti|vendit|vendid",
}.items()}


class KindReader:
    """What kind of event a paper is about: from its type, for contracts from its words."""
    # A contract says what it is in its first lines; further down it also tells
    # how the seller once got the land.
    HEAD = 8

    def read(self, doc: Document) -> tuple[str, str]:
        """(kind, doubt); an empty doubt means the paper says it itself."""
        if "contract" not in doc.types:
            return next((k for t, k in _KIND_BY_TYPE.items() if t in doc.types), "other"), ""
        text = [t for _, t in doc.lines]
        for part in (text[:self.HEAD], text):
            found = self._found("\n".join(part))
            if len(found) == 1:
                return next(iter(found)), ""
        if not found:
            return "sale", "no word says what kind of contract it is; taken as a sale"
        kind = "sale" if "sale" in found else next(iter(found))
        return kind, (f"taken as “{kind}”, but the text has words of several kinds: "
                      + ", ".join(f"{k} (“{w}”)" for k, w in found.items()))

    def _found(self, text: str) -> dict[str, str]:
        return {k: m.group() for k, p in _KIND_WORDS.items() if (m := p.search(text))}


class ParcelReader:
    """Parcel numbers as papers list them: "1034/1, 1035/2", "1050-1052", "parc. bud. 163".

    Building parcels have their own numbering in a commune, so they get the
    prefix "bld". What cannot be read for certain is left out and reported: a
    wrong number would tie the step to somebody else's land.
    """
    LONGEST_RANGE = 10
    _NUMBER = r"[1-9]\d{0,4}(?:/\d{1,3})?[a-k]?|[1-9]\d{0,4}/[a-k]"
    _ONE = re.compile(_NUMBER)
    _RANGE = re.compile(rf"({_NUMBER})[-–—]({_NUMBER})")
    _BUILDING = re.compile(r"\bbud|\bbau|\bбуд|\bp\.?\s?b\b|\bпб\b")
    _GROUND = re.compile(r"\bgr|\bpar[cz]|\bпарц|\b[гґ]р|\bp\.?\s?gr?\b")
    _SHARE = re.compile(r"cz[eę][sś]|част|\bteil|udzia|пай|połow|полов")
    _NOT_A_PARCEL = re.compile(r"\s*(?:r\b|roku|rok\b|р\b|рок|zł|kor|kr\b|fl\b|rub|зол|крон|руб|%)")

    def __init__(self, units: UnitSystem):
        self.units = units

    def read(self, text: str) -> tuple[list[str], bool]:
        """(numbers, whether the whole text was understood)."""
        t = re.sub(r"(?<=\d)\s*([/–—-])\s*(?=\d)", r"\1", text.lower())
        out, clear, building, end = [], True, False, 0
        for m in re.finditer(r"\d[^\s,;:()+]*", t):
            before, end = t[end:m.start()], m.end()
            if self._BUILDING.search(before):
                building = True
            elif self._GROUND.search(before):
                building = False
            token = m.group().rstrip(".'\"”")
            if self._is_something_else(t[m.end():]):
                continue
            if self._is_share(token, t):
                clear = False
                continue
            numbers, understood = self._numbers(token)
            clear = clear and understood
            out += [f"bld {n}" if building else n for n in numbers]
        return list(dict.fromkeys(out)), clear and bool(out)

    def _is_something_else(self, after: str) -> bool:
        """A size, a sum or a year that stands in the same line."""
        word = re.match(r"\s*([^\W\d]{2,}|□?°)", after)        # one letter may be "a" = "and"
        return bool(self._NOT_A_PARCEL.match(after)
                    or word and self.units.parse(f"1 {word.group(1)}"))

    def _is_share(self, token: str, text: str) -> bool:
        """"1/3" in "1/3 część parceli 1034"."""
        m = re.fullmatch(r"(\d)/(\d{1,2})", token)
        return bool(m and int(m.group(1)) < int(m.group(2)) and self._SHARE.search(text))

    def _numbers(self, token: str) -> tuple[list[str], bool]:
        if self._ONE.fullmatch(token):
            return [token], True
        m = self._RANGE.fullmatch(token)
        if not m:
            return [], False
        a, b = m.groups()
        if a.isdigit() and b.isdigit():
            if int(a) < int(b) <= int(a) + self.LONGEST_RANGE:
                return [str(n) for n in range(int(a), int(b) + 1)], True
            return ([a, b] if int(a) < int(b) else []), False       # "1050-2" may mean 1050/2
        return [n for n in (a, b) if int(base_number(n)) >= int(base_number(a))], False


def base_number(number: str) -> str:
    """The number a parcel had before it was divided: 101/2 -> 101."""
    return re.sub(r"(?:/.*|(?<=\d)[a-k])$", "", number)


def by_number(number: str) -> tuple:
    """Order of parcels: by value, building parcels last."""
    return (number.startswith("bld"), [int(n) for n in re.findall(r"\d+", number)], number)


# A register folio is not among the facts, but papers name it in set phrases:
# "whl. 401", "wyk. hip. l. 401", "Einlagezahl 401", "вкл. 401".
_FOLIO = re.compile(
    r"(?<!\w)(?:w\.?\s?h\.?\s?[lł]?|[lł]\.?\s?w\.?\s?h|wyk(?:az\w*|\.)?\s*h[iy]p(?:ot\w*)?"
    r"|(?:grundbuchs?)?einlag\w*zahl|einl(?:ag\w*|\.)?[\s-]*z(?:ahl|\.)|grundbuchs?einlage"
    r"|(?-i:E\.?\s?Z)|вкл|вклад\w*(?=\s*(?:ч|№))|вик\w*\.?\s*г?[іи]п(?:от\w*)?"
    r"|г?[іи]пот\w*\s+вик\w*)"
    r"[\s.:,]*(?:(?:liczb\w*|l|nr|no|zahl|z|ч|число|№)[\s.:]*)?([1-9]\d{0,4})(?![\d/])",
    re.IGNORECASE)


def register_folios(lines: list[tuple[str, str]]) -> dict[str, str]:
    """{folio number: line it was read in}; the number may stand on the next line."""
    out: dict[str, str] = {}
    for (line, text), (_, following) in zip(lines, [*lines[1:], ("", "")]):
        for m in _FOLIO.finditer(f"{text} {following}"):
            if m.start() < len(text):
                out.setdefault(m.group(1), line)
    return out


@dataclass(frozen=True)
class Commune:
    """Where the parcels are numbered. ``listed``: the gazetteer knows the place."""
    name: str = ""
    listed: bool = False

    def may_be(self, other: Commune) -> bool:
        """Two places of the gazetteer are compared exactly, other spellings loosely."""
        if not self.name or not other.name or self.name == other.name:
            return True
        a, b = self._skeleton, other._skeleton
        return not (self.listed and other.listed) and (a in b or b in a or close(a, b))

    @cached_property
    def _skeleton(self) -> str:
        return places._key(self.name) or ""


class CommuneReader:
    """Which of the places in a paper is the commune of the land."""
    _WORD = re.compile(r"gmin|gemeinde|громад|гмін|commun|\bwsi\b|\bwieś|sioł|\bсел[оаі]\b|\bс\.",
                       re.IGNORECASE)

    def read(self, doc: Document) -> tuple[Commune, str]:
        text = dict(doc.lines)
        dated = {f.line for f in doc.values("date")}
        ranked: dict[int, list[Commune]] = {}
        for f in doc.values("place"):
            # "Done in Sample Town on 5 May" names the notary's town, not the land.
            rank = 2 if f.line in dated else 0 if self._WORD.search(text.get(f.line, "")) else 1
            name = places.canonical(f.value)
            place = Commune(name or f.value, listed=bool(name))
            group = ranked.setdefault(rank, [])
            if not any(place.may_be(p) for p in group):
                group.append(place)
        best = ranked[min(ranked)] if ranked else [Commune()]
        if len(best) == 1:
            return best[0], ""
        return Commune(), ("several places read: " + ", ".join(p.name for p in best)
                           + "; in which one is the land?")


class DateReader:
    """When it happened, and how far the date can be trusted."""

    def __init__(self, years: tuple[int, int]):
        self.years = years

    def read(self, doc: Document) -> tuple[str, str]:
        """(EDTF date or "", doubt)."""
        facts = doc.values("date")
        read = [(d.first, f.value) for f in facts
                if (d := HistoricDate.from_text(f.value, *self.years))]
        unread = [f"“{f.value}”" for f in facts
                  if not HistoricDate.from_text(f.value, *self.years)]
        if doc.year is None and not read:
            return "", "no date" + (f"; not understood: {', '.join(unread)}" if unread else " read")
        fits = [(d, v) for d, v in read if doc.year is None or self._same_year(doc, d)]
        if not fits:
            start = doc.year // 10 * 10
            year = f"{start}/{start + 9}" if doc.decade else str(doc.year)
            # A date in the text that disagrees with the file name is mostly that
            # of an older contract or a law the paper refers to (see docyear.py).
            says = [f"{d} (“{v}”)" for d, v in read] or unread
            return year, (f"only the {'decade' if doc.decade else 'year'} of the document is known"
                          + (f"; the text reads {', '.join(says)}" if says else ", no date read"))
        best = max((d for d, _ in fits), key=lambda d: bool(d.month) + bool(d.day))
        others = sorted({str(d) for d, _ in fits if not str(best).startswith(str(d))})
        return str(best), (f"several dates read, also {', '.join(others)}:"
                           " more than one event on the paper?" if others else "")

    @staticmethod
    def _same_year(doc: Document, day: Day) -> bool:
        return day.year // 10 == doc.year // 10 if doc.decade else day.year == doc.year


# ------------------------------------------------------------ all of it together

@dataclass
class Paper:
    """What one document, or several copies of one, says about a piece of land."""
    documents: list[str]
    date: str
    kind: str
    commune: Commune
    parcels: list[str]
    folios: list[str]
    giver: list[str]
    receiver: list[str]
    neighbours: list[str]
    sizes: list[str]
    prices: list[str]
    houses: list[str]
    lines: list[str]
    doubts: list[str]

    def absorb(self, copy: Paper) -> None:
        """Take over what another paper about the same event says."""
        self.doubts.append(f"{' and '.join([*self.documents, *copy.documents])} have the same date"
                           " and parcels; taken as one event")
        if copy.kind != self.kind:
            self.doubts.append(f"taken as “{self.kind}”, but {copy.documents[0]} looks like"
                               f" “{copy.kind}”")
        for name in ("documents", "folios", "giver", "receiver", "neighbours", "sizes", "prices",
                     "houses", "lines", "doubts"):
            setattr(self, name, list(dict.fromkeys([*getattr(self, name), *getattr(copy, name)])))


# Roles in the person list that answer "who gives" and "who receives", by kind of step.
_GIVERS = {"inheritance": ("seller", "deceased")}
_RECEIVERS = {"inheritance": ("buyer", "heir"), "register": ("buyer", "owner")}


class PeopleReader:
    """Who gives, who receives, who lives next to it.

    The land facts say who stands in which role, in the grammatical case of
    the text; the person list of the same sheet has the same people with
    normalised names. So a fact is matched to the mention with the same role
    and name, in its own line if there is one.
    """

    def giver(self, doc: Document, kind: str) -> list[str]:
        return self._people(doc, "seller", _GIVERS.get(kind, ("seller",)))

    def receiver(self, doc: Document, kind: str) -> list[str]:
        return self._people(doc, "buyer", _RECEIVERS.get(kind, ("buyer",)))

    def neighbours(self, doc: Document) -> list[str]:
        return self._people(doc, "neighbour", ("neighbour",))

    def _people(self, doc: Document, name: str, roles: tuple[str, ...]) -> list[str]:
        mentions = [m for m in doc.mentions if m.role in roles]
        found = [next((m.name for m in sorted(mentions, key=lambda m: m.line != f.line)
                       if same_person(m.written, f.value)), f.value) for f in doc.values(name)]
        return found or [m.name for m in mentions]


# What a field of the land facts is called in a doubt.
_LABELS = {"seller": "giver", "buyer": "receiver", "parcel_no": "parcel", "area": "size",
           "house_no": "house number"}


class PaperReader:
    """Puts together what the readers of single values found in a document."""

    def __init__(self, units: UnitSystem, years: tuple[int, int]):
        self.kinds, self.people, self.parcels = KindReader(), PeopleReader(), ParcelReader(units)
        self.communes, self.dates = CommuneReader(), DateReader(years)

    def read(self, doc: Document) -> Paper:
        kind, kind_doubt = self.kinds.read(doc)
        date, date_doubt = self.dates.read(doc)
        commune, commune_doubt = self.communes.read(doc)
        parcels, parcel_doubts = self._parcels(doc)
        folios = register_folios(doc.lines)
        giver, receiver = self.people.giver(doc, kind), self.people.receiver(doc, kind)
        neighbours = self.people.neighbours(doc)
        unplaced = "" if parcels or folios else "no parcel number and no register folio read"
        named = {*giver, *receiver, *neighbours}
        lines = [*(f.line for f in doc.facts if f.field != "witness"),
                 *(m.line for m in doc.mentions if m.name in named), *folios.values()]
        return Paper(
            [doc.id], date, kind, commune, parcels, list(folios), giver, receiver, neighbours,
            sizes=self._texts(doc, "area"), prices=self._texts(doc, "price"),
            houses=self._texts(doc, "house_no"),
            lines=list(dict.fromkeys(x for x in lines if x)),
            doubts=[d for d in (date_doubt, kind_doubt, *parcel_doubts, unplaced, commune_doubt,
                                self._weak(doc)) if d])

    def _parcels(self, doc: Document) -> tuple[list[str], list[str]]:
        numbers, doubts = [], []
        for f in doc.values("parcel_no"):
            found, clear = self.parcels.read(f.value)
            numbers += found
            if not clear:
                doubts.append(f"parcel “{f.value}” is not fully understood; taken: "
                              + (", ".join(found) or "nothing"))
        return sorted(set(numbers), key=by_number), doubts

    def _weak(self, doc: Document) -> str:
        weak = [f"{_LABELS.get(f.field, f.field)} “{f.value}”" for f in doc.facts
                if f.grounded < NEAR_MIN and f.field != "witness"]
        return f"weak reading, compare first: {', '.join(weak)}" if weak else ""

    @staticmethod
    def _texts(doc: Document, name: str) -> list[str]:
        return list(dict.fromkeys(f.value for f in doc.values(name)))
