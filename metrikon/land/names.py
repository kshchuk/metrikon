"""Names of people as old papers spell them, and whether two of them may be one person."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..facts import _lev
from ..search import skel
from ..translit import translit

# What links a person to another one: "Jan syn Piotra", "Maria żona Jana".
_CHILD = re.compile(r"(?-i:s)|syn(?:a|owi|em)?|c[oó]rk[aięąo]|син(?:а|ові|ом)?|дочк[аиіу]|"
                    r"доньк[аиіу]|sohn(?:es)?|tochter|son|daughter|fili(?:us|i|a|ae|o)",
                    re.IGNORECASE)
_SPOUSE = re.compile(r"żon[ayieąę]+|wdow[ayieąęo]+|жон[аиіу]|жінк[аиіу]|дружин[аиіу]|вдов[аиіоу]|"
                     r"ehefrau|witwe|wife|widow|uxor|vidua", re.IGNORECASE)
_SMALL_WORDS = {"po", "по", "of", "the", "and", "und", "та", "oraz", "late", "des", "der", "nach"}
# Case endings of names, as the word skeleton leaves them: Nowaka, Nowakowi, Новакова.
_ENDING = re.compile(r"(?:ov(?:a|i|u|ei|na)?|iv(?:na|ni)?|ego|emu|oho|omu|em|om)?[aeiou]*$")


def _stem(word: str) -> str:
    k = skel(word)
    if re.match(r"[ijy]a", translit(word)):
        k = "i" + k                     # the skeleton drops it, and Jana would equal Anna
    s = _ENDING.sub("", k)
    return s if len(s) >= 2 else k.rstrip("aeiou")


def close(a: str, b: str) -> bool:
    """One wrong letter in five is a misreading; Kowal and Kowalski are two families."""
    return _lev(a, b) <= max(len(a), len(b)) // 5


@dataclass(frozen=True)
class PersonName:
    """A name as some paper spells it, comparable with other spellings.

    Script, grammatical case and word order do not matter. A missing given
    name or patronymic does not make another person; a different one does.
    """
    words: tuple[str, ...]              # stems of the person's own names
    father: str = ""                    # stem after "son of" / "daughter of"

    @staticmethod
    def parse(text: str) -> PersonName:
        words, father, relative = [], "", None
        for w in re.findall(r"[^\W\d_]+", text):
            if words and (_CHILD.fullmatch(w) or _SPOUSE.fullmatch(w)):
                relative = w
            elif len(w) < 2 or w.lower() in _SMALL_WORDS:       # initials distinguish nobody
                continue
            elif relative:
                father = _stem(w) if _CHILD.fullmatch(relative) else father
                relative = None
            elif _stem(w):
                words.append(_stem(w))
        return PersonName(tuple(words), father)

    def may_be(self, other: PersonName) -> bool:
        few, many = sorted((self.words, other.words), key=len)
        left = list(many)
        for w in few:
            hit = next((x for x in left if close(w, x)), None)
            if hit is None:
                return False
            left.remove(hit)
        return bool(few) and not (self.father and other.father
                                  and not close(self.father, other.father))


def same_person(a: str, b: str) -> bool:
    return PersonName.parse(a).may_be(PersonName.parse(b))
