"""Identity resolution: person mentions -> persons.

First, every mention's name is normalised. Rules cannot do that: grammatical
cases ("Jana Nowaka", "Katarzyny"), the Latin of metrical books ("Joannis",
"Jacobi"), "surname given" order, maiden names ("z Kowalskich"), nicknames in
quotes, and several scripts side by side. So a language model reduces every
name to the nominative in one name language (``[identity] name_language``).
The raw spelling stays in person_mention.name, and misreadings ("Nowak" read
as "Nowik") are left to Splink's fuzzy comparison, not to normalisation: the
model must not "correct" a surname to a familiar one.

Then Splink scores pairs of mentions, a union-find with time guards merges them
into persons, a series of family-context rules merges what Splink cannot see,
and doubtful cases become review cards.

Archive-specific knowledge comes only from configuration:
``[archive] focus_surnames`` (a prior for the families the archive is about)
and the optional ``[identity]`` table (name language, extra given-name
synonyms, receipt payers). With an empty configuration nothing family-specific
happens.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from functools import lru_cache
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, Field

from .config import cfg

# Roles in which a person acts in person (buys, sells, sues, testifies, ...).
# Used by the "called deceased, but acts later" guard and cards.
ACTS_ROLES = {"seller", "buyer", "plaintiff", "defendant", "witness", "heir", "guardian",
              "sender", "spouse"}


class NormName(BaseModel):
    id: int
    given: str = Field(description="given name, nominative, in the requested name language "
                                   "and its script; '' if absent")
    surname: str = Field(description="surname, nominative, in the requested name language "
                                     "and its script; '' if absent")
    maiden: str = Field(description="maiden surname (z ...ów / née ...), nominative; '' if none")
    nickname: str = Field(description="nickname/house name in quotes, as written; '' if none")
    sex: Literal["m", "f", "?"]


class NormBatch(BaseModel):
    names: list[NormName]


_LANG_NAMES = {"uk": "Ukrainian", "pl": "Polish", "la": "Latin", "de": "German",
               "en": "English", "ru": "Russian", "be": "Belarusian", "cs": "Czech",
               "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian", "lt": "Lithuanian",
               "lv": "Latvian", "yi": "Yiddish", "he": "Hebrew", "sl": "Slovene",
               "hr": "Croatian", "sr": "Serbian", "bg": "Bulgarian", "it": "Italian",
               "fr": "French", "es": "Spanish", "pt": "Portuguese", "nl": "Dutch"}
_CYRILLIC_LANGS = {"uk", "ru", "be", "bg", "sr", "mk"}


def _lang(code: str) -> str:
    return _LANG_NAMES.get(code, code)


def name_language() -> str:
    """ISO code of the language person names are normalised to."""
    return cfg("identity", "name_language", "uk") or "uk"


PROMPT = """Below are person names exactly as written in archival documents
({period}). The documents are written in {languages}. Names may be in any
grammatical case, abbreviated, or written surname first.

For each name give the given name and the surname in {name_lang}, NOMINATIVE case,
in the standard {name_lang} spelling and script. Map the Latin, Polish, German etc.
forms of one given name to a single {name_lang} form (Latin "Joannis", Polish "Jana"
and German "Johann" are the same name), and put inflected forms into the nominative
(Polish "Katarzyny" -> the nominative of Katarzyna; a female surname form such as
"Nowakowa" -> the base surname Nowak, sex f). Transliterate the SURNAME letter by
letter — do NOT correct it to a similar, better known surname: an unusual reading
stays unusual. Maiden name ("z Kowalskich", "née Kowalski") goes to "maiden", in the
nominative. Nickname or house name: the part in quotes. If only a given name is
written, surname is ''. Use the role and sex hint to tell a male name in the
genitive (Polish "Pawła" = of Paweł) from a female name.

