"""Documentary books (metrikon.books): dossiers, the life-story cache, the
person-book manifest, labels, and the clear failures without a language model
or Typst.

Hermetic: fictitious people only, a fake language-model client, no network,
no Typst, no Graphviz (the PDF step is replaced where a book is built). Works
under pytest and as a script.
"""
import argparse
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-books-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from metrikon import config, db, gedcom, places
from metrikon.books import (
    biography,
    directory,
    labels,
    lineage_books,
    person_books,
    render,
)

# Fictitious documents: (id, year, doc_type)
DOCS = [("land/1878", 1878, "land-register"), ("contract/1880", 1880, "contract"),
        ("court/1885", 1885, "court"), ("inheritance/1902", 1902, "inheritance"),
        ("receipts/1905", 1905, "receipt"), ("letters/1910", 1910, "letter")]
# Fictitious people: (id, given key, surname, sex, father, mentions, first, last, birth)
PEOPLE = [(1, "jan", "Nowak", "m", None, 5, 1878, 1905, None),
          (2, "anna", "Nowak", "f", None, 1, 1880, 1880, None),
          (3, "józef", "Nowak", "m", "jan", 2, 1902, 1910, 1875),
          (4, "jan", "Nowak", "m", "józef", 1, 1910, 1910, None)]      # a namesake grandson
# Mentions: (id, document, name, role, person)
MENTIONS = [(1, "land/1878", "Jan Nowak", "owner", 1),
            (2, "contract/1880", "Jan Nowak", "seller", 1),
            (3, "contract/1880", "Anna Nowakowa", "spouse", 2),
            (4, "court/1885", "Jan Nowak", "plaintiff", 1),
            (5, "inheritance/1902", "late Jan Nowak", "deceased", 1),
            (6, "inheritance/1902", "Józef Nowak", "heir", 3),
            (7, "receipts/1905", "Jan Nowak", "payer", 1),
            (8, "letters/1910", "Józef Nowak", "sender", 3),
            (9, "letters/1910", "Jaś Nowak", "child", 4)]
RELS = [(3, "wife", 2), (6, "son", 5), (9, "son", 8)]


def _archive(path: Path):
    c = db.init(path)
    types = {}
    for i, (d, y, kind) in enumerate(DOCS):
        types[d] = kind
        c.execute("INSERT INTO document (id, folder, filename, zip_member, year_hint,"
                  " n_pdf_pages, sha256, bytes) VALUES (?,?,?,?,?,1,?,1)",
                  (d, d.split("/")[0].capitalize(), f"{d.replace('/', '-')}.pdf", d, y,
                   f"{i:064d}"))
        c.execute("INSERT INTO sheet (id, document_id, ordinal) VALUES (?,?,0)", (f"{d}/000", d))
        c.execute("INSERT INTO sheet_translation (sheet_id, text, status, src_hash, model)"
                  " VALUES (?,?,'ok','h','test')",
                  (f"{d}/000", f"Fictitious translation of the {kind} of {y}."))
    for p in PEOPLE:
        c.execute("INSERT INTO person (id, given, surname, sex, father_given, n_mentions,"
                  " first_year, last_year, birth_year) VALUES (?,?,?,?,?,?,?,?,?)", p)
    for mid, d, name, role, pid in MENTIONS:
        line = f"{d}/000/l{mid:03d}"
        c.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
                  " VALUES (?,?,?,'[]','[]','test')", (line, f"{d}/000", mid))
        c.execute("INSERT INTO line_text (line_id, text, engine, routed_by)"
                  " VALUES (?,?,'test','kind')", (line, f"... {name} ({role}) ..."))
        c.execute("INSERT INTO person_mention (id, sheet_id, doc_type, local_id, name, role,"
                  " line_id, grounded, model) VALUES (?,?,?,?,?,?,?,1.0,'test')",
                  (mid, f"{d}/000", types[d], mid, name, role, line))
        c.execute("INSERT INTO person_link (mention_id, person_id, how) VALUES (?,?,'human')",
                  (mid, pid))
    c.executemany("INSERT INTO mention_rel (mention_id, rel, target_id) VALUES (?,?,?)", RELS)
    c.commit()
    return c


