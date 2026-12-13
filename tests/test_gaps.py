"""`metrikon gaps`: the archive research plan from the gaps in the genealogy.

Runs on a tiny archive of fictitious people (no real person, no network, no
models). Works under pytest and as a script.
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-gaps-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon import config, db, gaps

# Fictitious documents: (id, year, doc_type)
DOCS = [("land/1878", 1878, "land-register"), ("contract/1880", 1880, "contract"),
        ("inheritance/1902", 1902, "inheritance"), ("receipts/1905", 1905, "receipt"),
        ("court/1906", 1906, "court"), ("letters/1910", 1910, "letter")]
# Fictitious people: (id, given key, surname, birth year, mentions)
PEOPLE = [(1, "jan", "Nowak", None, 5), (2, "tomasz", "Nowak", None, 2),
          (3, "józef", "Nowak", 1875, 2), (4, "piotr", "Kowal", None, 1),
          (5, "jan", "Nowak", 1905, 1)]
# Mentions: (id, document, name, role, person)
MENTIONS = [
    (1, "land/1878", "Jan Nowak", "owner", 1),
    (2, "contract/1880", "Jan Nowak", "seller", 1),
    (3, "contract/1880", "Piotr Kowal", "buyer", 4),
    (4, "inheritance/1902", "late Jan Nowak", "deceased", 1),
    (5, "inheritance/1902", "Józef Nowak", "heir", 3),
    (6, "inheritance/1902", "late Tomasz Nowak", "deceased", 2),
    # A dead man's name kept in a tax book: NOT a contradiction.
    (7, "receipts/1905", "Jan Nowak", "payer", 1),
    # A dead man who sells land four years after his death: a contradiction.
    (8, "court/1906", "Tomasz Nowak", "seller", 2),
    (9, "letters/1910", "Józef Nowak", "sender", 3),
    (10, "letters/1910", "Jaś Nowak", "child", 5),
]
RELS = [(5, "son", 4), (6, "son", 4), (10, "son", 9)]   # the mention IS <rel> OF the target


def _archive(path: Path):
    c = db.init(path)
    for i, (d, y, _t) in enumerate(DOCS):
        c.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint,"
                  " n_pdf_pages, sha256, bytes) VALUES (?,?,?,?,?,1,?,1)",
                  (d, d.split("/")[0], f"{d.replace('/', '-')}.pdf", d, y, f"{i:064d}"))
        c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?,?,0)", (f"{d}/000", d))
    for pid, given, surname, birth, n in PEOPLE:
        c.execute("INSERT INTO person (id, given, surname, sex, n_mentions, birth_year)"
                  " VALUES (?,?,?,'m',?,?)", (pid, given, surname, n, birth))
    types = {d: t for d, _y, t in DOCS}
    for mid, d, name, role, pid in MENTIONS:
        c.execute("INSERT INTO person_mention (id, sheet_id, doc_type, local_id, name, role,"
                  " grounded, model) VALUES (?,?,?,?,?,?,1.0,'test')",
                  (mid, f"{d}/000", types[d], mid, name, role))
        c.execute("INSERT INTO person_link (mention_id, person_id, how) VALUES (?,?,'human')",
                  (mid, pid))
    c.executemany("INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (?,?,?)", RELS)
    c.execute("INSERT INTO mention_attr (mention_id, kind, value, grounded)"
              " VALUES (1, 'house_no', 'No. 12', 1.0)")
    c.commit()
    return c


@pytest.fixture()
def conf(monkeypatch):
    """Configuration overrides on top of the built-in defaults (no user file)."""
    def use(**sections):
        s = config._merge(getattr(config, "DEFAULTS", {}), sections)
        monkeypatch.setattr(config, "settings", lambda: s)
    use()
    return use


@pytest.fixture()
def conn(tmp_path, conf):
    return _archive(tmp_path / "archive.db")


def _row(st, person_id):
    return next(r for r in st["rows"] if r["person_id"] == person_id)


def _todo(row, kind):
    return next((x for x in row["todo"] if x["kind"] == kind), None)


def test_payer_after_death_is_no_conflict_but_seller_is(conn, tmp_path):
    st = gaps.plan(conn, out=tmp_path / "plan.md", root=1, lang="en")
    assert st["conflicts"] == 1
    assert "Tomasz Nowak" in st["conflict_list"][0]
    assert "Jan Nowak" not in st["conflict_list"][0]
    text = (tmp_path / "plan.md").read_text(encoding="utf-8")
    assert "Tomasz Nowak" in text.split("## ")[1]           # the "check first" section


def test_death_range_ignores_weak_roles_after_death(conn, tmp_path):
    st = gaps.plan(conn, out=tmp_path / "plan.md", root=1, lang="en")
    death = _todo(_row(st, 1), "death")
    # Alive (seller) in 1880, "deceased" in 1902; the payer of 1905 does not
    # push the range past the death.
    assert (death["from"], death["to"]) == (1880, 1902)
    birth = _todo(_row(st, 1), "birth")
    # First seen in 1878 (an adult then, at most MAX_AGE old); his son Józef
    # was born in 1875, so the father was born PARENT_MIN_AGE years before that.
    assert (birth["from"], birth["to"]) == (1878 - gaps.MAX_AGE, 1875 - gaps.PARENT_MIN_AGE)
    assert _todo(_row(st, 1), "property") is not None    # house no. 12 -> cadastre
    # A contradictory person gets no misleading range.
    assert "contradict" in _todo(_row(st, 2), "death")["text"]


def test_birth_known_and_parent_bound(conn, tmp_path):
    st = gaps.plan(conn, out=tmp_path / "plan.md", root=1, lang="en")
    jozef = _row(st, 3)
    assert _todo(jozef, "birth") is None                  # b. 1875 is known
    assert _todo(jozef, "marriage") is not None           # has a child, no marriage date
    # His son was born in 1905: the marriage is looked for before that.
    assert _todo(jozef, "marriage")["to"] == 1905


def test_max_steps_and_unrelated_people(conn, tmp_path):
    near = gaps.plan(conn, out=tmp_path / "a.md", root=1, depth=1, lang="en")
    far = gaps.plan(conn, out=tmp_path / "b.md", root=1, depth=2, lang="en")
    assert {r["person_id"] for r in near["rows"]} == {1, 2, 3}
    assert {r["person_id"] for r in far["rows"]} == {1, 2, 3, 5}
    assert 4 not in {r["person_id"] for r in far["rows"]}   # the buyer is no relative
    assert _row(far, 5)["distance"] == 2


def test_archives_by_kind_and_years():
    arch = gaps.archives([
        {"name": "Parish registers", "covers": ["birth", "death", "marriage"],
         "years": "1784-1900"},
        {"name": "Civil registers", "covers": "birth,death,marriage", "years": [1901, 1950]},
        {"name": "Cadastre", "covers": ["property"]},
        "Regional archive",                                   # covers anything, any year
    ])
    from metrikon.books import labels
    t = labels.table("en")
    hit = gaps.where("birth", 1820, 1860, arch, t)
    assert "Parish registers" in hit and "Civil registers" not in hit
    assert "Cadastre" not in hit and "Regional archive" in hit
    hit = gaps.where("death", 1895, 1910, arch, t)
    assert "Parish registers" in hit and "Civil registers" in hit
    assert "Cadastre" in gaps.where("property", None, None, arch, t)
    assert gaps.where("birth", 1500, 1600, arch[:3], t) == t["no_archive"]
    assert gaps._years("–1939") == (None, 1939)
    assert gaps._years(1850) == (1850, 1850)


def test_archives_default_empty(conf):
    assert gaps.archives() == []


def test_root_from_config(conn, conf):
    conf(gedcom={"home_person": "Józef Nowak 1875"})
    assert gaps.resolve_root(conn) == 3
    conf(gaps={"root": "Jan Nowak"})                         # most mentioned namesake
    assert gaps.resolve_root(conn) == 1
    conf(archive={"focus_surnames": ["Kowal"]})
    assert gaps.resolve_root(conn) == 4
    conf()
    assert gaps.resolve_root(conn) is None


def test_no_root_is_a_clear_error(conn, tmp_path):
    with pytest.raises(LookupError, match="root"):
        gaps.plan(conn, out=tmp_path / "plan.md", lang="en")


def test_plan_in_ukrainian(conn, tmp_path):
    st = gaps.plan(conn, out=tmp_path / "plan.md", root=1, lang="uk")
    text = (tmp_path / "plan.md").read_text(encoding="utf-8")
    assert st["persons"] >= 3
    assert "План архівного пошуку" in text


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