Names (id | as written | role | sex):
{items}"""


def _prompt(items: str) -> str:
    langs = [_lang(c) for c in (cfg("archive", "languages", []) or [])]
    return PROMPT.format(
        period=f"{cfg('archive', 'year_min', 1700)}-{cfg('archive', 'year_max', 1950)}",
        languages=", ".join(langs) if langs else "several languages",
        name_lang=_lang(name_language()), items=items)


def normalize(conn: sqlite3.Connection, model: str | None = None,
              batch: int = 60, progress=None) -> int:
    """Fill mention_name for mentions that do not have it yet."""
    from . import cloud
    from concurrent.futures import ThreadPoolExecutor
    rows = conn.execute(
        "SELECT id, name, role, sex FROM person_mention WHERE id NOT IN"
        " (SELECT mention_id FROM mention_name) ORDER BY id").fetchall()
    if not rows:
        return 0
    model = model or cloud.text_model()      # [cloud] text_model, else [cloud] model
    chunks = [rows[i:i + batch] for i in range(0, len(rows), batch)]
    schema = NormBatch.model_json_schema()

    def one(ch):
        items = "\n".join(f"{r[0]} | {r[1]} | {r[2]} | {r[3]}" for r in ch)
        raw = cloud.generate_structured(_prompt(items), model, schema,
                                        max_out=60 * len(ch) + 500)
        try:
            return ch, NormBatch.model_validate_json(raw).names if raw else []
        except Exception:
            return ch, []

    n = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, (ch, names) in enumerate(ex.map(one, chunks), 1):
            ids = {r[0] for r in ch}
            for x in names:
                if x.id not in ids:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO mention_name (mention_id, given, surname, maiden,"
                    " nickname, sex, model) VALUES (?,?,?,?,?,?,?)",
                    (x.id, x.given.strip(), x.surname.strip(), x.maiden.strip(),
                     x.nickname.strip(), x.sex, model))
                n += 1
            conn.commit()
            if progress:
                progress(f"{i}/{len(chunks)} batches, {n} names")
    return n


# ---------------------------------------------------------------- mention features

import re

_YEAR = re.compile(r"(?<!\d)(1\d\d\d|20\d\d|\d{3})(?!\d)")


def _year(text: str | None) -> int | None:
    """'9/6 844' -> 1844, '1907' -> 1907. Metrical books often drop the leading
    '1' of a year. Years outside [archive] year_min..year_max are misreads."""
    lo, hi = cfg("archive", "year_min", 1700), cfg("archive", "year_max", 1950)
    for m in _YEAR.finditer(text or ""):
        y = int(m.group(1))
        if y < 1000:
            y += 1000
        if lo <= y <= hi:
            return y
    return None


# Variants of one given name -> one key. Built-in table for Ukrainian (the
# default name language): diminutive and colloquial forms, Polish/German forms
# and frequent misreadings. Without it one woman written as Олена / Єлена /
# Гелена splits into three persons. Extend or override it with
# [identity] given_synonyms; entries for other languages are simply inert.
GIVEN_SYN = {
    "юрко": "юрій", "юра": "юрій", "георгій": "юрій", "ежи": "юрій",
    "олена": "олена", "єлена": "олена", "гелена": "олена", "елена": "олена", "гена": "олена",
    "галена": "олена", "гелєна": "олена",
    "стефан": "степан", "стефанія": "стефанія",
    "настуня": "настя", "настуся": "настя", "настуша": "настя", "анастасія": "настя",
    "настасія": "настя", "наста": "настя",
    "гриць": "григорій", "грицько": "григорій",
    "юзеф": "йосип", "йозеф": "йосип", "юзьо": "йосип",
    "йоган": "іван", "ян": "іван", "янко": "іван", "івась": "іван",
    "ілько": "ілля", "проць": "прокіп", "лесь": "олекса", "олексій": "олекса",
    "марійка": "марія", "маріанна": "марія", "маря": "марія",
    "тимотей": "тимофій", "теодор": "федір", "міхель": "михайло",
    "параскевія": "параска", "катря": "катерина", "кася": "катерина",
    "іванна": "іванна",
}


@lru_cache(maxsize=1)
def _given_syn() -> dict[str, str]:
    syn = dict(GIVEN_SYN)
    for k, v in (cfg("identity", "given_synonyms", {}) or {}).items():
        syn[str(k).strip().lower()] = str(v).strip().lower()
    return syn


def given_key(g: str | None) -> str | None:
    g = (g or "").strip().lower().rstrip(".")
    if not g or len(g) < 2:
        return None                      # initials ("J.", "M.") distinguish nothing
    return _given_syn().get(g, g)


def surname_key(s: str) -> str:
    """Surname skeleton for comparison: spelling variants and typical misreadings
    move closer but do not merge — the fuzzy comparison decides. Tuned for
    Cyrillic (sh/s before consonant clusters, i/y, soft signs, apostrophes);
    for Latin script it reduces to lower-casing and collapsing doubled letters."""
    s = (s or "").lower()
    s = re.sub(r"['’ʼьъ\s-]", "", s)
    for a, b in (("шкр", "скр"), ("і", "и"), ("ї", "и"), ("є", "е"), ("ґ", "г"),
                 ("щ", "шч"), ("ю", "у"), ("я", "а"), ("й", "")):
        s = s.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", s)


# Common real given names (Ukrainian, the default name language). A father's
# name that is neither in this list nor frequent in the archive is treated as a
# misreading. Canonical names from [identity] given_synonyms are added to it.
REAL_NAMES = set("""андрій антон богдан василь гаврило григорій гриць дмитро данило денис
дорофій євген євстахій захарій іван ігнатій ілля йосип осип кирило климентій кузьма лев
леон лесь лука лук'ян максим марко матвій микита микола михайло назар никифор олекса
олександр онуфрій остап остафій павло пантелеймон петро прокіп проць роман семен симеон
софрон стефан степан тарас теодор теофіл тимофій тимко тимцьо тиміш трохим федір філип
франц харитон юхим юким юліан юрій юрко яків ян яцко анна анастасія настя варвара
василина гафія євдокія єлена олена ірина катерина ксенія марія меланія наталія ольга
параска пелагія софія тетяна устина фросина""".split())


def _real_names() -> set[str]:
    return REAL_NAMES | set(_given_syn().values())


def _focus() -> list[str]:
    """[archive] focus_surnames: the families the archive is about."""
    return [s for s in (cfg("archive", "focus_surnames", []) or []) if s]


# A surname whose skeleton is at least this similar to a focus surname's is
# treated as a possible misreading of it.
FOCUS_VARIANT_RATIO = 0.8


def _focus_like(s: str | None) -> bool:
    import difflib
    k = surname_key(s or "")
    return bool(k) and any(
        difflib.SequenceMatcher(None, k, surname_key(f)).ratio() >= FOCUS_VARIANT_RATIO
        for f in _focus())


def features(conn: sqlite3.Connection) -> list[dict]:
    """One feature row per mention — the input for Splink."""
    import difflib
    rows = conn.execute(
        "SELECT pm.id, pm.sheet_id, pm.role, n.given, n.surname, n.maiden, n.sex,"
        "       d.year_hint, d.id AS doc, t.text"
        "  FROM person_mention pm JOIN mention_name n ON n.mention_id = pm.id"
        "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
        "  LEFT JOIN line_text t ON t.line_id = pm.line_id"
    ).fetchall()
    by = {r[0]: dict(zip(("id", "sheet", "role", "given", "surname", "maiden", "sex",
                          "year_hint", "doc", "text"), r)) for r in rows}
    # Canonical surnames from surname-group cards (variant -> canonical).
    canon = dict(conn.execute("SELECT variant, canonical FROM surname_canon"))
    # Follow chains (A -> B -> C) to the end, without looping.
    for v in list(canon):
        seen = {v}
        while canon.get(canon[v], canon[v]) != canon[v] and canon[v] not in seen:
            seen.add(canon[v])
            canon[v] = canon[canon[v]]
    for m in by.values():
        m["surname"] = canon.get(m["surname"], m["surname"])
        m["maiden"] = canon.get(m["maiden"], m["maiden"])
    # A reviewer's answer about one specific mention (surname-check card) is stronger.
    _ensure_mention_surname(conn)
    for mid, s in conn.execute("SELECT mention_id, surname FROM mention_surname"):
        if mid in by:
            by[mid]["surname"] = s
    # A reviewer's correction of one mention (mention_fix): "this is Jan",
    # "née Kowalska", "this is a date, not a person" — the strongest of all.
    father_fix: dict[int, str] = {}
    for mid, g, sur, mai, fa, sx, drop in conn.execute(
            "SELECT mention_id, given, surname, maiden, father_given, sex, drop_it"
            "  FROM mention_fix"):
        if mid not in by:
            continue
        if drop:
            del by[mid]
            continue
        for k, v in (("given", g), ("surname", sur), ("maiden", mai), ("sex", sx)):
            if v is not None:
                by[mid][k] = v
        if fa:
            father_fix[mid] = fa
    attrs: dict[int, dict] = {}
    for mid, kind, value in conn.execute("SELECT mention_id, kind, value FROM mention_attr"):
        attrs.setdefault(mid, {}).setdefault(kind, value)
    # Document year: from the file name, otherwise from any date on the sheet.
    sheet_year: dict[str, int] = {}
    for sid, value in conn.execute(
            "SELECT pm.sheet_id, a.value FROM mention_attr a JOIN person_mention pm"
            " ON pm.id = a.mention_id WHERE a.kind IN ('date', 'marriage_date')"):
        y = _year(value)
        if y and sid not in sheet_year:
            sheet_year[sid] = y
    rels = conn.execute("SELECT mention_id, rel, target_id FROM mention_rel").fetchall()
    father, spouse = {}, {}
    for a, rel, b in rels:
        if a not in by or b not in by:
            continue
        if rel in ("son", "daughter", "child") and by[b]["sex"] != "f":
            father.setdefault(a, b)
        elif rel == "father":
            father.setdefault(b, a)
        elif rel in ("wife", "husband", "widow_of", "widower_of"):
            spouse.setdefault(a, b)
            spouse.setdefault(b, a)
    # Surname from context: a father without a surname takes the son's
    # ("Jan Nowak syn Pawła" -> Paweł Nowak); a married woman takes the husband's.
    for child, f in father.items():
        if not by[f]["surname"] and by[child]["surname"]:
            by[f]["surname_inferred"] = by[child]["surname"]
        # And the other way round: in tabular metrical books the surname often
        # stands only next to the father — children without it matched nothing.
        if not by[child]["surname"] and by[f]["surname"]:
            by[child]["surname_inferred"] = by[f]["surname"]
    for a, b in spouse.items():
        if not by[a]["surname"] and by[b]["surname"] and by[a]["sex"] == "f":
            by[a]["surname_inferred"] = by[b]["surname"]
    # Father in the genitive: a male name ending in "-а" whose form without
    # "-а" is known among male names goes back to the nominative.
    male = {given_key(x["given"]) for x in by.values() if x["sex"] == "m" and x["given"]}

    # A father's name that never occurs in the archive as a person's name and
    # is not a real name is a misreading, not a feature: otherwise it makes a
    # well-documented person look like "another person".
    name_freq = Counter(given_key(x["given"]) for x in by.values() if x["given"])
    real = _real_names()

    def real_name(g):
        return bool(g) and (name_freq[g] >= 3 or g in real)

    def father_key(fid):
        g = given_key(by[fid]["given"])
        if g and by[fid]["sex"] != "f" and g.endswith("а") and g[:-1] in male:
            g = g[:-1]
        return g if real_name(g) else None

    # Focus-surname prior: a mention whose surname looks like a misreading of a
    # focus surname, and whose (given name, father's name) pair matches a
    # well-documented person of that focus family, belongs to that family. The
    # pair of a person with many mentions outweighs one odd reading of the
    # surname; the father in the same relation gets the surname too.
    focus = _focus()
    if focus:
        known_pairs: dict[tuple, set[str]] = {}
        for fs in focus:
            for g, fg in conn.execute(
                    "SELECT given, father_given FROM person WHERE surname = ? AND n_mentions >= 5"
                    " AND father_given IS NOT NULL", (fs,)):
                known_pairs.setdefault((g, fg), set()).add(fs)
        for mid, m in by.items():
            if not m["surname"] or m["surname"] in focus or mid not in father:
                continue
            fams = known_pairs.get((given_key(m["given"]), father_key(father[mid])))
            if not fams or len(fams) != 1:
                continue
            fs = next(iter(fams))
            if difflib.SequenceMatcher(None, surname_key(m["surname"]),
                                       surname_key(fs)).ratio() < FOCUS_VARIANT_RATIO:
                continue
            old = m["surname"]
            m["surname"] = fs
            if by[father[mid]]["surname"] in (old, ""):
                by[father[mid]]["surname"] = fs
    from .docyear import years as _doc_years
    doc_year = _doc_years(conn)        # reviewer-given year for documents without one
    out = []
    for mid, m in by.items():
        sur = m["surname"] or m.get("surname_inferred", "")
        at = attrs.get(mid, {})
        hn = re.sub(r"\D", "", at.get("house_no", "")) or None
        out.append({
            "unique_id": mid,
            "sheet": m["sheet"],
            "doc": m["doc"],
            "surname": sur or None,
            "given": given_key(m["given"]),
            "surname_key": surname_key(sur) or None,
            # "Anny z Kowalskich Kowalskiej": a genitive of the surname itself,
            # not a maiden name — a maiden name equal to the surname is no feature.
            "maiden_key": (None if not m["maiden"] or (sur and difflib.SequenceMatcher(
                None, surname_key(m["maiden"]), surname_key(sur)).ratio() >= 0.93)
                else surname_key(m["maiden"])),
            "sex": m["sex"] if m["sex"] in ("m", "f") else None,
            "father_given": (given_key(father_fix[mid]) if mid in father_fix
                             else father_key(father[mid]) if mid in father else None),
            "spouse_given": given_key(by[spouse[mid]]["given"]) if mid in spouse else None,
            "house_no": hn,
            "birth_year": _year(at.get("birth_date")),
            "doc_year": m["year_hint"] or doc_year.get(m["doc"]) or sheet_year.get(m["sheet"]),
            "role": m["role"],
            # "małol. Jana, Piotra synów Pawła": still a child, not the namesake
            # grandfather born decades earlier. Only the child itself: the father,
            # guardian or widow in the same line are adults.
            "minor": bool(m["role"] == "ward" or (m["role"] in MINOR_CAN
                                                  and MINOR_RE.search(m["text"] or ""))),
        })
    return out


# An adult's own act. Heirs, spouses, addressees can also be children.
ADULT_ROLES = {"seller", "buyer", "plaintiff", "defendant", "witness", "guardian"}
MINOR_CAN = {"child", "heir", "plaintiff", "defendant", "party", "owner", "buyer", "seller"}
MINOR_RE = re.compile(r"(?i)\b(małol|maloł|małoletn|nieletn|niel\.|nieł\.|мол\.|малол|неповнол"
                      r"|minderj|minorenn)")


# ---------------------------------------------------------------- matching (Splink)

def _year_cmp(col: str, near: int, far: int, label: str, m: list[float]):
    """Year difference: close / adjacent generation / far. For doc_year this
    is what separates generations: a man born in the 1840s appears in documents
    of 1870–1910, his namesake grandson in the 1930s."""
    import splink.comparison_level_library as cll
    from splink import comparison_library as cl
    return cl.CustomComparison(
        output_column_name=label,
        comparison_levels=[
            cll.NullLevel(col),
            cll.CustomLevel(f"abs({col}_l - {col}_r) <= {near}", f"≤{near} y"),
            cll.CustomLevel(f"abs({col}_l - {col}_r) <= {far}", f"≤{far} y"),
            cll.ElseLevel(),
        ]).configure(m_probabilities=m)


def link(conn: sqlite3.Connection, progress=None) -> list[tuple[int, int, float]]:
    """Pairs of mentions (a, b, probability that they are the same person)."""
    import duckdb
    from splink import DuckDBAPI, Linker, SettingsCreator, block_on
    import splink.comparison_library as cl

    F = features(conn)
    con = duckdb.connect()
    cols = list(F[0].keys())
    types = {"unique_id": "BIGINT", "birth_year": "INTEGER", "doc_year": "INTEGER"}
    con.execute("CREATE TABLE m (" + ", ".join(f"{c} {types.get(c, 'VARCHAR')}" for c in cols) + ")")
    con.executemany(f"INSERT INTO m VALUES ({', '.join('?' * len(cols))})",
                    [[f[c] for c in cols] for f in F])
    api = DuckDBAPI(con)
    df = api.register("m")
    settings = SettingsCreator(
        link_type="dedupe_only",
        # Prior probability that two random mentions are the same person.
        # Splink's own estimate from a deterministic rule gave ~4e-6 and
        # suppressed everything: one person's mentions across documents scored
        # ~0.4. In a family archive a central person can have dozens of
        # mentions (thousands of true pairs among millions of pairs in total).
        probability_two_random_records_match=0.003,
        unique_id_column_name="unique_id",
        # m are expert values: how often ONE person's feature agrees between
        # two documents (allowing for misreadings). EM on a few thousand
        # mentions trained degenerately (no pair above 0.8 even for obviously
        # identical mentions), so we set m and let Splink estimate u from a sample.
        comparisons=[
            # No term-frequency adjustment: a village has few given names, and
            # rarity of a name says little here — fathers' names and years
            # distinguish people. With the adjustment, clear matches dropped to ~0.7.
            cl.ExactMatch("given").configure(m_probabilities=[0.92, 0.08]),
            cl.JaroWinklerAtThresholds("surname_key", [0.95, 0.88]).configure(
                m_probabilities=[0.7, 0.15, 0.1, 0.05]),
            # A father's name known on both sides is read reliably: disagreement
            # almost certainly means different people (two namesakes with
            # different fathers scored 0.71 with m = 0.1).
            cl.ExactMatch("father_given").configure(m_probabilities=[0.97, 0.03]),
            cl.ExactMatch("spouse_given").configure(m_probabilities=[0.9, 0.1]),
            cl.ExactMatch("house_no").configure(m_probabilities=[0.85, 0.15]),
            cl.ExactMatch("sex").configure(m_probabilities=[0.98, 0.02]),
            _year_cmp("birth_year", 1, 3, "birth", [0.85, 0.1, 0.05]),
            _year_cmp("doc_year", 15, 40, "docyear", [0.6, 0.35, 0.05]),
        ],
        blocking_rules_to_generate_predictions=[
            block_on("surname_key"),
            block_on("given", "father_given"),
            block_on("given", "substr(surname_key, 1, 3)"),
            block_on("house_no"),
        ],
        retain_intermediate_calculation_columns=False,
    )
    linker = Linker(df, settings, log_level=40)
    linker.training.estimate_u_using_random_sampling(max_pairs=2e6)
    pred = linker.inference.predict(threshold_match_probability=0.2)
    rows = pred.as_duckdbpyrelation().fetchall()
    names = [d[0] for d in pred.as_duckdbpyrelation().description]
    ia, ib, ip = (names.index("unique_id_l"), names.index("unique_id_r"),
                  names.index("match_probability"))
    sheet = {f["unique_id"]: f["sheet"] for f in F}
    sex = {f["unique_id"]: f["sex"] for f in F}
    out = []
    for r in rows:
        a, b, p = r[ia], r[ib], r[ip]
        # Two different mentions on one sheet are two different persons (the
        # extraction model already separated them within the document); so are
        # mentions of different sex.
        if sheet[a] == sheet[b] or (sex[a] and sex[b] and sex[a] != sex[b]):
            continue
        out.append((a, b, float(p)))
    if progress:
        progress(f"candidate pairs: {len(out)}")
    return out


# ---------------------------------------------------------------- clusters -> persons

AUTO = 0.9          # above: the same person, no questions asked
ASK = 0.7           # [ASK, AUTO): a review card


class _UF:
    """Union-find with a time guard: do not merge a person already called
    deceased with one who acts in person later (a man called deceased in one
    year and a "minor" namesake with the same father's name suing a year later
    are two people)."""

    def __init__(self):
        self.p: dict[int, int] = {}
        self.dead: dict[int, int] = {}      # root -> earliest "deceased" year
        self.acts: dict[int, int] = {}      # root -> latest year of acting in person
        self.born: dict[int, tuple] = {}    # root -> (min, max) birth year
        self.fathers: dict[int, Counter] = {}  # root -> fathers' names with counts
        # Birth-year window from circumstances: a minor in year y was born no
        # earlier than y-21; someone buying, selling, suing or testifying in y
        # was born no later than y-16; an exact birth year gives ±3.
        self.bwin: dict[int, tuple] = {}

    def track(self, F: dict) -> None:
        for m, f in F.items():
            y = f.get("doc_year")
            if f.get("birth_year"):
                self.born[m] = (f["birth_year"], f["birth_year"])
            if f.get("father_given"):
                self.fathers[m] = Counter({f["father_given"]: 1})
            lo, hi = -9999, 9999
            if f.get("birth_year"):
                lo, hi = f["birth_year"] - 3, f["birth_year"] + 3
            if y and f.get("minor"):
                lo = max(lo, y - 21)
            elif y and f.get("role") in ADULT_ROLES:
                hi = min(hi, y - 16)
            if (lo, hi) != (-9999, 9999):
                self.bwin[m] = (lo, hi)
            if not y:
                continue
            if f.get("role") == "deceased":
                self.dead[m] = y
            elif f.get("role") in ACTS_ROLES:
                self.acts[m] = y

    def find(self, x):
        while self.p.get(x, x) != x:
            self.p[x] = self.p.get(self.p[x], self.p[x])
            x = self.p[x]
        return x

    def union(self, a, b, force: bool = False):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        d = [y for y in (self.dead.get(ra), self.dead.get(rb)) if y]
        t = [y for y in (self.acts.get(ra), self.acts.get(rb)) if y]
        if not force and d and t and min(d) < max(t):
            return False
        # Birth years more than 5 apart are different generations (a man born
        # in the 1840s and his namesake grandson), whatever rule brings them
        # together. Both clusters have "their own" father named at least twice,
        # and the fathers differ: different people.
        fa, fb = self.fathers.get(ra, Counter()), self.fathers.get(rb, Counter())
        sa = {k for k, v in fa.items() if v >= 2}
        sb = {k for k, v in fb.items() if v >= 2}
        if not force and sa and sb and not (sa & sb):
            return False
        wa, wb = self.bwin.get(ra), self.bwin.get(rb)
        if wa and wb:
            lo, hi = max(wa[0], wb[0]), min(wa[1], wb[1])
            if not force and lo > hi:
                return False
            self.bwin[rb] = (lo, hi) if lo <= hi else (min(wa[0], wb[0]), max(wa[1], wb[1]))
        elif wa:
            self.bwin[rb] = wa
        ba, bb = self.born.get(ra), self.born.get(rb)
        if ba and bb:
            lo, hi = min(ba[0], bb[0]), max(ba[1], bb[1])
            if not force and hi - lo > 5:
                return False
            self.born[rb] = (lo, hi)
        elif ba:
            self.born[rb] = ba
        self.p[ra] = rb
        if fa or fb:
            self.fathers[rb] = fa + fb
        if d:
            self.dead[rb] = min(d)
        if t:
            self.acts[rb] = max(t)
        return True


def cluster(conn: sqlite3.Connection, pairs: list[tuple[int, int, float]]) -> dict:
    """Mentions -> persons: Splink >= AUTO, reviewers' decisions, merging of
    parents and spouses, family-context rules."""
    F = {f["unique_id"]: f for f in features(conn)}
    # Sex missing from a mention (a father named only on a receipt) is taken
    # from the given name: otherwise "Paweł (?)" and "Paweł (m)" never met in
    # the rules and a well-known father became a separate person.
    by_name: dict[str, Counter] = {}
    for f in F.values():
        if f["given"] and f["sex"]:
            by_name.setdefault(f["given"], Counter())[f["sex"]] += 1
    for f in F.values():
        if not f["sex"] and f["given"] in by_name:
            sx, n = by_name[f["given"]].most_common(1)[0]
            if n >= 3 and n >= 0.9 * sum(by_name[f["given"]].values()):
                f["sex"] = sx
    over = conn.execute("SELECT mention_a, mention_b, same FROM identity_override").fetchall()
    apart = {(min(a, b), max(a, b)) for a, b, s in over if not s}
    uf = _UF()
    how = {}

    def blocked(a, b):
        # "Different" from a reviewer: never merge clusters containing that pair.
        ra, rb = uf.find(a), uf.find(b)
        return any({uf.find(x), uf.find(y)} == {ra, rb} for x, y in apart)

    uf.track(F)
    # First all "same person" decisions of reviewers, but never through an
    # explicit "different": a chain of decisions (A=B, B=C) must not merge A
    # with someone A was separated from.
    for a, b, s in over:
        if s and not blocked(a, b):
            uf.union(a, b, force=True)
            how[a] = how[b] = "human"
    for a, b, p in sorted(pairs, key=lambda x: -x[2]):
        if p >= AUTO and not blocked(a, b):
            uf.union(a, b)
    # A mention without a surname in a document that has exactly one person with
    # the same given name and a surname is that person: in a household's tax
    # book a bare "Jan" on another sheet is the same Jan Nowak. Otherwise the
    # tree fills with hundreds of surname-less namesakes.
    doc_of = dict(conn.execute("SELECT s.id, s.document_id FROM sheet s"))
    named: dict[tuple, set[int]] = {}
    for m, fm in F.items():
        if fm["given"] and fm["surname_key"]:
            named.setdefault((doc_of.get(fm["sheet"]), fm["given"], fm["sex"]), set()).add(m)
    for m, fm in F.items():
        if fm["given"] and not fm["surname_key"]:
            cands = named.get((doc_of.get(fm["sheet"]), fm["given"], fm["sex"]), set())
            roots = {uf.find(x) for x in cands}
            if len(roots) == 1:
                x = next(iter(cands))
                if not blocked(m, x) and uf.union(m, x):
                    how.setdefault(m, "document")

    # Given name, surname and father's name agree and birth years do not
    # contradict: one person ("Piotra Nowaka syna Pawła" in five court cases).
    medium: dict[tuple, list[int]] = {}
    for m, fm in F.items():
        if fm["given"] and fm["father_given"] and fm["surname_key"]:
            medium.setdefault((fm["given"], fm["surname_key"], fm["father_given"]), []).append(m)
    for ms in medium.values():
        sx = Counter(F[x]["sex"] for x in ms if F[x]["sex"]).most_common(1)
        ms = [x for x in ms if not (sx and F[x]["sex"] and F[x]["sex"] != sx[0][0])]
        # Different birth years are different people (two sons with the same
        # name born three years apart: the first probably died young and the
        # next son got his name). Undated mentions are one person; they join a
        # dated one only if there is exactly one.
        dated: list[list[int]] = []
        for x in sorted((x for x in ms if F[x]["birth_year"]), key=lambda x: F[x]["birth_year"]):
            if dated and F[x]["birth_year"] - F[dated[-1][0]]["birth_year"] <= 2:
                dated[-1].append(x)
            else:
                dated.append([x])
        undated = [x for x in ms if not F[x]["birth_year"]]
        groups = dated + ([undated] if undated else [])
        if len(dated) == 1 and undated:
            groups = [dated[0] + undated]
        for g in groups:
            for x in g[1:]:
                if not blocked(g[0], x) and uf.union(g[0], x):
                    how.setdefault(x, "medium")

    # Dominant candidate: a mention "given + surname" without a father and
    # without contradictions belongs to the one big cluster of that name if the
    # document year lies within that person's documented life. A different
    # father or sex and the rule does not fire (a namesake with another father
    # stays separate). Without it a family archive shows a dozen copies of its
    # central person.
    def dominant():
        clusters_now: dict[int, list[int]] = {}
        for m in F:
            clusters_now.setdefault(uf.find(m), []).append(m)
        big: dict[tuple, list[int]] = {}
        big_father: dict[int, str] = {}
        for root, ms in clusters_now.items():
            if len(ms) < 5:
                continue
            g = Counter(F[x]["given"] for x in ms if F[x]["given"]).most_common(1)
            k = Counter(F[x]["surname_key"] for x in ms if F[x]["surname_key"]).most_common(1)
            f = Counter(F[x]["father_given"] for x in ms if F[x]["father_given"]).most_common(1)
            if g and k:
                big.setdefault((g[0][0], k[0][0]), []).append(root)
            if f:
                big_father[root] = f[0][0]
        for m, fm in F.items():
            if not fm["given"] or not fm["surname_key"]:
                continue
            # A named father only if it is the big cluster's father.
            if fm["father_given"] and not any(big_father.get(r) == fm["father_given"]
                                              for r in big.get((fm["given"], fm["surname_key"]), [])):
                continue
            roots = sorted(big.get((fm["given"], fm["surname_key"]), []),
                           key=lambda r: -len(clusters_now[r]))
            # Dominant = the largest, if it is at least three times the next one.
            if not roots or (len(roots) > 1 and len(clusters_now[roots[0]]) < 3 * len(clusters_now[roots[1]])):
                continue
            roots = roots[:1]
            if fm["father_given"] and big_father.get(roots[0]) != fm["father_given"]:
                continue
            if uf.find(m) == roots[0] or len(clusters_now.get(uf.find(m), [])) >= 5:
                continue
            ms = clusters_now[roots[0]]
            ys = [F[x]["doc_year"] for x in ms if F[x]["doc_year"]]
            sx = {F[x]["sex"] for x in ms if F[x]["sex"]}
            if fm["sex"] and sx and fm["sex"] not in sx:
                continue
            if fm["doc_year"] and ys and not (min(ys) - 5 <= fm["doc_year"] <= max(ys) + 5):
                continue
            # The mention's birth year must agree with the cluster: a woman born
            # 40 years earlier is not the central person's wife of the same name.
            bys = [F[x]["birth_year"] for x in ms if F[x]["birth_year"]]
            if fm["birth_year"] and bys and min(abs(fm["birth_year"] - y) for y in bys) > 2:
                continue
            # And the other way round: a mention from another cluster with a
            # different birth year.
            own = [F[x]["birth_year"] for x in clusters_now.get(uf.find(m), []) if F[x]["birth_year"]]
            if own and bys and min(abs(a - b) for a in own for b in bys) > 2:
                continue
            if not blocked(m, ms[0]) and uf.union(m, ms[0]):
                how.setdefault(m, "dominant")

    dominant()

    # Given name, father's name and birth year agree: one person, even if the
    # surname was read differently (two misreadings of one surname, both sons
    # of the same father, both born the same year): three independent matches
    # outweigh a reading error.
    import difflib
    strong: dict[tuple, list[int]] = {}
    for m, fm in F.items():
        if fm["given"] and fm["father_given"] and fm["birth_year"]:
            strong.setdefault((fm["given"], fm["father_given"], fm["birth_year"], fm["sex"]),
                              []).append(m)
    for ms in strong.values():
        for x in ms[1:]:
            a, b = F[ms[0]]["surname_key"] or "", F[x]["surname_key"] or ""
            if (not a or not b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.4) \
                    and not blocked(ms[0], x) and uf.union(ms[0], x):
                how.setdefault(x, "strong")
    # Parents of one person with the same given name are one person ("Jan syn
    # Pawła" in sixty documents -> one Paweł); likewise spouses. Until stable.
    rels = conn.execute("SELECT mention_id, rel, target_id FROM mention_rel").fetchall()
    parent_of: dict[int, list[int]] = {}
    spouse_of: dict[int, list[int]] = {}
    for a, rel, b in rels:
        if rel in ("son", "daughter", "child"):
            parent_of.setdefault(a, []).append(b)
        elif rel in ("father", "mother"):
            parent_of.setdefault(b, []).append(a)
        elif rel in ("wife", "husband", "widow_of", "widower_of"):
            spouse_of.setdefault(a, []).append(b)
            spouse_of.setdefault(b, []).append(a)
    # And the other way round: children of one person with the same given name
    # are one person (a bare "Piotr" next to "Piotr Nowak" in the same family),
    # if birth years do not contradict (a child could be named after a dead sibling).
    children_of: dict[int, list[int]] = {}
    for child, targets in parent_of.items():
        for t in targets:
            children_of.setdefault(t, []).append(child)

    def by_compatible(xs):
        out = []
        for x in xs:
            for g in out:
                ys = [F[y]["birth_year"] for y in g if F[y]["birth_year"]]
                bx = F[x]["birth_year"]
                if not bx or not ys or all(abs(bx - y) <= 2 for y in ys):
                    g.append(x)
                    break
            else:
                out.append([x])
        return out

    def by_family_context():
        """A misread surname creates a fictitious "family" (a surname nobody
        bears, a man recorded under his wife's surname form, a misread given
        name with the same wife and child as a known man). Two rules for small
        clusters (<= 3 mentions) whose surname is a "family" of <= 3 mentions in
        the whole archive:
        1) given name + father agree with exactly one known person (>= 10 mentions);
        2) >= 2 matching relatives (wife and child, two children) with a known
           person of the same sex — then even the given name may be misread.
        Birth years and "deceased before acting" are guarded by uf.union."""
        fam = Counter(f["surname_key"] for f in F.values() if f["surname_key"])
        cl: dict[int, list[int]] = {}
        for m in F:
            cl.setdefault(uf.find(m), []).append(m)
        sig: dict[int, set] = {}
        for a, rel, b in rels:
            if a not in F or b not in F or not F[a]["given"] or not F[b]["given"]:
                continue
            if rel in ("son", "daughter", "child"):
                sig.setdefault(a, set()).add(("parent", F[b]["given"]))
                sig.setdefault(b, set()).add(("child", F[a]["given"]))
            elif rel in ("father", "mother"):
                sig.setdefault(a, set()).add(("child", F[b]["given"]))
                sig.setdefault(b, set()).add(("parent", F[a]["given"]))
            elif rel in ("wife", "husband", "widow_of", "widower_of"):
                sig.setdefault(a, set()).add(("spouse", F[b]["given"]))
                sig.setdefault(b, set()).add(("spouse", F[a]["given"]))

        def top(ms, k):
            c = Counter(F[x][k] for x in ms if F[x][k]).most_common(1)
            return c[0][0] if c else None

        info = {r: {"given": top(ms, "given"), "father": top(ms, "father_given"),
                    "sur": top(ms, "surname_key"), "sex": top(ms, "sex"),
                    "years": [F[x]["doc_year"] for x in ms if F[x]["doc_year"]],
                    "sig": set().union(*(sig.get(x, set()) for x in ms))}
                for r, ms in cl.items()}
        big = {r for r, ms in cl.items() if len(ms) >= 10}
        by_pair: dict[tuple, list[int]] = {}
        for r in big:
            if info[r]["given"] and info[r]["father"]:
                by_pair.setdefault((info[r]["given"], info[r]["father"]), []).append(r)
        for r, ms in list(cl.items()):
            a = info[r]
            if len(ms) > 3 or r in big or (a["sur"] and fam[a["sur"]] > 3):
                continue
            target = None
            cands = by_pair.get((a["given"], a["father"]), []) if a["father"] else []
            if len(cands) == 1:
                target = cands[0]
            elif a["sig"]:
                scored = []
                for b in big:
                    B = info[b]
                    if a["sex"] and B["sex"] and a["sex"] != B["sex"]:
                        continue
                    hits = a["sig"] & B["sig"]
                    if len(hits) >= 2 and len({k for k, _ in hits}) >= 1:
                        scored.append((len(hits), b))
                scored.sort(reverse=True)
                if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                    target = scored[0][1]
            if target is None:
                continue
            ys, ty = a["years"], info[target]["years"]
            if ys and ty and not (min(ty) - 10 <= min(ys) and max(ys) <= max(ty) + 10):
                continue
            if not blocked(r, target) and uf.union(r, target):
                for x in ms:
                    how.setdefault(x, "family-context")

    def same_document():
        """Within one document the same given name and surname are the same
        person if fathers and maiden names do not contradict (one woman named
        four times in one court case, each time with the same husband, used to
        become four persons)."""
        groups: dict[tuple, list[int]] = {}
        for m, f in F.items():
            if f["given"] and f["surname_key"]:
                groups.setdefault((f["doc"], f["given"], f["surname_key"]), []).append(m)
        for ms in groups.values():
            if len(ms) < 2:
                continue
            fathers = {F[x]["father_given"] for x in ms if F[x]["father_given"]}
            maidens = {F[x]["maiden_key"] for x in ms if F[x]["maiden_key"]}
            sexes = {F[x]["sex"] for x in ms if F[x]["sex"]}
            if len(fathers) > 1 or len(maidens) > 1 or len(sexes) > 1:
                continue
            for x in ms[1:]:
                if not blocked(ms[0], x) and uf.union(x, ms[0]):
                    how.setdefault(x, "same-document")

    def same_spouse():
        """Same given name, surname and spouse's name: one person (Anna Nowak,
        wife of Piotr, is not Anna Nowak, wife of Jan; but every "Anna, wife of
        Jan" is one). Fathers and maiden names must not contradict."""
        cl: dict[int, list[int]] = {}
        for m in F:
            cl.setdefault(uf.find(m), []).append(m)
        groups: dict[tuple, list[int]] = {}
        for r, ms in cl.items():
            g = Counter(F[x]["given"] for x in ms if F[x]["given"]).most_common(1)
            k = Counter(F[x]["surname_key"] for x in ms if F[x]["surname_key"]).most_common(1)
            sp = {F[x]["spouse_given"] for x in ms if F[x]["spouse_given"]}
            if g and k and len(sp) == 1:
                groups.setdefault((g[0][0], k[0][0], sp.pop()), []).append(r)
        for roots in groups.values():
            if len(roots) < 2:
                continue
            fathers = {F[x]["father_given"] for r in roots for x in cl[r] if F[x]["father_given"]}
            maidens = {F[x]["maiden_key"] for r in roots for x in cl[r] if F[x]["maiden_key"]}
            if len(fathers) > 1 or len(maidens) > 1:
                continue
            roots.sort(key=lambda r: -len(cl[r]))
            for r in roots[1:]:
                if not blocked(r, roots[0]) and uf.union(r, roots[0]):
                    how.setdefault(cl[r][0], "same-spouse")

    def weak_father():
        """A single mention "Jan Nowak, son of X" next to a Jan Nowak with
        hundreds of mentions and another father: a father who occurs only in
        this line and is not a known person of the family is most often a
        misreading of the father's name. Such a mention joins the dominant person
        with the same given name and surname (>= 30 mentions and five times the
        next one) if the document year lies within that person's life; birth
        years are guarded by uf.union."""
        cl: dict[int, list[int]] = {}
        for m in F:
            cl.setdefault(uf.find(m), []).append(m)

        def top(ms, k):
            c = Counter(F[x][k] for x in ms if F[x][k]).most_common(1)
            return c[0][0] if c else None
        groups: dict[tuple, list[int]] = {}
        for r, ms in cl.items():
            g, k = top(ms, "given"), top(ms, "surname_key")
            if g and k:
                groups.setdefault((g, k), []).append(r)
        # Known fathers of a family: given names of persons with this surname
        # and >= 2 mentions.
        known: dict[str, set] = {}
        for r, ms in cl.items():
            if len(ms) >= 2 and top(ms, "surname_key") and top(ms, "given"):
                known.setdefault(top(ms, "surname_key"), set()).add(top(ms, "given"))
        for (g, k), roots in groups.items():
            roots.sort(key=lambda r: -len(cl[r]))
            dom = roots[0]
            if len(cl[dom]) < 30 or (len(roots) > 1 and len(cl[dom]) < 5 * len(cl[roots[1]])):
                continue
            ys = [F[x]["doc_year"] for x in cl[dom] if F[x]["doc_year"]]
            for r in roots[1:]:
                if len(cl[r]) > 1:
                    continue
                f = top(cl[r], "father_given")
                if f and f in known.get(k, set()):
                    continue              # the father is a known family member: a real namesake
                y = F[cl[r][0]]["doc_year"]
                if y and ys and not (min(ys) - 5 <= y <= max(ys) + 5):
                    continue
                if not blocked(r, dom) and uf.union(r, dom):
                    how.setdefault(cl[r][0], "weak-father")

    def name_unique():
        """Given name + surname that belongs to one person in the archive is
        one person (otherwise a woman mentioned in a dozen documents over
        fifteen years becomes a dozen persons). Not merged when there are
        several fathers (namesakes), different maiden names (Anna née Kowalska
        is not Anna née Wiśniewska), or documents spread over more than 60
        years; birth years and "deceased before acting" are guarded by uf.union."""
        import difflib
        cl: dict[int, list[int]] = {}
        for m in F:
            cl.setdefault(uf.find(m), []).append(m)
        groups: dict[tuple, list[int]] = {}
        for root, ms in cl.items():
            g = Counter(F[x]["given"] for x in ms if F[x]["given"]).most_common(1)
            k = Counter(F[x]["surname_key"] for x in ms if F[x]["surname_key"]).most_common(1)
            if g and k:
                groups.setdefault((g[0][0], k[0][0]), []).append(root)
        for roots in groups.values():
            if len(roots) < 2:
                continue
            info = {}
            for r in roots:
                ms = cl[r]
                info[r] = {
                    "fathers": {F[x]["father_given"] for x in ms if F[x]["father_given"]},
                    "maidens": {F[x]["maiden_key"] for x in ms if F[x]["maiden_key"]},
                    "sex": {F[x]["sex"] for x in ms if F[x]["sex"]},
                    "years": [F[x]["doc_year"] for x in ms if F[x]["doc_year"]]}
            fathers = set().union(*(i["fathers"] for i in info.values()))
            if len(fathers) > 1:
                continue                  # namesakes with different fathers — no guessing
            if len(set().union(*(i["sex"] for i in info.values()))) > 1:
                continue
            maidens = sorted(set().union(*(i["maidens"] for i in info.values())))
            distinct = []
            for mk in maidens:
                if not any(difflib.SequenceMatcher(None, mk, d).ratio() >= 0.8 for d in distinct):
                    distinct.append(mk)
            if len(distinct) > 1:
                # Several women with different maiden names: merge only within
                # one maiden name; without one there is no telling which.
                by_m: dict[str, list[int]] = {}
                for r, i in info.items():
                    for mk in i["maidens"]:
                        d = next(d for d in distinct
                                 if difflib.SequenceMatcher(None, mk, d).ratio() >= 0.8)
                        by_m.setdefault(d, []).append(r)
                parts = [v for v in by_m.values() if len(v) > 1]
            else:
                parts = [roots]
            for part in parts:
                ys = [y for r in part for y in info[r]["years"]]
                if ys and max(ys) - min(ys) > 60:
                    continue
                part = sorted(part, key=lambda r: -len(cl[r]))
                for r in part[1:]:
                    if not blocked(part[0], r) and uf.union(r, part[0]):
                        how.setdefault(r, "name-unique")

    def propagate():
        changed = True
        while changed:
            changed = False
            groups: dict[tuple, list[int]] = {}
            for par, kids in children_of.items():
                for k in kids:
                    fk = F.get(k)
                    if fk and fk["given"]:
                        groups.setdefault((uf.find(par), fk["given"], fk["sex"]), []).append(k)
            for ks in groups.values():
                for g in by_compatible(ks):
                    for k in g[1:]:
                        if not blocked(g[0], k) and uf.union(g[0], k):
                            how.setdefault(k, "sibling")
                            changed = True
            for table, tag in ((parent_of, "parent"), (spouse_of, "spouse")):
                groups: dict[tuple, list[int]] = {}
                for child, targets in table.items():
                    for t in targets:
                        ft = F.get(t)
                        if not ft or not ft["given"]:
                            continue
                        groups.setdefault((uf.find(child), ft["given"], ft["sex"]), []).append(t)
                # As with children — only birth-year-compatible ones: a single
                # inverted relation ("Paweł s. Jana" instead of "Jan s. Pawła")
                # otherwise glues a grandfather to his namesake grandson.
                for ts in groups.values():
                    for g in by_compatible(ts):
                        for t in g[1:]:
                            if not blocked(g[0], t) and uf.union(g[0], t):
                                how.setdefault(t, tag)
                                changed = True

    propagate()
    # Second pass: after families merged, the spouse's cluster of a central
    # person has grown big too, and bare mentions of her now have a target.
    dominant()
    same_document()
    by_family_context()
    same_spouse()
    name_unique()
    weak_father()
    # After context and unique-name merges a child lands in a big cluster — and
    # its parents (a bare father's name on a late receipt) must merge with the father.
    propagate()
    by_family_context()
    clusters: dict[int, list[int]] = {}
    for m in F:
        clusters.setdefault(uf.find(m), []).append(m)
    # Split a cluster with two clearly different fathers, each named >= 3 times
    # (two namesakes glued together gradually, one mention at a time — the
    # guard in union could not see it). Mentions with a father go to their own
    # father's part, mentions without one to the largest part.
    for root in list(clusters):
        ms = clusters[root]
        fc = Counter(F[x]["father_given"] for x in ms if F[x]["father_given"])
        strong = [f for f, k in fc.most_common() if k >= 3]
        if len(strong) < 2:
            continue
        parts = {f: [x for x in ms if F[x]["father_given"] == f] for f in strong}
        main = strong[0]
        parts[main] += [x for x in ms if F[x]["father_given"] not in parts]
        # Unless people said it is one person: then one of the fathers is misread.
        part_of = {x: f for f, xs in parts.items() for x in xs}
        for a, b, s in over:
            fa, fb = part_of.get(a), part_of.get(b)
            if s and fa and fb and fa != fb:
                part_of.update(dict.fromkeys(parts[fb], fa))
                parts[fa] += parts.pop(fb)
        if len(parts) < 2:
            continue
        del clusters[root]
        for f, xs in parts.items():
            clusters[xs[0]] = xs
            for x in xs:
                how.setdefault(x, "split-father")
    conn.execute("DELETE FROM person_link")
    conn.execute("DELETE FROM person")
    for root, ms in clusters.items():
        fs = [F[m] for m in ms]
        top = lambda k: (Counter(f[k] for f in fs if f[k]).most_common(1) or [(None,)])[0][0]  # noqa: E731
        years = [f["doc_year"] for f in fs if f["doc_year"]]
        sur = Counter(f["surname"] for f in fs if f["surname"]).most_common(1)
        cur = conn.execute(
            "INSERT INTO person (given, surname, sex, father_given, n_mentions, first_year,"
            " last_year, birth_year) VALUES (?,?,?,?,?,?,?,?)",
            (top("given"), sur[0][0] if sur else None, top("sex"), top("father_given"),
             len(ms), min(years) if years else None, max(years) if years else None,
             top("birth_year")))
        conn.executemany("INSERT INTO person_link (mention_id, person_id, how) VALUES (?,?,?)",
                         [(m, cur.lastrowid, how.get(m, "splink")) for m in ms])
    conn.commit()
    return {"persons": len(clusters), "multi": sum(len(v) > 1 for v in clusters.values()),
            "uf": uf}


