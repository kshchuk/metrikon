"""Fingerprints of distortions in a PDF's embedded OCR layer.

Scanning software (Acrobat in particular) is often run with Latin-script OCR
languages only, so:
  * Cyrillic comes out as Latin VISUAL LOOK-ALIKES:
    «Контингент» → "KOHTHHreHT", «Імперія» → "IlMIIepiJI";
  * German Fraktur comes out as garbled Latin:
    "anwaltfcfJaft", "nad)fteł)enbe" (ſ→f, ch→dJ, k→ł));
  * Polish print comes out almost correct, with diacritics.

So the layer is not useless; it is useless only as text. As a SIGNAL about
script and language it works, provided one catches exactly these distortions.
The features below are cheap and can be checked on labelled pages.
"""
from __future__ import annotations

import re

from .config import cfg

PL_DIACRITICS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
DE_DIACRITICS = set("äöüßÄÖÜ")
CYRILLIC_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґЪъЫыЭэѣѢ]")

# Cyrillic look-alikes: sequences that hardly ever occur in real Latin text
# but appear constantly when Cyrillic is read as Latin.
CYR_LOOKALIKE = [
    "Il", "JI", "III", "IO", "bI", "HbI", "TI", "Il0",
    "OH", "HO", "KOH", "CTa", "TIO", "Hap", "IIP", "IIO",
]
# Fraktur: ſ is read as f, ch as dJ/d), k as ł).
FRAKTUR_MARKS = ["dJ", "fcfJ", "d)", "ł)", "fd)", "tfd", "@ef", "nb", "ftel"]


def features(text: str | None) -> dict:
    """Numeric features of the layer. An empty layer is a feature too."""
    t = text or ""
    n = len(t)
    if n == 0:
        return {"len": 0, "empty": 1.0, "cyr": 0.0, "pl": 0.0, "de": 0.0,
                "lookalike": 0.0, "fraktur": 0.0, "upper_mid": 0.0,
                "latin_words": 0.0}

    letters = [ch for ch in t if ch.isalpha()]
    nl = max(len(letters), 1)
    cyr = sum(1 for ch in letters if CYRILLIC_RE.match(ch)) / nl
    pl = sum(1 for ch in letters if ch in PL_DIACRITICS) / nl
    de = sum(1 for ch in letters if ch in DE_DIACRITICS) / nl

    look = sum(t.count(s) for s in CYR_LOOKALIKE) / (n / 100)
    frak = sum(t.count(s) for s in FRAKTUR_MARKS) / (n / 100)

    # An upper-case letter in the middle of a word is typical of Cyrillic
    # look-alikes ("KOHTHHreHT"), because Н, Т, О, Р are read as upper-case
    # Latin letters.
    upper_mid = len(re.findall(r"[a-zà-ž][A-ZÀ-Ž]", t)) / (n / 100)

    # How many "words" can be trusted as real Latin.
    words = re.findall(r"[A-Za-zĄ-żÀ-ž]{4,}", t)
    real = sum(1 for w in words
               if not re.search(r"[A-Z]{2,}", w[1:]) and w.lower() != w.upper())
    latin_words = real / max(len(words), 1)

    return {"len": n, "empty": 0.0, "cyr": cyr, "pl": pl, "de": de,
            "lookalike": look, "fraktur": frak, "upper_mid": upper_mid,
            "latin_words": latin_words}


def guess_script(f: dict, has_grid: bool) -> tuple[str, float]:
    """(script, confidence). Script is about writing, not about language."""
    if f["len"] < 40:
        # The OCR layer gave nothing: either a manuscript or illegible.
        return "handwritten-or-illegible", 0.55 if f["len"] == 0 else 0.4
    if f["fraktur"] >= 0.8:
        return "fraktur", min(0.5 + f["fraktur"] / 4, 0.9)
    if f["cyr"] >= 0.15:
        return "cyrillic-print", min(0.6 + f["cyr"], 0.95)
    if f["lookalike"] >= 1.2 or (f["upper_mid"] >= 0.8 and f["latin_words"] < 0.5):
        return "cyrillic-as-latin", min(0.45 + f["lookalike"] / 5, 0.85)
    if f["latin_words"] >= 0.55:
        return "latin-print", min(0.5 + f["latin_words"] / 2, 0.9)
    return "latin-degraded", 0.35


