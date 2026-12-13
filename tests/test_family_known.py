"""People and links known from family testimony (`metrikon known`) and their
place in the GEDCOM export.

Runs on a tiny archive of fictitious people (no real person, no network).
Works under pytest and as a script.
"""
import argparse
import atexit
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-known-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon import config, db, family_known, gedcom, places

DOC = "parish/1890"
SHEET = f"{DOC}/000"
# Fictitious people: (id, given key, surname, sex, mentions)
PEOPLE = [(1, "jan", "Nowak", "m", 2), (2, "anna", "Nowak", "f", 1), (3, "józef", "Nowak", "m", 1),
          (4, "piotr", "Kowal", "m", 1), (5, "maria", "Kowal", "f", 1)]
# Mentions: (id, name, role, person)
MENTIONS = [(1, "Jan Nowak", "father", 1), (2, "Anna", "mother", 2), (3, "Józef", "child", 3),
            (4, "Piotr Kowal", "witness", 4), (5, "Maria Kowal", "witness", 5),
            (6, "Jan Nowak", "witness", 1)]
RELS = [(2, "wife", 1), (3, "son", 1), (3, "son", 2)]


def _archive(path: Path):
    c = db.init(path)
    c.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint, n_pdf_pages,"
              " sha256, bytes) VALUES (?,?,?,?,1890,1,?,1)",
              (DOC, "Parish", "births-1890.pdf", "births-1890.pdf", "0" * 64))
    c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?,?,0)", (SHEET, DOC))
    for pid, given, surname, sex, n in PEOPLE:
        c.execute("INSERT INTO person (id, given, surname, sex, n_mentions, first_year,"
                  " last_year) VALUES (?,?,?,?,?,1890,1890)", (pid, given, surname, sex, n))
    for mid, name, role, pid in MENTIONS:
        c.execute("INSERT INTO person_mention (id, sheet_id, doc_type, local_id, name, role,"
                  " grounded, model) VALUES (?,?,'birth',?,?,?,1.0,'test')",
                  (mid, SHEET, mid, name, role))
        c.execute("INSERT INTO person_link (mention_id, person_id, how) VALUES (?,?,'human')",
                  (mid, pid))
    c.executemany("INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (?,?,?)", RELS)
    c.commit()
    return c


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    s = config._merge(getattr(config, "DEFAULTS", {}),
                      {"places": {"geocode": False}, "gedcom": {"unlinked_min_mentions": 0}})
    monkeypatch.setattr(config, "settings", lambda: s)
    monkeypatch.setattr(places, "gazetteer", list)
    return _archive(tmp_path / "archive.db")


def _export(conn, path: Path) -> str:
    gedcom.export(conn, out=path, media=False)
    text = path.read_text(encoding="utf-8")
    return re.sub(r"(?m)^1 DATE .*\n", "", text, count=1)    # the export date of the header


def _records(text: str) -> dict[str, str]:
    """{xref: record text} of a GEDCOM file."""
    out = {}
    for block in re.split(r"(?m)^(?=0 )", text):
        m = re.match(r"0 (@[^@]+@) ", block)
        if m:
            out[m.group(1)] = block
    return out


def test_no_tables_and_empty_tables_change_nothing(conn, tmp_path):
    before = _export(conn, tmp_path / "a.ged")
    assert "SKNOWN" not in before
    family_known.ensure_schema(conn)
    assert family_known.load(conn) == ([], [])
    after = _export(conn, tmp_path / "b.ged")
    assert after == before


def test_load_is_read_only_without_tables(conn):
    assert family_known.load(conn) == ([], [])
    assert family_known.spouses(conn) == []
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not have & set(family_known.TABLES)


def test_known_people_in_the_tree(conn, tmp_path):
    stefan = family_known.add(conn, "Stefan", "Nowak", "m", birth="ABT 1920",
                              note="Remembered by the family as Józef's son.")
    helena = family_known.add(conn, "Helena", "Nowak", "f", aka=[("Helena", "Mazur")])
    family_known.link(conn, stefan, "child", anchors=[3])          # Stefan IS child OF Józef
    family_known.link(conn, helena, "spouse", target_known=stefan)
    family_known.link(conn, helena, "spouse", target_known=stefan)  # a repeat is ignored
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM known_link").fetchone()[0] == 2
    text = _export(conn, tmp_path / "k.ged")
    rec = _records(text)
    s_id = f"@I{family_known.gid(stefan)}@"
    h_id = f"@I{family_known.gid(helena)}@"
    assert s_id in rec and h_id in rec
    s = rec[s_id]
    assert "1 NAME Stefan /Nowak/" in s
    assert "1 SOUR @SKNOWN@" in s and "2 PAGE Family testimony" in s
    assert "2 DATE ABT 1920" in s
    assert "Known from family testimony" in s
    assert "1 NAME Helena /Mazur/" in rec[h_id] and "2 TYPE aka" in rec[h_id]
    src = rec["@SKNOWN@"]
    assert "1 TITL Family testimony" in src
    fams = [b for x, b in rec.items() if b.startswith(f"0 {x} FAM")]
    # Józef's family has Stefan as a child; Stefan and Helena make a family.
    assert any("1 HUSB @I3@" in f and f"1 CHIL {s_id}" in f for f in fams)
    assert any(f"1 HUSB {s_id}" in f and f"1 WIFE {h_id}" in f for f in fams)
    # Documented persons keep their documentary sources.
    assert "1 SOUR @S" in rec["@I1@"]


def test_known_spouses_join_documented_persons(conn, tmp_path):
    def couple(text):
        return [b for x, b in _records(text).items() if b.startswith(f"0 {x} FAM")
                and "@I4@" in b and "@I5@" in b]
    assert not couple(_export(conn, tmp_path / "a.ged"))
    family_known.add_spouses(conn, [4], [5])
    conn.commit()
    assert family_known.spouses(conn) == [(4, 5)]
    assert couple(_export(conn, tmp_path / "b.ged"))


def test_unlinked_anchor_is_skipped(conn):
    k = family_known.add(conn, "Ewa", "Nowak", "f")
    family_known.link(conn, k, "parent", anchors=[999])             # no such mention
    _people, links = family_known.load(conn)
    assert links == [(k, "parent", None)]


def test_bad_input_is_rejected(conn):
    k = family_known.add(conn, "Ewa", "Nowak")
    assert family_known.add(conn, "Ewa", "Nowak") == k               # same person, same id
    with pytest.raises(ValueError):
        family_known.add(conn, "Ewa", "Nowak", sex="x")
    with pytest.raises(ValueError):
        family_known.link(conn, k, "cousin", anchors=[1])
    with pytest.raises(ValueError):
        family_known.link(conn, k, "child")                          # no target


def test_cli(conn, monkeypatch, capsys):
    monkeypatch.setattr(db, "init", lambda *a, **k: conn)
    p = argparse.ArgumentParser()
    family_known.add_arguments(p)

    def run(*argv):
        return family_known.cmd_known(p.parse_args(list(argv)))
    assert run("add", "Stefan", "Nowak", "--sex", "m", "--birth", "1920",
               "--aka", "Stefan Mazur") == 0
    k = conn.execute("SELECT id FROM known_person").fetchone()[0]
    assert run("link", str(k), "child", "--mentions", "3") == 0
    assert run("list") == 0
    out = capsys.readouterr().out
    assert "Stefan Nowak" in out
    assert run("remove", str(k)) == 0
    assert conn.execute("SELECT COUNT(*) FROM known_link").fetchone()[0] == 0   # cascade


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