def merge_candidates(conn: sqlite3.Connection, pairs, lo: float = 0.6,
                     min_mentions: int = 2) -> list[tuple[int, int, float, int, int]]:
    """Pairs of persons for a card: each smaller person only with its most
    probable bigger one.

    (small_person, big_person, probability, small_mention, big_mention).
    """
    pid = dict(conn.execute("SELECT mention_id, person_id FROM person_link"))
    n = dict(conn.execute("SELECT id, n_mentions FROM person"))
    best: dict[int, tuple] = {}
    for a, b, p in pairs:
        x, y = pid.get(a), pid.get(b)
        if x is None or y is None or x == y or not (lo <= p < AUTO):
            continue
        small, big, ms, mb = (x, y, a, b) if (n[x], x) < (n[y], y) else (y, x, b, a)
        if n[small] < min_mentions:
            continue
        cur = best.get(small)
        if cur is None or (p, n[big]) > (cur[2], n[cur[1]]):
            best[small] = (small, big, p, ms, mb)
    return sorted(best.values(), key=lambda t: -t[2])


def _person_summary(conn, person_id: int) -> dict:
    rows = conn.execute(
        "SELECT pm.name, pm.sheet_id, pm.role, n.given, n.surname FROM person_link l"
        "  JOIN person_mention pm ON pm.id = l.mention_id"
        "  JOIN mention_name n ON n.mention_id = pm.id WHERE l.person_id = ?",
        (person_id,)).fetchall()
    p = conn.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    return {
        "names": ", ".join(f"{k} ×{v}" if v > 1 else k
                           for k, v in Counter(r[0] for r in rows).most_common(5)),
        "father": p["father_given"] or "—",
        "years": f"{p['first_year'] or '?'}–{p['last_year'] or '?'}",
        "birth": p["birth_year"] or "—",
        "docs": len({r[1] for r in rows}),
        "n": p["n_mentions"],
    }