# Language is determined by WORDS, not by diacritics.
#
# Why: the German-diacritics feature can be identically zero. Latin-only OCR
# may not emit a single ä/ö/ü even in unmistakably German documents. Polish
# diacritics, on the other hand, fire on noise: three stray letters (ł, ź, ć)
# in an 800-character German/Ukrainian form were enough to call it Polish
# with a confidence of 0.90. Words do not produce such misses.
STOPWORDS = {
    "de": ["der", "die", "das", "und", "ist", "nicht", "fur", "für", "von",
           "den", "dem", "wird", "werden", "bei", "auf", "mit", "steuer",
           "gemeinde", "kreis", "amt", "gericht", "jahr", "nummer", "haus"],
    "pl": ["oraz", "przez", "jest", "nie", "sie", "się", "ktory", "który",
           "urzad", "urząd", "gmina", "gminy", "nalezy", "należy", "podatku",
           "podatek", "sadu", "sądu", "roku", "dnia", "wedlug", "według",
           "kwota", "zaplaty", "zapłaty", "sprawie", "wykaz"],
    # Ukrainian/Russian read as Latin look-alikes: the most frequent function
    # words in the form the OCR layer produces them.
    "uk": ["Ha", "TIO", "3a", "He", "IIO", "IIpo", "Ta", "aбo", "ma",
           "cTa", "ro", "ry", "Bi", "Bo", "ni", "ro,I", "csoro"],
}


def _word_hits(text: str) -> dict:
    low = " " + re.sub(r"[^\w\s]", " ", text) + " "
    lowl = low.lower()
    out = {}
    for lang, words in STOPWORDS.items():
        if lang == "uk":
            out[lang] = sum(low.count(" " + w + " ") for w in words)
        else:
            out[lang] = sum(lowl.count(" " + w.lower() + " ") for w in words)
    return out


def _year_prior(year: int | None) -> tuple[str, float] | None:
    """Weak language guess from the year alone (``[fingerprint] prior_*``).

    For archives where the administrative language changed at a known date
    (e.g. German or Polish before 1919 in parts of former Austria-Hungary).
    The label may be an uncertain one such as "de-or-pl". Disabled when
    ``prior_before_year`` is 0 or ``prior_label`` is empty.
    """
    before = int(cfg("fingerprint", "prior_before_year", 0) or 0)
    label = cfg("fingerprint", "prior_label", "") or ""
    if year and before and label and year < before:
        return label, 0.25
    return None


def guess_language(f: dict, script: str, year: int | None,
                   text: str | None = None) -> tuple[str, float]:
    """(language, confidence). May return 'mixed:pl+de' etc.

    Documents of some periods are genuinely trilingual: a German form with a
    Ukrainian and a Polish translation. A single label per page is wrong there
    by construction, so a mixed label is allowed.
    """
    if script == "fraktur":
        return "de", 0.8
    if script == "handwritten-or-illegible":
        return "unknown", 0.15

    hits = _word_hits(text or "")
    total = sum(hits.values())
    if total < 3:
        # Too few words to claim anything. The year is only a weak hint.
        prior = _year_prior(year)
        if prior:
            return prior
        return "unknown", 0.2

    ranked = sorted(hits.items(), key=lambda kv: -kv[1])
    top, top_n = ranked[0]
    second, second_n = ranked[1]
    if second_n >= 2 and second_n >= 0.4 * top_n:
        return f"mixed:{top}+{second}", 0.45
    conf = min(0.45 + 0.05 * top_n, 0.88)
    return top, round(conf, 2)
