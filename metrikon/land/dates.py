"""Dates of a plot's history, written the EDTF way.

    1904-12-13    1904-12    1904        a day, a month, a year
    1904~                                about 1904
    1843/1845                            between the two (or over the years)
    ../1863       1863/..                before / after

ISO 8601-2 (EDTF) is used because it sorts, it is unambiguous and it says
"about" and "before" without words of any language.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

_MAX_DAY = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

# Month stems: Polish, German, Ukrainian, Russian, Latin/English. The longest match wins.
MONTHS = {
    "stycz": 1, "lut": 2, "marc": 3, "marz": 3, "kwie": 4, "maj": 5, "czerw": 6, "lip": 7,
    "sierp": 8, "wrze": 9, "paźdz": 10, "pazdz": 10, "listop": 11, "grud": 12,
    "січ": 1, "лют": 2, "берез": 3, "квіт": 4, "трав": 5, "мая": 5, "май": 5, "черв": 6,
    "липн": 7, "липц": 7, "серп": 8, "верес": 9, "жовт": 10, "листоп": 11, "груд": 12,
    "янв": 1, "фев": 2, "март": 3, "апр": 4, "июн": 6, "июл": 7, "авг": 8, "сент": 9, "окт": 10,
    "нояб": 11, "дек": 12,
    "jän": 1, "jan": 1, "feb": 2, "märz": 3, "mar": 3, "apr": 4, "mai": 5, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "okt": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
}
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9,
          "x": 10, "xi": 11, "xii": 12}
_MONTH = re.compile(r"\b(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")")
# "20/5", "6. V."; but "1 i 2 maja" is "1 and 2 May", not the first of January.
_DAY_MONTH = re.compile(r"(?<!\d)(\d{1,2})(?:\s*[./-]\s*|\s+(?!i\b))(\d{1,2}|[ivx]{1,4})(?!\w|/\w)")


@dataclass(frozen=True)
class Day:
    """A day, a month (day 0) or a year (month 0)."""
    year: int
    month: int = 0
    day: int = 0

    @staticmethod
    def parse(text: str) -> Day:
        m = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", text)
        if not m:
            raise ValueError(f"not a date: {text!r}")
        d = Day(int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))
        if (m.group(2) and not 1 <= d.month <= 12) or (
                m.group(3) and not 1 <= d.day <= _MAX_DAY[d.month - 1]):
            raise ValueError(f"not a date: {text!r}")
        return d

    def __str__(self) -> str:
        return (f"{self.year:04d}" + (f"-{self.month:02d}" if self.month else "")
                + (f"-{self.day:02d}" if self.day else ""))

    @property
    def human(self) -> str:
        return ((f"{self.day:02d}." if self.day else "") + (f"{self.month:02d}." if self.month else "")
                + str(self.year))


@dataclass(frozen=True)
class HistoricDate:
    """What a paper tells about a date: exact, about, a range, before or after."""
    first: Day | None                   # None = "before last"
    last: Day | None                    # None = "after first"
    about: bool = False

    @staticmethod
    def parse(text: str) -> HistoricDate:
        """EDTF text -> date; ValueError when it is not one."""
        t = str(text or "").strip()
        about, t = "~" in t, t.replace("~", "")
        a, slash, b = t.partition("/")
        if not slash:
            return HistoricDate(Day.parse(a), Day.parse(a), about)
        d = HistoricDate(None if a == ".." else Day.parse(a), None if b == ".." else Day.parse(b), about)
        if d.first is None and d.last is None:
            raise ValueError(f"not a date: {text!r}")
        # "1904-05/1904" runs to the end of 1904, so only the common part is compared.
        if d.first and d.last and str(d.first)[:len(str(d.last))] > str(d.last):
            raise ValueError(f"the range runs backwards: {text!r}")
        return d

    @staticmethod
    def from_text(text: str | None, year_min: int, year_max: int) -> HistoricDate | None:
        """A date as a document writes it, as exact as the text allows.

        'dnia 20 maja 1884' -> 1884-05-20, '13/12 904' -> 1904-12-13 (old
        papers drop the leading 1), '6. V. 1910' -> 1910-05-06. A day that
        cannot exist leaves only the year: better short than wrong.
        """
        t = (text or "").lower()
        years = list(re.finditer(r"(?<!\d)(?:1\d{3}|20\d\d|[789]\d\d)(?!\d)", t))
        # A full year first: in "L. 842, 5 maja 1884" the 842 is the number of the letter.
        for m in sorted(years, key=lambda m: len(m.group()) == 3):
            year = int(m.group()) + (1000 if len(m.group()) == 3 else 0)
            if year_min <= year <= year_max:
                day = _day_near(t[:m.start()], t[m.end():], year)
                return HistoricDate(day, day)
        return None

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        """By the first day the date can mean; "before X" comes right before X."""
        d = self.first or self.last
        return (d.year, d.month, d.day, 0 if self.first else -1)

    def human(self, labels: Mapping) -> str:
        """'13.12.1904', 'c. 1904', 'before 1863'; words from books.labels ``date_prefix``."""
        pre = labels["date_prefix"]
        if self.first is None:
            return pre["BEF"] + self.last.human
        if self.last is None:
            return pre["AFT"] + self.first.human
        s = self.first.human if self.first == self.last else f"{self.first.human}–{self.last.human}"
        return pre["ABT"] + s if self.about else s

    def __str__(self) -> str:
        tail = "~" if self.about else ""
        if self.first == self.last:
            return f"{self.first}{tail}"
        return f"{self.first or '..'}{tail if self.first else ''}/{self.last or '..'}{tail if self.last else ''}"


def _day_near(before: str, after: str, year: int) -> Day:
    """The day and month closest to a year, before it if there are any."""
    iso = re.match(r"-(\d\d)-(\d\d)(?!\d)", after)
    if iso:
        found = [(int(iso.group(2)), int(iso.group(1)))]
    else:
        found = _days(before)[-1:] or _days(after)[:1]
    day, month = found[0] if found else (0, 0)
    if month > 12 or (month and day > _MAX_DAY[month - 1]):
        return Day(year)
    return Day(year, month, day)


def _days(text: str) -> list[tuple[int, int]]:
    """Every (day, month) of a text in its order; day 0 when only the month is named."""
    found = []
    for m in _DAY_MONTH.finditer(text):
        month = int(m.group(2)) if m.group(2).isdigit() else _ROMAN.get(m.group(2), 0)
        if 1 <= month <= 12:
            found.append((m.end(), int(m.group(1)), month))
    for m in _MONTH.finditer(text):
        days = re.findall(r"(?<!\d)(\d{1,2})(?!\d)", text[:m.start()])
        found.append((m.end(), int(days[-1]) if days else 0, MONTHS[m.group()]))
    return [(day, month) for _, day, month in sorted(found)]