def build_merge_cards(conn: sqlite3.Connection, pairs) -> int:
    """"Is this the same person?" cards from candidate pairs."""
    from .htr.gt import page_image
    from .db import DATA
    created = 0
    asked = _asked_pairs(conn)
    for small, big, p, ms, mb in merge_candidates(conn, pairs):
        if frozenset((small, big)) in asked:
            continue
        A, B = _person_summary(conn, small), _person_summary(conn, big)
        imgs = []
        for m in (ms, mb):
            lid = conn.execute("SELECT line_id FROM person_mention WHERE id = ?", (m,)).fetchone()[0]
            try:
                imgs.append(str(page_image(conn, [lid]).relative_to(DATA)) if lid else None)
            except Exception:
                imgs.append(None)
        if None in imgs:
            continue
        payload = {
            "question": "Is this the same person?",
            "document": f"{A['names']}  ↔  {B['names']}", "folder": "persons",
            "images": imgs,
            "captions": [f"A: {A['names']} (frame 1)", f"B: {B['names']} (frame 1)"],
            "metrics": {
                "A — as written": A["names"], "A — father": A["father"],
                "A — document years": A["years"], "A — born": A["birth"],
                "A — mentions / documents": f"{A['n']} / {A['docs']}",
                "B — as written": B["names"], "B — father": B["father"],
                "B — document years": B["years"], "B — born": B["birth"],
                "B — mentions / documents": f"{B['n']} / {B['docs']}",
                "machine score": f"{p:.2f}",
            },
            "hint": ("Often this is the same person whose surname was misread "
                     "(e.g. Nowak / Nowik / Nowek). Look at the father's name, the years "
                     "and the documents. Different fathers or generations mean different people."),
            "options": [{"value": "same", "label": "Yes, the same person"},
                        {"value": "diff", "label": "No, different people"}],
            "mentions": [ms, mb],
        }
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('same-person', ?, ?, ?)",
            (f"{min(ms, mb)}-{max(ms, mb)}", json.dumps(payload, ensure_ascii=False), 50.0))
        created += cur.rowcount
    conn.commit()
    return created


