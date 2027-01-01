"""Old land measures -> square metres.

A contract gives the size of a plot as "14 morgów 1050 sążni", "3 1/2 morga",
"2 ha 22 a 55 m²". The same word means different sizes in different countries:
the Austrian morg (Joch) is 5,755 m², the Magdeburg Morgen 2,553 m². Which set
of words applies is therefore a setting, ``[land] units``, not a guess.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

_VULGAR = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅛": "1/8"}
# Only groups of three digits belong together: "1 050" is one number, "1904 2" is two.
_NUM = r"(?:(?:\d{1,3}(?:[  ]\d{3})+|\d+)(?:[.,]\d+)?(?:\s+\d+\s*/\s*\d+)?|\d+\s*/\s*\d+)"
_SIZE = re.compile(rf"(?<!\d)({_NUM})\s*(□?(?:[^\W\d]+|°))")
# "square" before a fathom says nothing new: "1050 kw. sążni", "1050 □ Klafter".
_SQUARE = re.compile(r"(?:□|\b(?:kw|kwadr\w*|кв|квадр\w*)\b\.?)\s*(?=[^\W\d]{2})")
# "m²" in all its spellings becomes one word, so that no digit 2 is left over.
_SQ_METRE = re.compile(r"(?:m\s?(?:²|\^2|2(?!\d))|м\s?(?:²|2(?!\d))|(?:sq|кв)\.?\s*[mм]\b\.?)")


def _number(text: str) -> float:
    """'3 1/2' -> 3.5, '2,2255' -> 2.2255, '1 050' -> 1050; ValueError on a zero denominator."""
    t, frac = text.strip(), Fraction(0)
    m = re.search(r"(\d+)\s*/\s*(\d+)\s*$", t)
    if m:
        if int(m.group(2)) == 0:
            raise ValueError(f"not a number: {text!r}")
        frac, t = Fraction(int(m.group(1)), int(m.group(2))), t[:m.start()].strip()
    whole = float(re.sub(r"[  ]", "", t).replace(",", ".")) if t else 0.0
    return whole + float(frac)


@dataclass(frozen=True)
class UnitSystem:
    """The words one country used for land, and what each was worth."""
    name: str
    words: Mapping[str, float]          # pattern of a word -> square metres

    @staticmethod
    def named(name: str) -> UnitSystem:
        try:
            return SYSTEMS[name]
        except KeyError:
            raise ValueError(f"units {name!r}; known: {', '.join(SYSTEMS)}") from None

    def parse(self, text: str | None) -> float | None:
        """Size in square metres, or None when the text is not a size we understand.

        Every number must be followed by a known word, otherwise the whole
        text is refused: half a size is worse than none.
        """
        t = (text or "").lower()
        for k, v in _VULGAR.items():
            t = t.replace(k, " " + v)
        t = _SQUARE.sub(" ", _SQ_METRE.sub(" qm ", t))
        total, rest, end = 0.0, "", 0
        for m in _SIZE.finditer(t):
            worth = self._worth(m.group(2))
            if worth is None:
                continue
            number = m.group(1)
            if worth < 100 and re.fullmatch(r"\d{1,3}\.\d{3}", number):
                number = number.replace(".", "")    # "1.050 fathoms": nobody measured thousandths
            try:
                total += _number(number) * worth
            except ValueError:
                return None
            rest, end = rest + t[end:m.start()] + " ", m.end()
        if not end or re.search(r"\d", rest + t[end:]):
            return None
        return round(total, 2)

    def _worth(self, word: str) -> float | None:
        return next((v for p, v in self.words.items() if re.fullmatch(p, word)), None)


# Metric words are understood in every system.
_METRIC = {r"ha|hekt\w*|гект\w*|га": 10_000.0,
           r"ares?|arów|ary|ar|а|a|ари|арів|ар": 100.0,
           r"qm": 1.0}
_MORG = r"morg\w*|mórg\w*|joch\w*|jutr\w*|морг\w*|йох\w*"
_KLAFTER2 = 1.896484 ** 2               # square fathom (Quadratklafter) of the Austrian Empire
_PRET2 = 4.32 ** 2                      # square pręt of Congress Poland from 1819
_SAZHEN2 = 2.1336 ** 2
_MAGDEBURG = 2553.22                    # Magdeburger Morgen = 180 Quadratruten

SYSTEMS: dict[str, UnitSystem] = {s.name: s for s in (
    UnitSystem("austrian", {            # 1 Joch = 1600 Quadratklafter
        _MORG: 1600 * _KLAFTER2,
        r"s[aą][zż]\w*|(?:quadrat)?kl(?:aft\w*)?|□?°|саж\w*|сяж\w*|кляфт\w*": _KLAFTER2,
        **_METRIC}),
    UnitSystem("polish", {              # 1 morg = 300 square pręt, 1 włóka = 30 morgs
        _MORG: 300 * _PRET2, r"pr[eę]t\w*|прут\w*": _PRET2,
        r"w[lł][oó]k\w*|волок\w*": 30 * 300 * _PRET2, **_METRIC}),
    UnitSystem("prussian", {
        _MORG: _MAGDEBURG, r"(?:quadrat)?rut\w*|□r\w*": _MAGDEBURG / 180, **_METRIC}),
    UnitSystem("russian", {             # 1 desyatina = 2400 square sazhen
        r"desyatin\w*|dziesi[eę]cin\w*|десятин\w*|дес": 2400 * _SAZHEN2,
        r"s[aą][zż]\w*|sazhen\w*|саж\w*|сяж\w*": _SAZHEN2, **_METRIC}),
)}


def format_area(m2: float | None, comma: bool = False) -> str:
    """'8.43 ha', '29.9 a', '79 m²': the unit a person would use for this size."""
    if m2 is None:
        return ""
    s = f"{m2 / 10_000:.2f} ha" if m2 >= 5000 else f"{m2 / 100:.1f} a" if m2 >= 100 else f"{m2:.0f} m²"
    return s.replace(".", ",") if comma else s