class FakeCloud:
    """Stands in for metrikon.cloud: records prompts, answers with fixed JSON."""

    class BudgetExceeded(RuntimeError):
        pass

    def __init__(self, fail_after: int | None = None):
        self.prompts: list[str] = []
        self.fail_after = fail_after

    def enabled(self):
        return True

    def text_model(self):
        return "fake-model"

    def generate_structured(self, prompt, model_name=None, schema=None, max_out=8192, image=None):
        if self.fail_after is not None and len(self.prompts) >= self.fail_after:
            raise self.BudgetExceeded("ceiling reached")
        self.prompts.append(prompt)
        return json.dumps({"sections": [
            {"title": "Origins", "paragraphs": ["The documents are silent about his birth."]},
            {"title": "Land", "paragraphs": ["In 1880 a plot changed hands (contract, 1880)."]}]})


@pytest.fixture()
def conf(monkeypatch):
    """Configuration overrides on top of the built-in defaults (no user file)."""
    monkeypatch.delenv("METRIKON_CLOUD_BASE_URL", raising=False)

    def use(**sections):
        base = {"places": {"geocode": False}, "archive": {"name": "Example Parish Archive"}}
        s = config._merge(config._merge(getattr(config, "DEFAULTS", {}), base), sections)
        monkeypatch.setattr(config, "settings", lambda: s)
    use()
    monkeypatch.setattr(places, "gazetteer", list)
    return use


@pytest.fixture()
def world(tmp_path, conf):
    """(connection, GEDCOM path, output folder, persons by name)."""
    conn = _archive(tmp_path / "archive.db")
    ged = tmp_path / "archive.ged"
    gedcom.export(conn, out=ged, media=False)
    out = tmp_path / "books"
    mini = directory.load(ged, out, "en")
    return conn, ged, out, mini


def _person(mini, pid):
    return next(p for p in mini["persons"] if p["id"] == f"I{pid}")


def test_default_outputs_are_private_data(conf):
    """Books, caches and plans go under data/ (git-ignored), never into the code."""
    from metrikon import gaps, gramps_extras
    code = Path(directory.__file__).resolve().parents[1]
    for p in (directory.OUT, person_books.OUT, gaps.DEFAULT_OUT, gramps_extras.OUT):
        assert Path(p).resolve().is_relative_to(Path(config.DATA).resolve())
        assert not Path(p).resolve().is_relative_to(code)


def test_dossier_document_years_and_short_name(world):
    conn, _ged, _out, mini = world
    by_id = {p["id"]: p for p in mini["persons"]}
    jan = _person(mini, 1)
    assert "(" in jan["name"]                       # the tree tells the namesakes apart
    d, used = biography.dossier(conn, jan, by_id)
    lines = d.splitlines()
    assert lines[0] == "PERSON: Jan Nowak"          # ... the model gets the plain name
    assert "Years of the documents that name this person (NOT years of life): 1878–1905" in d
    assert any(x.startswith("Life years:") and "1902" in x for x in lines)
    assert "Fictitious translation of the contract of 1880." in d
    assert {u["title"] for u in used} >= {"contract-1880"}
    assert "Józef Nowak" in d                       # the family circle


def test_life_stories_are_cached_by_dossier(world):
    conn, _ged, _out, mini = world
    by_id = {p["id"]: p for p in mini["persons"]}
    people = [_person(mini, 1), _person(mini, 3)]
    fake = FakeCloud()
    got = biography.write(conn, people, by_id, progress=lambda *_: None, client=fake, lang="en")
    assert len(fake.prompts) == 2 and set(got) == {"I1", "I3"}
    assert "Write in English" in fake.prompts[0]
    assert "## Origins" in got["I1"][0]
    biography.write(conn, people, by_id, progress=lambda *_: None, client=fake, lang="en")
    assert len(fake.prompts) == 2                   # nothing changed: from the cache
    # A new fact about Józef changes his dossier only.
    conn.execute("INSERT INTO mention_attr (mention_id, kind, value, grounded)"
                 " VALUES (6, 'occupation', 'miller', 1.0)")
    conn.commit()
    gedcom.export(conn, out=world[1], media=False)
    mini2 = directory.load(world[1], world[2], "en")
    by_id2 = {p["id"]: p for p in mini2["persons"]}
    biography.write(conn, [by_id2["I1"], by_id2["I3"]], by_id2, progress=lambda *_: None,
                    client=fake, lang="en")
    # The occupation reaches Józef's dossier; his father's dossier is unchanged.
    assert len(fake.prompts) == 3
    assert "PERSON: Józef Nowak" in fake.prompts[2] and "miller" in fake.prompts[2]
    # Another language is another book.
    biography.write(conn, people[:1], by_id, progress=lambda *_: None, client=fake, lang="uk")
    assert "Write in Ukrainian" in fake.prompts[-1]