def _override(conn: sqlite3.Connection, a: int, b: int, same: int, reviewer: str) -> bool:
    """A person's "same" or "different" for two mentions. False if one of them is gone, for
    example with a sheet that was stitched into another one: the decision stays on its card."""
    return bool(conn.execute(
        "INSERT OR REPLACE INTO identity_override (mention_a, mention_b, same, reviewer)"
        " SELECT ?, ?, ?, ? WHERE (SELECT COUNT(*) FROM person_mention WHERE id IN (?, ?)) = 2",
        (min(a, b), max(a, b), same, reviewer, a, b)).rowcount)


def decisions_about_gone_mentions(conn: sqlite3.Connection) -> list[str]:
    """Answered cards (kind and target) with a mention that is not in the archive any more."""
    from .decisions import mention_cards
    there = {i for (i,) in conn.execute("SELECT id FROM person_mention")}
    return [f"{c.kind} {c.target}" for c in mention_cards(conn)
            if c.decided and not c.mentions <= there]


def apply_merge_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    """same-person card decisions -> identity_override (wins over automation)."""
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'same-person' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for payload, verdict, reviewer in rows:
        v = json.loads(verdict)
        if v not in ("same", "diff"):
            continue
        a, b = json.loads(payload)["mentions"]
        n += _override(conn, a, b, 1 if v == "same" else 0, reviewer)
    conn.commit()
    return n


# ---------------------------------------------------------------- surname variants

# Decisions written straight into surname_canon by a person, outside the card
# queue (reviewer 'manual…'), are newer than any card decision on the same
# spelling and win: otherwise every identity run would bring the old card back.
MANUAL_REVIEWER = "manual"


def surname_groups(conn: sqlite3.Connection, min_count: int = 2,
                   ratio: float = 0.75) -> list[list[tuple[str, int]]]:
    """Groups of similar surname spellings (not yet decided by a reviewer)."""
    import difflib
    done = {r[0] for r in conn.execute("SELECT variant FROM surname_canon")}
    cnt = Counter(s for (s,) in conn.execute(
        "SELECT surname FROM mention_name WHERE surname <> ''"))
    names = [s for s, n in cnt.most_common() if n >= min_count and s not in done]
    used, groups = set(), []
    for s in names:
        if s in used:
            continue
        k, g = surname_key(s), [s]
        used.add(s)
        for t in names:
            if t not in used and difflib.SequenceMatcher(None, k, surname_key(t)).ratio() >= ratio:
                g.append(t)
                used.add(t)
        if len(g) > 1:
            groups.append([(x, cnt[x]) for x in g])
    return groups


def _variant_crops(conn: sqlite3.Connection, variants: list[str], per: int = 2,
                   limit: int = 16) -> dict:
    """Crops of lines where the machine read each spelling: the reviewer checks
    against the document, not against the machine reading. Up to `per` lines
    per spelling."""
    from .htr.gt import block_image
    from .db import DATA
    imgs, caps = [], []
    for v in variants:
        for name, lid, fn in conn.execute(
                "SELECT pm.name, pm.line_id, d.filename FROM mention_name n"
                "  JOIN person_mention pm ON pm.id = n.mention_id"
                "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
                " WHERE n.surname = ? AND pm.line_id IS NOT NULL"
                " GROUP BY d.id ORDER BY pm.id LIMIT ?", (v, per)):
            try:
                imgs.append(str(block_image(conn, [lid]).relative_to(DATA)))
            except Exception:
                continue
            caps.append(f"“{v}” — the machine read “{name}” ({fn})")
            if len(imgs) >= limit:
                return {"images": imgs, "captions": caps}
    return {"images": imgs, "captions": caps}


