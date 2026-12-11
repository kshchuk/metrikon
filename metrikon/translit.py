"""Transliteration of Cyrillic (and Latin diacritics) to ASCII for stable IDs.

Only for file names and keys. It has nothing to do with matching historical
names (Nowak ≡ Новак): that needs a separate table, because Polish, German and
Ukrainian clerks rendered the same surnames in different ways.
"""
from __future__ import annotations

import re

_UK = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e",
    "є": "ie", "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "i", "й": "i",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch",
    "ш": "sh", "щ": "shch", "ь": "", "ю": "iu", "я": "ia", "ъ": "", "ы": "y",
    "э": "e", "ё": "e", "'": "", "’": "",
}
_PL = {
    "ą": "a", "ć": "c", "ę": "e", "ł": "l", "ń": "n", "ó": "o",
    "ś": "s", "ź": "z", "ż": "z",
    "ä": "a", "ö": "o", "ü": "u", "ß": "ss",
}


def translit(text: str) -> str:
    out = []
    for ch in text.lower():
        if ch in _UK:
            out.append(_UK[ch])
        elif ch in _PL:
            out.append(_PL[ch])
        else:
            out.append(ch)
    return "".join(out)


def slug(text: str, maxlen: int = 60) -> str:
    s = translit(text)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s[:maxlen].strip("-") or "untitled"