def test_budget_stops_new_requests(world):
    conn, _ged, _out, mini = world
    by_id = {p["id"]: p for p in mini["persons"]}
    fake = FakeCloud(fail_after=1)
    msgs = []
    got = biography.write(conn, [_person(mini, 1), _person(mini, 3)], by_id, progress=msgs.append,
                          client=fake, lang="en", workers=1)
    assert len(got) == 1 and len(fake.prompts) == 1
    assert any("budget" in m for m in msgs)


def test_person_book_manifest_is_private(world, monkeypatch):
    conn, ged, out, _mini = world
    built = []

    def fake_pdf(typ, out_pdf=None, inputs=None, root=None):
        built.append((Path(typ), dict(inputs or {})))
        Path(out_pdf).write_bytes(b"%PDF-1.7 fake")
        return Path(out_pdf)
    monkeypatch.setattr(render, "compile_pdf", fake_pdf)
    monkeypatch.setattr(render, "dot_svg", lambda *a, **k: None)     # no Graphviz needed
    fake = FakeCloud()
    n = person_books.queue(conn, progress=lambda *_: None, client=fake, ged=ged, out=out,
                           lang="en", min_docs=3, data_root=out / "no-scans")
    assert n == 1 and len(fake.prompts) == 1                           # Jan: 5 documents
    man = person_books.load_manifest(out)
    (entry,) = man.values()
    assert entry["private"] is True
    assert entry["media"].endswith(f"/books/people/{entry['pdf']}")
    assert (out / "people" / entry["pdf"]).exists()
    data = json.loads((out / "people" / Path(entry["pdf"]).with_suffix(".json").name)
                      .read_text(encoding="utf-8"))
    t = labels.table("en")
    assert t["disclosure"] in data["colophon"]
    assert data["t"]["private_notice"] == t["private_notice"]
    assert data["name"] == "Jan Nowak"
    # Unchanged dossier: neither a new request nor a new PDF.
    assert person_books.queue(conn, progress=lambda *_: None, client=fake, ged=ged, out=out,
                              lang="en", min_docs=3) == 0
    assert len(fake.prompts) == 1 and len(built) == 1


def test_lineage_book_data(world, monkeypatch):
    conn, ged, out, _mini = world
    monkeypatch.setattr(render, "require_typst", lambda: None)
    def fake_pdf(typ, o=None, inputs=None, root=None):
        Path(o).write_bytes(b"%PDF-1.7 fake")
        return Path(o)
    monkeypatch.setattr(render, "compile_pdf", fake_pdf)
    monkeypatch.setattr(render, "dot_svg", lambda *a, **k: None)
    fake = FakeCloud()
    lineage_books.build(conn, surnames=["Nowak"], progress=lambda *_: None, client=fake,
                        ged=ged, out=out, lang="en")
    data = json.loads((out / "lineage-nowak.json").read_text(encoding="utf-8"))
    assert data["surname"] == "Nowak"
    names = [m["name"] for g in data["generations"] for m in g["persons"]]
    assert "Józef Nowak" in names
    assert data["prologue"] and any("lineage" in p.lower() for p in fake.prompts)