def build_surname_cards(conn: sqlite3.Connection) -> int:
    created = 0
    for g in surname_groups(conn):
        variants = [v for v, _ in g]
        fields = [{"name": "canon", "label": "Correct spelling",
                   "value": variants[0], "choices": [[v, f"{v} (×{n})"] for v, n in g]}]
        fields += [{"name": f"v{i}", "label": f"“{v}” (×{n}) — the same surname?",
                    "value": "yes", "choices": [["yes", "yes, the same"],
                                                ["no", "no, a different surname"]],
                    "variant": v} for i, (v, n) in enumerate(g)]
        payload = {
            "question": "Variants of one surname?",
            "document": " / ".join(variants[:6]) + (" …" if len(variants) > 6 else ""),
            "folder": "surnames",
            "hint": ("The machine read the surname differently in different documents. "
                     "Choose the correct spelling and mark “no” for those that are really a "
                     "different surname (another family). The tree will use one spelling; "
                     "the spelling in the document stays in a note."),
            "fields": fields, "submit": "Save",
        }
        payload.update(_variant_crops(conn, variants))
        cur = conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
            " VALUES ('surname-group', ?, ?, ?)",
            (variants[0], json.dumps(payload, ensure_ascii=False), 55.0))
        created += cur.rowcount
    conn.commit()
    return created


def apply_surname_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'surname-group' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    manual = {v for (v,) in conn.execute(           # see MANUAL_REVIEWER
        "SELECT variant FROM surname_canon WHERE reviewer LIKE ?", (MANUAL_REVIEWER + "%",))}
    n = 0
    for payload, verdict, reviewer in rows:
        v = json.loads(verdict)
        if not isinstance(v, dict) or not v.get("canon"):
            continue
        for fl in json.loads(payload)["fields"]:
            if fl.get("variant") in manual:
                continue
            if fl["name"].startswith("v") and v.get(fl["name"]) == "yes":
                conn.execute("INSERT OR REPLACE INTO surname_canon (variant, canonical, reviewer)"
                             " VALUES (?,?,?)", (fl["variant"], v["canon"], reviewer))
                n += 1
    conn.commit()
    return n


# ------------------------------------------------- doubtful surnames: to reviewers

SURNAME_RARE = 3        # a surname with <= this many mentions is a suspected misreading
SURNAME_BIG = 15        # a "big" family it might belong to
SURNAME_OTHER = "__other__"


def _is_cyrillic(ch: str) -> bool:
    return "Ѐ" <= ch <= "ӿ"


def _native_cap(word: str) -> bool:
    """The word starts with a capital letter of the script names are normalised to."""
    if not word or not word[0].isupper():
        return False
    return _is_cyrillic(word[0]) == (name_language() in _CYRILLIC_LANGS)


def _surname_word(s: str) -> bool:
    """A single capitalised word that can be a surname (3–25 letters)."""
    return (_native_cap(s) and bool(re.fullmatch(r"\w(?:[^\W\d_]|['’ʼ-]){2,24}", s))
            and s[1:] == s[1:].lower())


def _ensure_mention_surname(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS mention_surname ("
                 " mention_id INTEGER PRIMARY KEY, surname TEXT NOT NULL, reviewer TEXT,"
                 " decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")
    # NULL = leave as is; drop_it = 1 = not a person (a date, a village, nothing).
    conn.execute("CREATE TABLE IF NOT EXISTS mention_fix ("
                 " mention_id INTEGER PRIMARY KEY, given TEXT, surname TEXT, maiden TEXT,"
                 " father_given TEXT, sex TEXT, drop_it INTEGER NOT NULL DEFAULT 0,"
                 " note TEXT, reviewer TEXT,"
                 " decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")


def build_surname_check_cards(conn: sqlite3.Connection) -> int:
    """"Which surname is this?" cards with the line image.

    1) A rare spelling (<= SURNAME_RARE mentions) similar to a big family: one
       card per spelling, up to three lines (a separate family, or a misreading
       of the big one?). The answer goes to surname_canon for the whole spelling.
    2) Contradicting context: the same woman (given + maiden name) belongs to
       one family everywhere, but here to a similar other one. A card per
       mention -> mention_surname.
    """
    import difflib
    from .htr.gt import block_image, page_image
    from .db import DATA
    _ensure_mention_surname(conn)
    canon = dict(conn.execute("SELECT variant, canonical FROM surname_canon"))
    human = {v for v, r in conn.execute("SELECT variant, reviewer FROM surname_canon")
             if r and "@" in r}
    rows = conn.execute(
        "SELECT n.mention_id, n.given, n.surname, n.maiden, pm.name, pm.line_id, pm.sheet_id, pm.role,"
        "       d.filename, d.folder, t.text FROM mention_name n"
        "  JOIN person_mention pm ON pm.id = n.mention_id"
        "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
        "  LEFT JOIN line_text t ON t.line_id = pm.line_id"
        " WHERE n.surname <> '' AND pm.line_id IS NOT NULL").fetchall()
    C = lambda s: canon.get(s, s)  # noqa: E731
    cnt = Counter(C(r["surname"]) for r in rows)
    big = [s for s, n in cnt.items() if n >= SURNAME_BIG]

    def similar(s):
        k = surname_key(s)
        out = [(difflib.SequenceMatcher(None, k, surname_key(d)).ratio(), d) for d in big if d != s]
        # Or the same stem: badly garbled readings still share the first letters.
        return [d for r, d in sorted(out, reverse=True)
                if r >= 0.7 or (r >= 0.5 and surname_key(d)[:3] == k[:3])][:4]

    def images(ms):
        try:
            imgs = [str(block_image(conn, [m["line_id"]]).relative_to(DATA)) for m in ms]
            page = str(page_image(conn, [ms[0]["line_id"]]).relative_to(DATA))
        except Exception:
            return None
        return imgs + [page]

    created = 0

    def card(target, ms, cur, cands, question, hint, extra):
        nonlocal created
        imgs = images(ms)
        if imgs is None:
            return
        choices = ([["", "— choose —"], [cur, f"a separate surname “{cur}”"]]
                   + [[d, f"it is {d}"] for d in cands if d != cur]
                   + [[SURNAME_OTHER, "other — write it in the comment"]])
        payload = {
            "question": question,
            "document": " / ".join(dict.fromkeys(m["filename"] for m in ms)),
            "folder": "surnames",
            "images": imgs,
            "captions": [f"{m['filename']}: “{m['name']}” — {(m['text'] or '').strip()[:80]}"
                         for m in ms] + ["the whole page of the first line"],
            "hint": hint,
            "fields": [{"name": "surname", "label": "Which surname is this?", "value": "",
                        "choices": choices}],
            "submit": "Save", **extra,
        }
        # Questions touching a focus family come first.
        c = conn.execute("INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                         " VALUES ('surname-check', ?, ?, ?)",
                         (target, json.dumps(payload, ensure_ascii=False),
                          50.0 + 5 * any(_focus_like(d) for d in cands + [cur])))
        created += c.rowcount

    # 1) rare spellings
    by_var: dict[str, list] = {}
    for r in rows:
        if cnt[C(r["surname"])] <= SURNAME_RARE and r["surname"] not in human:
            by_var.setdefault(r["surname"], []).append(r)
    for var, ms in by_var.items():
        if all(m["role"] in OFFICIAL_ROLES for m in ms):
            continue                      # officials' signatures: nobody can read them
        cands = similar(C(var))
        if cands:
            card(var, ms[:3], C(var), cands, f"“{C(var)}” — a separate family or a misreading?",
                 ("This surname occurs only a few times in the archive and resembles a big "
                  "family. Look at the lines: if they show the big family's surname but the "
                  "machine read it differently, choose that family. If it really is another "
                  "surname, choose “separate”. The answer applies to every mention with "
                  "this spelling."),
                 {"variant": var})
    # 2) contradicting context: a woman with the same maiden name in a similar family
    wives = [r for r in rows if r["maiden"]]
    for r in wives:
        mk, gk = surname_key(C(r["maiden"])), given_key(r["given"])
        fam = Counter(C(o["surname"]) for o in wives
                      if given_key(o["given"]) == gk
                      and difflib.SequenceMatcher(None, mk, surname_key(C(o["maiden"]))).ratio() >= 0.75)
        cur = C(r["surname"])
        top, n = fam.most_common(1)[0]
        # Mere spelling variants are decided by surname-group cards.
        if top != cur and n >= 3 * fam[cur] and top in similar(cur) \
                and difflib.SequenceMatcher(None, surname_key(top), surname_key(cur)).ratio() < 0.9:
            card(f"m{r['mention_id']}", [r], cur, [top],
                 f"{r['given']} née {r['maiden']}: {cur} or {top}?",
                 (f"A woman with the same given name and maiden name is recorded as “{top}” "
                  f"in other documents ({n} times), but here as “{cur}”. Check what the "
                  f"sheet says."),
                 {"mention_id": r["mention_id"]})
    conn.commit()
    return created


def apply_surname_check_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    _ensure_mention_surname(conn)
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer, d.note FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'surname-check' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    # A later direct decision (see MANUAL_REVIEWER) wins over an older card
    # decision on the same spelling.
    manual = {v for (v,) in conn.execute(
        "SELECT variant FROM surname_canon WHERE reviewer LIKE ?", (MANUAL_REVIEWER + "%",))}
    n = 0
    for payload, verdict, reviewer, note in rows:
        v = json.loads(verdict)
        s = v.get("surname") if isinstance(v, dict) else None
        if s == "__official__":
            continue                      # an official's signature (rule): surname unchanged
        if s == SURNAME_OTHER:
            # Only if the comment is the surname itself. "This is Jan", "no
            # text", a retelling of the document are clarifications handled
            # by apply_owner_notes / mention_fix.
            s = (note or "").strip()
            if not _surname_word(s):
                s = None
        if not s:
            continue
        p = json.loads(payload)
        if p.get("variant") in manual:
            continue
        if p.get("variant"):
            conn.execute("INSERT OR REPLACE INTO surname_canon (variant, canonical, reviewer)"
                         " VALUES (?,?,?)", (p["variant"], s, reviewer))
        elif p.get("mention_id"):
            conn.execute("INSERT OR REPLACE INTO mention_surname (mention_id, surname, reviewer)"
                         " VALUES (?,?,?)", (p["mention_id"], s, reviewer))
        n += 1
    conn.commit()
    return n


# ------------------------------------- "called deceased, but acts later": to reviewers

def build_dead_alive_cards(conn: sqlite3.Connection) -> int:
    """A card per person who is called deceased in one document and still acts
    (pays, sells, sues) in a later one. Either namesakes merged into one person
    or "deceased" is a misreading. Both lines are shown."""
    from .htr.gt import block_image
    from .db import DATA
    rows = conn.execute(
        "SELECT l.person_id, pm.id, pm.role, pm.name, pm.line_id, d.year_hint, d.filename"
        "  FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
        "  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
        " WHERE d.year_hint IS NOT NULL AND pm.line_id IS NOT NULL").fetchall()
    by: dict[int, list] = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    P = {r[0]: r for r in conn.execute("SELECT id, given, surname, father_given FROM person")}
    created = 0
    for pid, ms in by.items():
        dead = sorted((m for m in ms if m[2] == "deceased"), key=lambda m: m[5])
        if not dead:
            continue
        d0 = dead[0]
        later = sorted((m for m in ms if m[2] in ACTS_ROLES and m[5] > d0[5]), key=lambda m: m[5])
        if not later:
            continue
        show = [d0] + later[:1] + (later[-1:] if len(later) > 1 else [])
        try:
            imgs = [str(block_image(conn, [m[4]]).relative_to(DATA)) for m in show]
        except Exception:
            continue
        g, s_, f = P[pid][1], P[pid][2], P[pid][3]
        name = f"{(g or '').capitalize()} {s_ or ''}".strip()
        payload = {
            "question": f"{name}: the same person or namesakes?",
            "document": " / ".join(dict.fromkeys(m[6] for m in show)),
            "folder": "persons",
            "images": imgs,
            "captions": [f"{m[5]} · {m[6]}: “{m[3]}” — "
                         + ("called deceased" if m is d0 else f"acts in person ({m[2]})")
                         for m in show],
            "hint": (f"In the tree this is one person ({name}"
                     f"{', child of ' + f.capitalize() if f else ''}). "
                     f"But in {d0[5]} they are called deceased, and in {later[-1][5]} they still act. "
                     "Most often these are namesakes — father and son, grandfather and grandson "
                     "with the same name. If you know who this is, write it in the comment."),
            "fields": [{"name": "answer", "label": "Who is this?", "value": "",
                        "choices": [["", "— choose —"],
                                    ["namesakes", "different people (namesakes) — split"],
                                    ["same", "the same person — “deceased” is a misreading"]]}],
            "submit": "Save",
            "dead_mention": d0[1], "later_mentions": [m[1] for m in later],
        }
        cur = conn.execute("INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                           " VALUES ('dead-alive', ?, ?, 60)",
                           (f"p{d0[1]}", json.dumps(payload, ensure_ascii=False)))
        created += cur.rowcount
    conn.commit()
    return created


def apply_dead_alive_decisions(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    """"namesakes" -> identity_override "different" between the death mention
    and the later ones; "same" -> the role "deceased" in that mention was wrong."""
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'dead-alive' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for payload, verdict, reviewer in rows:
        v, p = json.loads(verdict), json.loads(payload)
        ans = v.get("answer") if isinstance(v, dict) else None
        if ans == "namesakes":
            n += sum(_override(conn, p["dead_mention"], m, 0, reviewer)
                     for m in p["later_mentions"]) > 0
        elif ans == "same":
            conn.execute("UPDATE person_mention SET role = 'mentioned' WHERE id = ?"
                         " AND role = 'deceased'", (p["dead_mention"],))
            n += 1
    conn.commit()
    return n


# ---------------------------------------- reviewers' comments on surname cards

# Reviewer comments that say "this is not a person" (signature, illegible, a
# date, a place). Ukrainian, Polish and English phrasings.
NOT_PERSON = re.compile(r"(?i)підпис|podpis|не розберу|нема прізвища|не прізвище|не людина|"
                        r"нема тексту|це \d+ \w+|наче пише .* село|signature|illegible|"
                        r"not a person|no surname|not a surname|no text")
_PREFIX = re.compile(r"(?i)^\s*(імовірно|мабуть|можливо|певно|probably|maybe|perhaps|likely)\s+")


def parse_owner_note(note: str, known_given: set[str], families: list[str] = ()) -> dict:
    """A reviewer's comment -> {'surname', 'given', 'father'} or {'not_person': True}.

    Reviewers write naturally: "Surname Given Father's-name", a surname in an
    oblique case, a plural family name, "Given son of Father", "probably
    Surname", and often paste a machine explanation after the answer. Only the
    beginning is used — up to the first explanation. Doubt ("A / B", "unlikely",
    "?") is not applied. A comment in another script than the name language
    counts only if it names a family of the archive; anything else in a foreign
    script is a reading of an official's signature and does not go into the tree.

    The case-ending and patronymic rules below are Ukrainian grammar (the
    default name language); for other languages they simply do not match.
    """
    import difflib
    from .search import skel
    n = (note or "").strip()
    if not n:
        return {}
    head = re.split(r"\n|\s{2,}|[:;(—]\s|(?<=\w{3})\.\s", n)[0].strip()
    if NOT_PERSON.search(head) or NOT_PERSON.search(n[:80]):
        return {"not_person": True}
    if re.search(r"(?i)\s/\s|малоймовірн|не впевн|unlikely|not sure|\?", head):
        return {}
    head = re.sub(r"(?i)^\s*(це|this is|it is)\s+", "", _PREFIX.sub("", head.lstrip("+-–• ")))
    toks = [t.strip(",") for t in head.split()]
    if not toks:
        return {}

    def known(t):
        g = given_key(t)
        if g in known_given:
            return g
        # Oblique cases of a given name -> nominative.
        for suf in ("ові", "еві", "ою", "ею", "ом", "ем", "у", "ю", "а", "я", "и", "і"):
            if g and g.endswith(suf) and len(g) - len(suf) >= 3:
                stem = g[:-len(suf)]
                fem = suf in ("и", "і", "ою", "ею")          # feminine genitive/instrumental
                for cand in ((stem + "а", stem + "я", stem) if fem else (stem, stem + "а", stem + "я")):
                    if given_key(cand) in known_given:
                        return given_key(cand)
        m = difflib.get_close_matches(g or "", known_given, n=1, cutoff=0.85)
        return m[0] if m else None

    def father_of(rest):
        r = " ".join(rest).lower()
        m = re.search(r"(?:son of|daughter of|сина|син|с\.?|s\.)\s+(\w+)|(\w+?)(?:ович|евич|івна|овна)\b", r)
        cand = (m.group(1) or m.group(2)) if m else (rest[0].lower() if rest else None)
        if not cand:
            return None
        forms = (re.sub(r"(ма|на)$", "н", cand), re.sub(r"а$", "", cand), cand, cand + "н")
        for c in forms:                   # exact matches first, then fuzzy ones
            if given_key(c) in known_given:
                return given_key(c)
        for c in forms:
            k = known(c)
            if k:
                return k
        return None

    def family(t):                        # any script -> a family of the archive
        k = skel(t)
        sc = [(difflib.SequenceMatcher(None, k, skel(f)).ratio(), f) for f in families]
        best = max(sc, default=(0, None))
        return best[1] if best[0] >= 0.85 else None

    def base(sur):
        """Oblique or plural form of a surname -> base; similar to an archive family -> it."""
        if len(sur) > 5 and re.search(r"(ук|як|ак|юк|ко|ик|ич|ок|ер|ин)"
                                      r"(ова|ева|ової|овій|ові|ою|ом|у|а|и|і|ів)$", sur):
            sur = re.sub(r"(ова|ева|ової|овій|ові|ою|ом|у|а|и|і|ів)$", "", sur)
        fam = family(sur)
        return fam or sur

    def given_out(t):
        k = known(t)
        return k.capitalize() if k else t

    if not _native_cap(toks[0]):
        # Another script: only a family of the archive counts.
        fam = next((family(t) for t in toks if len(t) > 3 and family(t)), None)
        if not fam:
            return {}
        out = {"surname": fam}
        g = next((known(t) for t in toks[:1] if len(t) > 2 and known(t)), None)
        if g:
            out["given"] = g
            f = father_of(toks[2:])
            if f:
                out["father"] = f
        return out
    if len(toks) > 1 and re.match(r"\d", toks[1]):
        return {}                         # "Placename 20" — a place, not a surname
    out: dict = {}
    if known(toks[0]):                    # "Given Patronymic", "Given Surname"
        out["given"] = given_out(toks[0])
        rest = toks[1:]
        if rest and _native_cap(rest[0]) and not known(rest[0]) \
                and rest[0].lower() not in ("син", "дочка", "донька", "вдова", "жінка",
                                            "son", "daughter", "widow", "wife") \
                and not re.search(r"(ович|евич|івна|овна)$", rest[0].lower()):
            out["surname"] = base(rest[0])
            rest = rest[1:]
        f = father_of(rest)
        if f:
            out["father"] = f
        return out
    s = toks[0]
    if not _surname_word(s):
        return {}
    out["surname"] = base(s)
    if len(toks) > 1 and known(toks[1]):
        out["given"] = given_out(toks[1])
        f = father_of(toks[2:])
        if f:
            out["father"] = f
    return out


def apply_owner_notes(conn: sqlite3.Connection) -> dict:
    """Apply "other" comments from surname-check cards that the strict rule
    (one word) skipped: surname -> surname_canon, given name and father ->
    mention_fix, "not a person" -> mention_fix.drop_it. Already decided things
    are left alone. Only human comments: machine reviewers ('cloud:…') and
    curated batch decisions ('curated:…') are skipped."""
    _ensure_mention_surname(conn)
    known = {given_key(g) for (g,) in conn.execute(
        "SELECT DISTINCT given FROM mention_name WHERE given <> ''")} - {None}
    cnt = Counter(c for (c,) in conn.execute("SELECT canonical FROM surname_canon"))
    families = [f for f, k in cnt.items() if k >= 3]
    st = Counter()
    for target, note, reviewer in conn.execute(
            "SELECT t.target, d.note, d.reviewer FROM review_task t JOIN review_decision d"
            "  ON d.id = (SELECT max(x.id) FROM review_decision x WHERE x.task_id = t.id)"
            " WHERE t.kind = 'surname-check' AND d.unsure = 0"
            "   AND json_extract(d.verdict, '$.surname') = '__other__'"
            "   AND d.reviewer NOT LIKE 'cloud:%' AND d.reviewer NOT LIKE 'curated:%'").fetchall():
        r = parse_owner_note(note, known, families)
        if not r:
            st["unparsed"] += 1
            continue
        mids = ([int(target[1:])] if target.startswith("m") else
                [m for (m,) in conn.execute("SELECT mention_id FROM mention_name WHERE surname = ?",
                                            (target,))])
        if r.get("not_person"):
            for m in mids:
                conn.execute("INSERT OR REPLACE INTO mention_fix (mention_id, drop_it, note, reviewer)"
                             " VALUES (?, 1, ?, ?)", (m, note[:300], reviewer))
            st["not_person"] += 1
            continue
        if not r.get("surname") and r.get("given") and r.get("father"):
            # "Given son of Father" without a surname: a known person with that
            # given name and father.
            sur = {x for (x,) in conn.execute(
                "SELECT surname FROM person WHERE given = ? AND father_given = ? AND n_mentions >= 5",
                (given_key(r["given"]), r["father"])) if x}
            if len(sur) == 1:
                r["surname"] = sur.pop()
        if r.get("surname") and not target.startswith("m"):
            conn.execute("INSERT OR REPLACE INTO surname_canon (variant, canonical, reviewer)"
                         " VALUES (?,?,?)", (target, r["surname"], reviewer))
            st["surname"] += 1
        if r.get("given") or r.get("father") or (target.startswith("m") and r.get("surname")):
            for m in mids:
                old = conn.execute("SELECT given, surname, father_given FROM mention_fix"
                                   " WHERE mention_id = ?", (m,)).fetchone() or (None, None, None)
                conn.execute(
                    "INSERT OR REPLACE INTO mention_fix (mention_id, given, surname, father_given,"
                    " note, reviewer) VALUES (?,?,?,?,?,?)",
                    (m, r.get("given") or old[0],
                     (r.get("surname") if target.startswith("m") else None) or old[1],
                     r.get("father") or old[2], note[:300], reviewer))
            st["given/father"] += 1
    conn.commit()
    return dict(st)


# -------------------------------- rules derived from how reviewers decide cards

OFFICIAL_ROLES = {"official", "notary", "priest"}
RECEIPT_ROLES = {"payer", "addressee", "owner"}
# Document types that are receipts/tax books (see facts/persons doc_type).
RECEIPT_DOC_TYPES = {"receipt", "tax-book"}


def _receipt_payers() -> dict[str, str]:
    """[identity] receipt_payers: given name -> surname. In a household archive
    the receipts and tax books usually belong to a few households, and a payer
    written with a given name only is always the same family's member. Empty by
    default: no such rule."""
    out = {}
    for g, s in (cfg("identity", "receipt_payers", {}) or {}).items():
        k = given_key(str(g))
        if k and s:
            out[k] = str(s)
    return out


def close_by_rules(conn: sqlite3.Connection) -> dict:
    """Close open surname-check cards that reviewers always decide the same way:
    - officials' signatures (official / notary / priest) — nobody can read them
      and they do not go into the tree: the card is closed without changing the
      surname;
    - payers on receipts written with a given name only -> the family from
      [identity] receipt_payers (if configured).
    The reviewer is 'rule:…' — visibly a rule, a person can override it."""
    payers = _receipt_payers()
    folders = set(cfg("identity", "receipt_folders", []) or [])
    st = Counter()
    for tid, target in conn.execute(
            "SELECT id, target FROM review_task WHERE kind = 'surname-check' AND state = 'open'"
            " AND target NOT LIKE 'm%'").fetchall():
        ms = conn.execute(
            "SELECT pm.role, n.given, d.folder, pm.doc_type FROM mention_name n"
            " JOIN person_mention pm ON pm.id = n.mention_id JOIN sheet s ON s.id = pm.sheet_id"
            " JOIN document d ON d.id = s.document_id WHERE n.surname = ?", (target,)).fetchall()
        if not ms:
            continue
        verdict = reviewer = None
        if all(m[0] in OFFICIAL_ROLES for m in ms):
            verdict, reviewer, note = {"surname": "__official__"}, "rule:official", \
                "Official's signature — not part of the tree (illegible, rarely useful)."
        elif payers:
            def on_receipt(m):
                return m[0] in RECEIPT_ROLES and (m[3] in RECEIPT_DOC_TYPES or m[2] in folders)
            fams = {payers.get(given_key(m[1]) or "") for m in ms if on_receipt(m)}
            if len(fams) == 1 and None not in fams and all(on_receipt(m) for m in ms):
                fam = fams.pop()
                verdict, reviewer, note = {"surname": fam}, "rule:receipt-payer", \
                    f"Payer on receipts ({ms[0][1]}) — family {fam} ([identity] receipt_payers)."
                conn.execute("INSERT OR REPLACE INTO surname_canon (variant, canonical, reviewer)"
                             " VALUES (?,?,?)", (target, fam, reviewer))
        if verdict:
            conn.execute(
                "INSERT INTO review_decision (task_id, reviewer, verdict, unsure, note, decided_at)"
                " VALUES (?,?,?,0,?,strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
                (tid, reviewer, json.dumps(verdict, ensure_ascii=False), note))
            conn.execute("UPDATE review_task SET state = 'done' WHERE id = ?", (tid,))
            st[reviewer] += 1
    conn.commit()
    return dict(st)


# ---------------------------------------- "the same or a namesake?" for persons in the tree

def _relatives(conn, person_id: int) -> dict:
    out = {"spouse": Counter(), "children": Counter(), "parents": Counter()}
    for a, rel, b in conn.execute(
            "SELECT la.person_id, r.rel, lb.person_id FROM mention_rel r"
            " JOIN person_link la ON la.mention_id = r.mention_id"
            " JOIN person_link lb ON lb.mention_id = r.target_id"
            " WHERE la.person_id = ? OR lb.person_id = ?", (person_id, person_id)):
        if a == b:
            continue
        other = b if a == person_id else a
        g = conn.execute("SELECT given FROM person WHERE id = ?", (other,)).fetchone()[0]
        if not g:
            continue
        if rel in ("wife", "husband", "widow_of", "widower_of"):
            out["spouse"][g.capitalize()] += 1
        elif (rel in ("son", "daughter", "child")) == (a == person_id):
            out["parents"][g.capitalize()] += 1
        else:
            out["children"][g.capitalize()] += 1
    return {k: ", ".join(x for x, _ in v.most_common(4)) or "—" for k, v in out.items()}


def _in_tree(conn: sqlite3.Connection) -> list[int]:
    """Persons with a family link to another person: those gedcom.export starts from."""
    from .gedcom import CHILD_RELS, PARENT_RELS, SPOUSE_RELS
    family = sorted(PARENT_RELS | CHILD_RELS | SPOUSE_RELS)
    return sorted({p for pair in conn.execute(
        "SELECT la.person_id, lb.person_id FROM mention_rel r"
        "  JOIN person_link la ON la.mention_id = r.mention_id"
        "  JOIN person_link lb ON lb.mention_id = r.target_id"
        f" WHERE la.person_id <> lb.person_id AND r.rel IN ({','.join('?' * len(family))})",
        family) for p in pair})


def _asked_pairs(conn: sqlite3.Connection) -> set[frozenset[int]]:
    """Pairs of persons that a card already asks about or people already decided about.

    Both are kept by mention, because person numbers change with every run."""
    from .decisions import mention_cards
    person = dict(conn.execute("SELECT mention_id, person_id FROM person_link"))
    groups = [c.mentions for c in mention_cards(conn)]
    groups += [tuple(r) for r in conn.execute("SELECT mention_a, mention_b FROM identity_override")]
    return {frozenset(pair) for g in groups
            for pair in combinations({person[m] for m in g if m in person}, 2)}


def build_namesake_cards(conn: sqlite3.Connection, min_mentions: int = 2) -> int:
    """Pairs of persons in the tree with the same given name and surname that
    the machine did not merge (different fathers, too few features): "Jan
    Nowak, son of Paweł (30)" vs "son of Piotr (19, b. 1887)". A reviewer
    decides; the answer goes to identity_override, as with same-person.
    Pairs the machine would never merge anyway (birth years more than 5 apart,
    "deceased" before the other acts) are not asked, and no pair is asked twice."""
    from .htr.gt import block_image
    from .db import DATA
    P = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM person")}
    groups: dict[tuple, list[int]] = {}
    for pid in _in_tree(conn):
        p = P.get(pid)
        if p and p["given"] and p["surname"] and p["n_mentions"] >= min_mentions:
            groups.setdefault((p["given"], p["surname"]), []).append(pid)

    def life(pid):
        dead = [y for (y,) in conn.execute(
            "SELECT d.year_hint FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
            " JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
            " WHERE l.person_id = ? AND pm.role = 'deceased' AND d.year_hint IS NOT NULL", (pid,))]
        acts = [y for (y, r) in conn.execute(
            "SELECT d.year_hint, pm.role FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
            " JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id"
            " WHERE l.person_id = ? AND d.year_hint IS NOT NULL", (pid,)) if r in ACTS_ROLES]
        return min(dead, default=None), max(acts, default=None)

    def best_mention(pid):
        """A mention that names the father (the reviewer decides by it), otherwise any with a line."""
        r = conn.execute(
            "SELECT pm.id, pm.line_id FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id"
            " WHERE l.person_id = ? AND pm.line_id IS NOT NULL ORDER BY EXISTS(SELECT 1 FROM mention_rel r"
            " WHERE r.mention_id = pm.id AND r.rel IN ('son','daughter','child')) DESC, pm.id LIMIT 2",
            (pid,)).fetchall()
        return r

    def card_imgs(pid):
        ms = best_mention(pid)
        try:
            return ms, [str(block_image(conn, [m[1]]).relative_to(DATA)) for m in ms]
        except Exception:
            return ms, []

    def caption(m, tag):
        return f"{tag}: “{conn.execute('SELECT name FROM person_mention WHERE id = ?', (m[0],)).fetchone()[0]}”"

    asked = _asked_pairs(conn)

    def to_ask(a, b):
        if frozenset((a, b)) in asked:
            return False
        ba, bb = P[a]["birth_year"], P[b]["birth_year"]
        if ba and bb and abs(ba - bb) > 5:
            return False
        (da, ta), (db, tb) = life(a), life(b)
        return not ((da and tb and da < tb) or (db and ta and db < ta))

    def describe(pid):
        X, R = _person_summary(conn, pid), _relatives(conn, pid)
        return X, R, (f"child of {X['father']}" if X["father"] != "—" else "father unknown") + \
            (f", b. {X['birth']}" if X["birth"] != "—" else "") + f", {X['n']} mentions, {X['years']}"

    created = 0
    for (g, s), ids in groups.items():
        if len(ids) < 2:
            continue
        ids.sort(key=lambda i: -P[i]["n_mentions"])
        name = f"{g.capitalize()} {s}"
        # Anchors are "big" persons (>= 10 mentions, or the biggest); the rest are "who is this?".
        anchors = [i for i in ids if P[i]["n_mentions"] >= 10] or ids[:1]
        others = [i for i in ids if i not in anchors]
        for i, a in enumerate(anchors):          # two big ones: the same or namesakes
            for b in anchors[i + 1:]:
                if not to_ask(a, b):
                    continue
                (ma, ia), (mb, ib) = card_imgs(a), card_imgs(b)
                if not ia or not ib:
                    continue
                (A, RA, da), (B, RB, db) = describe(a), describe(b)
                payload = {
                    "question": f"{name}: the same person or a namesake?",
                    "document": f"A: {da}  ↔  B: {db}", "folder": "persons",
                    "images": ia + ib,
                    "captions": [caption(m, "A") for m in ma] + [caption(m, "B") for m in mb],
                    "metrics": {"A — father": A["father"], "A — born": A["birth"],
                                "A — spouse": RA["spouse"], "A — children": RA["children"],
                                "A — years / mentions": f"{A['years']} / {A['n']}",
                                "B — father": B["father"], "B — born": B["birth"],
                                "B — spouse": RB["spouse"], "B — children": RB["children"],
                                "B — years / mentions": f"{B['years']} / {B['n']}"},
                    "hint": (f"The tree has two “{name}” with different fathers. The father's "
                             "name can be misread too. If you know who this is, write it in "
                             "the comment."),
                    "options": [{"value": "same", "label": "The same person"},
                                {"value": "diff", "label": "Different people (namesakes)"}],
                    "mentions": [ma[0][0], mb[0][0]],
                }
                cur = conn.execute("INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                                   " VALUES ('same-person', ?, ?, 75)",
                                   ("{}-{}".format(*sorted(payload["mentions"])),
                                    json.dumps(payload, ensure_ascii=False)))
                created += cur.rowcount
        for o in others:                         # a small one: which of the big ones
            cands = [a for a in anchors if to_ask(o, a)]
            if not cands:
                continue
            mo, io = card_imgs(o)
            if not io:
                continue
            Xo, Ro, do = describe(o)
            opts, anchor_mentions = [], {}
            for a in cands:
                ma = best_mention(a)
                if not ma:
                    continue
                anchor_mentions[str(a)] = ma[0][0]
                opts.append({"value": f"a{a}", "label": f"The same as {name}: {describe(a)[2]}"})
            if not opts:
                continue
            opts.append({"value": "sep", "label": "A separate person (namesake)"})
            payload = {
                "question": f"Who is this — “{name}”?",
                "document": do, "folder": "persons", "images": io,
                "captions": [caption(m, "this mention") for m in mo],
                "metrics": {"father": Xo["father"], "born": Xo["birth"],
                            "spouse": Ro["spouse"], "children": Ro["children"],
                            "parents per document": Ro["parents"],
                            "years / mentions": f"{Xo['years']} / {Xo['n']}"},
                "hint": (f"The machine could not decide which “{name}” this mention belongs to. "
                         "Look at the line: the father's, spouse's or children's names, the "
                         "document year."),
                "options": opts, "mention": mo[0][0], "anchors": anchor_mentions,
            }
            cur = conn.execute("INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
                               " VALUES ('which-person', ?, ?, 62)",
                               (f"m{mo[0][0]}", json.dumps(payload, ensure_ascii=False)))
            created += cur.rowcount
    conn.commit()
    return created


def apply_which_person(conn: sqlite3.Connection, task_id: int | None = None) -> int:
    """"Who is this?": an anchor chosen -> the same person (identity_override
    same=1); "separate" -> different from every anchor (same=0)."""
    rows = conn.execute(
        "SELECT t.payload, d.verdict, d.reviewer FROM review_task t"
        "  JOIN review_decision d ON d.id = (SELECT x.id FROM review_decision x"
        "       WHERE x.task_id = t.id ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)"
        " WHERE t.kind = 'which-person' AND d.unsure = 0"
        + (" AND t.id = ?" if task_id is not None else ""),
        (task_id,) if task_id is not None else ()).fetchall()
    n = 0
    for payload, verdict, reviewer in rows:
        p, v = json.loads(payload), json.loads(verdict)
        m = p["mention"]
        pairs = []
        if isinstance(v, str) and v.startswith("a") and v[1:] in p["anchors"]:
            pairs = [(m, p["anchors"][v[1:]], 1)]
        elif v == "sep":
            pairs = [(m, x, 0) for x in p["anchors"].values()]
        n += sum(_override(conn, a, b, same, reviewer) for a, b, same in pairs) > 0
    conn.commit()
    return n