def test_without_cloud_nothing_is_sent(conf, monkeypatch, capsys):
    import urllib.request

    def no_network(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    monkeypatch.setattr(db, "init", no_network)                       # fails before the DB
    for mod, cmd, argv in ((person_books, person_books.cmd_person_books, []),
                           (lineage_books, lineage_books.cmd_lineage_books, [])):
        p = argparse.ArgumentParser()
        mod.add_arguments(p)
        assert cmd(p.parse_args(argv)) == 2
        err = capsys.readouterr().err
        assert "[cloud] base_url" in err and "Nothing was sent" in err


def test_missing_typst_is_a_clear_error(conf, monkeypatch, tmp_path):
    monkeypatch.setattr(render, "typst_binary", lambda: None)
    monkeypatch.setitem(sys.modules, "typst", None)                   # no python package either
    assert not render.typst_available()
    with pytest.raises(render.RenderError, match="typst"):
        render.require_typst()
    typ = tmp_path / "x.typ"
    typ.write_text("= x\n")
    with pytest.raises(render.RenderError, match="typst"):
        render.compile_pdf(typ)
    p = argparse.ArgumentParser()
    directory.add_arguments(p)
    assert directory.cmd_directory(p.parse_args(["--ged", str(tmp_path / "none.ged")])) == 2


def test_missing_gedcom_is_a_clear_error(conf, monkeypatch, tmp_path):
    monkeypatch.setattr(render, "require_typst", lambda: None)
    with pytest.raises(directory.BooksError):
        directory.load(tmp_path / "none.ged", tmp_path / "out", "en")


def test_labels_complete_and_localised():
    en, uk = labels.TABLES["en"], labels.TABLES["uk"]

    def keys(d, pre=""):
        return {pre + k for k in d} | {f"{pre}{k}.{x}" for k, v in d.items()
                                       if isinstance(v, dict) for x in keys(v)}
    missing = keys(en) - keys(uk)
    assert not missing, f"labels missing in uk: {sorted(missing)[:10]}"
    t = labels.table("uk")
    assert labels.date("ABT 1850", t).endswith("1850") and labels.date("ABT 1850", t) != "ABT 1850"
    assert labels.role(t, "seller") != "seller"
    assert labels.table("xx")["disclosure"] == en["disclosure"]        # unknown -> English
    assert directory.localize_suffix("Jan Nowak (father Józef, b. 1859)", t) \
        == "Jan Nowak (" + t["father"].format(x="Józef") + ", " + t["born"].format(d="1859") + ")"
    assert "language model" in en["disclosure"]                       # a neutral disclosure


def test_sections_parse_round_trip():
    raw = json.dumps({"sections": [{"title": "One", "paragraphs": ["a b.", "c d."]},
                                   {"title": "Two", "paragraphs": ["e."]}]})
    text = biography.sections_text(raw)
    secs = biography.parse_sections(text)
    assert [s["title"] for s in secs] == ["One", "Two"]
    assert secs[0]["paras"] == ["a b.", "c d."]
    assert biography.sections_text("not json") is None


def test_package_registers_commands():
    from metrikon import books
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    books.register(sub)
    for name, *_ in books.COMMANDS:
        assert callable(p.parse_args([name] + (["list"] if name == "known" else [])).fn)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# ---------- moving an existing archive: kept texts, chosen lineages, media paths

def test_keep_texts_reuses_stored_life_stories(world, conf):
    conn, ged, out, mini = world
    by_id = {p["id"]: p for p in mini["persons"]}
    fake = FakeCloud()
    biography.write(conn, [_person(mini, 3)], by_id, progress=lambda *_: None, client=fake,
                    lang="en")
    assert len(fake.prompts) == 1
    # Józef's dossier changes after the family has read his story ...
    conn.execute("INSERT INTO mention_attr (mention_id, kind, value, grounded)"
                 " VALUES (6, 'occupation', 'miller', 1.0)")
    conn.commit()
    gedcom.export(conn, out=ged, media=False)
    mini2 = directory.load(ged, out, "en")
    by_id2 = {p["id"]: p for p in mini2["persons"]}
    jozef = by_id2["I3"]
    # ... with [books] keep_texts the story stays as it is, and says so.
    conf(books={"keep_texts": True})
    msgs = []
    got = biography.write(conn, [jozef], by_id2, progress=msgs.append, client=fake, lang="en")
    assert len(fake.prompts) == 1 and "## Origins" in got["I3"][0]
    assert any("kept 1 life stories" in m for m in msgs)
    # A person without a stored story still gets one.
    biography.write(conn, [by_id2["I1"]], by_id2, progress=lambda *_: None, client=fake,
                    lang="en")
    assert len(fake.prompts) == 2
    # --fresh (keep=False) writes it anew despite the setting.
    biography.write(conn, [jozef], by_id2, progress=lambda *_: None, client=fake, lang="en",
                    keep=False)
    assert len(fake.prompts) == 3 and "miller" in fake.prompts[-1]


def _mini(**counts):
    return {"persons": [{"surname": s} for s, n in counts.items() for _ in range(n)]}


def test_which_lineages_get_a_book(conf):
    mini = _mini(Nowak=12, Kowal=11, Lis=3)
    conf()                                           # no focus surnames: every big lineage
    assert lineage_books.selected(mini, None, 10) == ["Nowak", "Kowal"]
    conf(archive={"focus_surnames": ["Kowal"]})      # default "focus": only the focus ones
    assert lineage_books.selected(mini, None, 10) == ["Kowal"]
    conf(archive={"focus_surnames": ["Kowal"]}, books={"lineages": "all"})
    assert lineage_books.selected(mini, None, 10) == ["Kowal", "Nowak"]   # focus first
    conf(books={"lineages": ["lis"]})                # a list: by hand, any size
    assert lineage_books.selected(mini, None, 10) == ["Lis"]
    assert lineage_books.selected(mini, ["Nowak"], 10) == ["Nowak"]       # --surname wins
    conf(books={"lineages": "everything"})
    with pytest.raises(directory.BooksError):
        lineage_books.selected(mini, None, 10)


def test_published_book_keeps_its_media_path(world, monkeypatch):
    conn, ged, out, _mini = world
    sub = person_books.media_sub()
    assert person_books.media_path(None, "a.pdf") == f"{sub}/books/people/a.pdf"
    assert person_books.media_path({"media": f"{sub}/people/old.pdf"}, "a.pdf") \
        == f"{sub}/people/old.pdf"
    # A path in another media folder is not reused: it would not be pushed.
    assert person_books.media_path({"media": "elsewhere/old.pdf"}, "a.pdf") \
        == f"{sub}/books/people/a.pdf"
    # A manifest carried over from an older setup: the book is rebuilt (its
    # hash differs) but stays at the published path, so Gramps gets no duplicate.
    key = biography.person_key(conn, "I1")
    (out / "people").mkdir(parents=True)
    person_books.manifest_path(out).write_text(json.dumps({key: {
        "key": key, "gid": "I1", "hash": "from-the-old-setup", "pdf": "jan-old.pdf",
        "media": f"{sub}/people/jan-old.pdf"}}), encoding="utf-8")

    def fake_pdf(typ, out_pdf=None, inputs=None, root=None):
        Path(out_pdf).write_bytes(b"%PDF-1.7 fake")
        return Path(out_pdf)
    monkeypatch.setattr(render, "compile_pdf", fake_pdf)
    monkeypatch.setattr(render, "dot_svg", lambda *a, **k: None)
    n = person_books.queue(conn, progress=lambda *_: None, client=FakeCloud(), ged=ged, out=out,
                           lang="en", min_docs=3, data_root=out / "no-scans")
    assert n == 1
    assert person_books.load_manifest(out)[key]["media"] == f"{sub}/people/jan-old.pdf"


def test_media_subdir_from_config(conf):
    import importlib

    from metrikon import gramps_media
    try:
        conf(gramps={"media_subdir": "/oldtree/"})
        importlib.reload(gramps_media)
        assert gramps_media.SUB == "oldtree"
        assert gramps_media.sheet_file("a/b/000").startswith("oldtree/pages/")
        assert person_books.media_sub() == "oldtree"
    finally:
        conf()
        importlib.reload(gramps_media)
    assert gramps_media.SUB == "metrikon"


def test_book_posts_attribute_and_privacy(world, conf, monkeypatch, tmp_path):
    """Book posts are private and tagged metrikon-book by default; a tree moved
    from an earlier setup keeps that setup's attribute, and an owner may make
    the books visible to guests."""
    from metrikon import gramps_extras, gramps_media
    conn, ged, out, _mini = world

    def fake_pdf(typ, out_pdf=None, inputs=None, root=None):
        Path(out_pdf).write_bytes(b"%PDF-1.7 fake")
        return Path(out_pdf)
    monkeypatch.setattr(render, "compile_pdf", fake_pdf)
    monkeypatch.setattr(render, "dot_svg", lambda *a, **k: None)
    monkeypatch.setattr(gramps_media, "OUT", tmp_path / "gramps-media")
    t = labels.table("en")

    person_books.queue(conn, progress=lambda *_: None, client=FakeCloud(), ged=ged, out=out,
                       lang="en", min_docs=3, data_root=out / "no-scans")
    (entry,) = person_books.load_manifest(out).values()
    assert entry["private"] is True and entry["attr"] == "metrikon-book"
    (post,) = [p for p in gramps_extras.books(t, out) if p.get("attrs")]
    assert post["attrs"] == [["metrikon-book", entry["key"]]]
    assert post["private"] is True and post["media"][0]["private"] is True

    conf(gramps={"book_attr": "oldtree-book"}, books={"private": False})
    assert gramps_media.book_attr() == "oldtree-book" and not gramps_media.books_private()
    person_books.queue(conn, progress=lambda *_: None, client=FakeCloud(), ged=ged, out=out,
                       lang="en", min_docs=3, data_root=out / "no-scans", keep=False)
    (post,) = [p for p in gramps_extras.books(t, out) if p.get("attrs")]
    assert post["attrs"][0][0] == "oldtree-book"
    assert post["private"] is False and post["media"][0]["private"] is False
