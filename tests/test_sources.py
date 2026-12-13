"""Sources (folders, PDFs, images, zips) and ``ingest.add``.

Two layers:

* ``metrikon.sources`` is pure (no configuration, no database), so it is
  tested in-process on files generated in a temporary directory.
* ``metrikon.ingest.add`` is exercised in-process too, against a database in a
  temporary directory: ``ingest.DATA`` and ``ingest.cfg`` are patched, so the
  result does not depend on whatever ``METRIKON_*`` variables other test
  modules put into ``os.environ`` at import time.
* The key regression (re-adding and re-assembling must not wipe what was
  read from a sheet) is run end to end on the synthetic archive, one
  subprocess per CLI command with a clean environment, like
  ``test_pipeline_synthetic.py``.

Nothing here needs Kraken, Tesseract, models or the network.
"""
from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from PIL import Image

from metrikon import sources
from metrikon.sources import SourceDoc, iter_docs

REPO = Path(__file__).resolve().parents[1]
GENERATOR = REPO / "examples" / "make_synthetic_archive.py"


# ---------------------------------------------------------------- builders

def make_pdf(text: str = "scan", pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=200, height=300)
        page.insert_text((20, 60), f"{text} page {i}")
    raw = doc.tobytes()
    doc.close()
    return raw


def make_image(path: Path, shade: int, fmt: str = "JPEG", size=(48, 64), **save) -> bytes:
    """A small image whose content depends on ``shade`` (so hashes differ)."""
    im = Image.new("RGB", size, (shade, 255 - shade, (shade * 7) % 256))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format=fmt, **save)
    return path.read_bytes()


def jpg_bytes(shade: int, size=(32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (shade, 40, 90)).save(buf, "JPEG")
    return buf.getvalue()


def write_zip(path: Path, members: dict[str, bytes]) -> Path:
    """A plain zip. Non-ASCII names get the UTF-8 flag from ``zipfile``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def write_cp866_zip(path: Path, members: dict[str, bytes]) -> Path:
    """A zip whose member names are raw CP866 bytes WITHOUT the UTF-8 flag.

    ``zipfile`` always sets the flag for non-ASCII names, so the archive is
    written with ASCII placeholders of the same byte length and the names are
    patched into the headers (local and central directory) afterwards.
    """
    placeholders: dict[bytes, bytes] = {}
    plain: dict[str, bytes] = {}
    for i, (name, data) in enumerate(members.items()):
        raw = name.encode("cp866")
        assert len(raw) >= 6
        ph = (f"@{i:03d}@" + "#" * len(raw))[:len(raw)]
        placeholders[ph.encode()] = raw
        plain[ph] = data
    write_zip(path, plain)
    blob = path.read_bytes()
    for ph, raw in placeholders.items():
        assert blob.count(ph) == 2          # local header + central directory
        blob = blob.replace(ph, raw)
    path.write_bytes(blob)
    return path


def by_filename(docs) -> dict[str, SourceDoc]:
    out = {}
    for d in docs:
        assert d.filename not in out, f"duplicate {d.filename}"
        out[d.filename] = d
    return out


# ------------------------------------------------------------ folders: PDFs

def test_pdfs_in_subfolders_one_doc_each_with_parent_folder(tmp_path):
    root = tmp_path / "Archive"
    (root / "Metrics" / "1898").mkdir(parents=True)
    (root / "Receipts").mkdir()
    (root / "Metrics" / "1898" / "birth.pdf").write_bytes(make_pdf("birth"))
    (root / "Metrics" / "death.pdf").write_bytes(make_pdf("death"))
    (root / "Receipts" / "r1.pdf").write_bytes(make_pdf("r1"))
    (root / "top.pdf").write_bytes(make_pdf("top"))

    docs = by_filename(iter_docs([str(root)]))
    assert set(docs) == {"birth.pdf", "death.pdf", "r1.pdf", "top.pdf"}
    assert all(d.kind == "pdf" for d in docs.values())
    assert docs["birth.pdf"].folder == "1898"          # the direct parent only
    assert docs["death.pdf"].folder == "Metrics"
    assert docs["r1.pdf"].folder == "Receipts"
    assert docs["top.pdf"].folder == "Archive"         # no parent: the root's name
    assert docs["birth.pdf"].member == "Metrics/1898/birth.pdf"
    assert docs["birth.pdf"].origin == str(root.resolve())
    assert docs["birth.pdf"].read() == (root / "Metrics" / "1898" / "birth.pdf").read_bytes()


def test_non_scan_files_are_ignored(tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "data.csv").write_text("a,b")
    (tmp_path / "real.pdf").write_bytes(make_pdf())
    assert [d.filename for d in iter_docs([str(tmp_path)])] == ["real.pdf"]


# ----------------------------------------------------------- folders: images

def make_frames(folder: Path, names: list[str]) -> dict[str, bytes]:
    return {n: make_image(folder / n, 10 + 20 * i) for i, n in enumerate(names)}


def test_image_folder_is_one_document_per_folder(tmp_path):
    book = tmp_path / "scans" / "Book 1"
    other = tmp_path / "scans" / "Book 2"
    make_frames(book, ["a.jpg", "b.jpg", "c.jpg"])
    make_frames(other, ["z.jpg"])

    docs = by_filename(iter_docs([str(tmp_path / "scans")], images="per-folder"))
    assert set(docs) == {"Book 1", "Book 2"}
    d = docs["Book 1"]
    assert d.kind == "images"
    assert d.folder == "scans"
    assert d.member == "Book 1"
    assert [name for name, _ in d.pages] == ["a.jpg", "b.jpg", "c.jpg"]
    assert len(docs["Book 2"].pages) == 1


def test_image_folder_given_directly_names_the_document_after_it(tmp_path):
    folder = tmp_path / "Film 7"
    make_frames(folder, ["f1.jpg", "f2.jpg"])
    (doc,) = iter_docs([str(folder)])
    assert doc.filename == "Film 7" and doc.folder == "Film 7"
    assert len(doc.pages) == 2


def test_image_folder_per_file_is_one_document_per_image(tmp_path):
    folder = tmp_path / "Film"
    make_frames(folder, ["f1.jpg", "f2.jpg", "f3.jpg"])
    docs = list(iter_docs([str(folder)], images="per-file"))
    assert [d.filename for d in docs] == ["f1.jpg", "f2.jpg", "f3.jpg"]
    assert all(d.kind == "images" and len(d.pages) == 1 for d in docs)
    assert all(d.folder == "Film" for d in docs)


def test_images_and_pdfs_in_one_folder_do_not_mix(tmp_path):
    make_frames(tmp_path / "mix", ["a.jpg", "b.jpg"])
    (tmp_path / "mix" / "doc.pdf").write_bytes(make_pdf())
    docs = list(iter_docs([str(tmp_path / "mix")]))
    assert sorted(d.kind for d in docs) == ["images", "pdf"]


def test_images_argument_is_validated(tmp_path):
    with pytest.raises(ValueError, match="per-folder"):
        list(iter_docs([str(tmp_path)], images="whatever"))


# ------------------------------------------------------------- natural order

def test_natural_page_order_frame2_before_frame10(tmp_path):
    folder = tmp_path / "film"
    make_frames(folder, ["frame10.jpg", "frame2.jpg", "frame1.jpg", "frame100.jpg", "frame9.jpg"])
    (doc,) = iter_docs([str(folder)])
    assert [n for n, _ in doc.pages] == [
        "frame1.jpg", "frame2.jpg", "frame9.jpg", "frame10.jpg", "frame100.jpg"]


def test_natural_order_in_per_file_mode_and_across_pdfs(tmp_path):
    folder = tmp_path / "film"
    make_frames(folder, ["p10.jpg", "p2.jpg"])
    assert [d.filename for d in iter_docs([str(folder)], images="per-file")] == [
        "p2.jpg", "p10.jpg"]
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    for n in ("doc10.pdf", "doc2.pdf", "doc1.pdf"):
        (pdfs / n).write_bytes(make_pdf(n))
    assert [d.filename for d in iter_docs([str(pdfs)])] == ["doc1.pdf", "doc2.pdf", "doc10.pdf"]


def test_natural_key_is_case_insensitive_and_never_mixes_types():
    keys = ["B2", "a10", "a2", "10x", "x", "A1"]
    # Must not raise TypeError (int vs str) whatever the shapes of the names.
    assert sorted(keys, key=sources.natural_key) == ["10x", "A1", "a2", "a10", "B2", "x"]


# ------------------------------------------------------------------- zips

def test_zip_cp866_names_without_utf8_flag_are_decoded(tmp_path):
    z = write_cp866_zip(tmp_path / "old.zip", {
        "Метрики/запис 1898.pdf": make_pdf("a"),
        "Квитанции/лист.pdf": make_pdf("b"),
    })
    with zipfile.ZipFile(z) as zf:                       # the archive really is "legacy"
        assert all(i.flag_bits & 0x800 == 0 for i in zf.infolist())

    docs = by_filename(iter_docs([str(z)], zip_encoding="cp866"))
    assert set(docs) == {"запис 1898.pdf", "лист.pdf"}
    assert docs["запис 1898.pdf"].folder == "Метрики"
    assert docs["лист.pdf"].folder == "Квитанции"
    assert docs["запис 1898.pdf"].member == "Метрики/запис 1898.pdf"
    assert docs["запис 1898.pdf"].read().startswith(b"%PDF")


def test_zip_cp866_without_the_right_encoding_is_garbled(tmp_path):
    z = write_cp866_zip(tmp_path / "old.zip", {"Метрики/запис.pdf": make_pdf()})
    (doc,) = iter_docs([str(z)])                         # default: cp437
    assert doc.filename != "запис.pdf"


def test_zip_with_utf8_flag_is_left_alone_whatever_the_encoding(tmp_path):
    z = write_zip(tmp_path / "new.zip", {"Метрики/запис.pdf": make_pdf()})
    with zipfile.ZipFile(z) as zf:
        assert zf.infolist()[0].flag_bits & 0x800
    (doc,) = iter_docs([str(z)], zip_encoding="cp866")
    assert (doc.folder, doc.filename) == ("Метрики", "запис.pdf")


def test_zip_with_unknown_encoding_name_does_not_crash(tmp_path):
    z = write_cp866_zip(tmp_path / "old.zip", {"Метрики/запис.pdf": make_pdf()})
    docs = list(iter_docs([str(z)], zip_encoding="no-such-codec"))
    assert len(docs) == 1


def test_zip_images_and_root_level_pdf(tmp_path):
    z = write_zip(tmp_path / "bundle.zip", {
        "root.pdf": make_pdf("r"),
        "Film/f2.jpg": jpg_bytes(20),
        "Film/f10.jpg": jpg_bytes(30),
        "Film/f1.jpg": jpg_bytes(10),
    })
    docs = by_filename(iter_docs([str(z)]))
    assert docs["root.pdf"].folder == "bundle"           # the zip's own name
    film = docs["Film"]
    assert film.kind == "images" and film.folder == "bundle"
    assert [n for n, _ in film.pages] == ["f1.jpg", "f2.jpg", "f10.jpg"]
    assert film.pages[0][1]() == jpg_bytes(10)           # lazy loaders read the right member
    assert film.origin == str(z.resolve())


def test_zip_inside_a_zip(tmp_path):
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as zi:
        zi.writestr("Sub/deep.pdf", make_pdf("deep"))
        zi.writestr("frames/f1.jpg", jpg_bytes(1))
        zi.writestr("frames/f2.jpg", jpg_bytes(2))
    outer = write_zip(tmp_path / "outer.zip", {
        "top.pdf": make_pdf("top"),
        "inner.zip": inner_buf.getvalue(),
    })
    docs = by_filename(iter_docs([str(outer)]))
    assert set(docs) == {"top.pdf", "deep.pdf", "frames"}
    deep = docs["deep.pdf"]
    assert deep.folder == "Sub"
    assert deep.member == "inner/Sub/deep.pdf"
    assert deep.origin.endswith("outer.zip!inner.zip")
    assert deep.read() == zipfile.ZipFile(io.BytesIO(inner_buf.getvalue())).read("Sub/deep.pdf")
    assert [n for n, _ in docs["frames"].pages] == ["f1.jpg", "f2.jpg"]


def test_zip_three_levels_deep(tmp_path):
    l3 = io.BytesIO()
    with zipfile.ZipFile(l3, "w") as z:
        z.writestr("c.pdf", make_pdf("c"))
    l2 = io.BytesIO()
    with zipfile.ZipFile(l2, "w") as z:
        z.writestr("b.pdf", make_pdf("b"))
        z.writestr("three.zip", l3.getvalue())
    outer = write_zip(tmp_path / "one.zip", {"a.pdf": make_pdf("a"), "two.zip": l2.getvalue()})
    assert sorted(d.filename for d in iter_docs([str(outer)])) == ["a.pdf", "b.pdf", "c.pdf"]


def test_zip_inside_a_folder_is_read_too(tmp_path):
    folder = tmp_path / "mixed"
    folder.mkdir()
    (folder / "loose.pdf").write_bytes(make_pdf("loose"))
    write_zip(folder / "pack.zip", {"Inside/in.pdf": make_pdf("in")})
    docs = by_filename(iter_docs([str(folder)]))
    assert set(docs) == {"loose.pdf", "in.pdf"}
    assert docs["in.pdf"].folder == "Inside"
    assert docs["in.pdf"].origin.endswith("pack.zip")


# -------------------------------------------------------------------- junk

def test_junk_is_skipped_in_folders(tmp_path):
    root = tmp_path / "scans"
    (root / "__MACOSX").mkdir(parents=True)
    (root / ".hidden_dir").mkdir()
    (root / "ok").mkdir()
    (root / "ok" / "good.pdf").write_bytes(make_pdf("good"))
    (root / "ok" / "frame.jpg").write_bytes(jpg_bytes(5))
    (root / "__MACOSX" / "._good.pdf").write_bytes(b"junk")
    (root / "__MACOSX" / "x.pdf").write_bytes(make_pdf("macosx"))
    (root / ".hidden_dir" / "a.pdf").write_bytes(make_pdf("hid"))
    (root / "ok" / ".hidden.pdf").write_bytes(make_pdf("hidden"))
    (root / "ok" / "._frame2.jpg").write_bytes(jpg_bytes(6))
    (root / "ok" / ".DS_Store").write_bytes(b"\0")
    (root / "ok" / "Thumbs.db").write_bytes(b"\0")
    (root / "ok" / "desktop.ini").write_text("[x]")

    docs = list(iter_docs([str(root)]))
    assert sorted(d.filename for d in docs) == ["good.pdf", "ok"]
    (images,) = [d for d in docs if d.kind == "images"]
    assert [n for n, _ in images.pages] == ["frame.jpg"]


def test_junk_is_skipped_in_zips(tmp_path):
    z = write_zip(tmp_path / "mac.zip", {
        "Docs/real.pdf": make_pdf("real"),
        "__MACOSX/Docs/._real.pdf": b"junk",
        "__MACOSX/Docs/other.pdf": make_pdf("mac"),
        "Docs/.hidden.pdf": make_pdf("hid"),
        ".secret/a.pdf": make_pdf("sec"),
        "Docs/.DS_Store": b"\0",
        "Docs/Thumbs.db": b"\0",
        "Docs/readme.txt": b"hello",
    })
    assert [d.filename for d in iter_docs([str(z)])] == ["real.pdf"]


def test_junk_inside_a_nested_zip_is_skipped(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zi:
        zi.writestr("ok.pdf", make_pdf("ok"))
        zi.writestr("__MACOSX/._ok.pdf", b"junk")
    outer = write_zip(tmp_path / "o.zip", {"in.zip": buf.getvalue(), "__MACOSX/._in.zip": b"junk"})
    assert [d.filename for d in iter_docs([str(outer)])] == ["ok.pdf"]


# ------------------------------------------------------- single files, errors

def test_single_pdf_and_single_image(tmp_path):
    d = tmp_path / "Folder"
    d.mkdir()
    (d / "one.pdf").write_bytes(make_pdf())
    make_image(d / "pic.png", 40, "PNG")
    pdf, img = list(iter_docs([str(d / "one.pdf"), str(d / "pic.png")]))
    assert (pdf.kind, pdf.folder, pdf.filename) == ("pdf", "Folder", "one.pdf")
    assert (img.kind, img.folder, img.filename) == ("images", "Folder", "pic.png")
    assert len(img.pages) == 1


def test_unknown_spec_raises_value_error(tmp_path):
    with pytest.raises(ValueError, match="cannot read"):
        list(iter_docs([str(tmp_path / "does-not-exist")]))
    note = tmp_path / "notes.txt"
    note.write_text("not a scan")
    with pytest.raises(ValueError, match="notes.txt"):
        list(iter_docs([str(note)]))
    assert sources.handler_for(str(note)) is None


def test_specs_are_read_in_order_and_error_comes_after_earlier_docs(tmp_path):
    (tmp_path / "a.pdf").write_bytes(make_pdf("a"))
    it = iter_docs([str(tmp_path / "a.pdf"), str(tmp_path / "missing")])
    assert next(it).filename == "a.pdf"
    with pytest.raises(ValueError):
        next(it)


# ------------------------------------------------------------------ register

class DemoHandler(sources.Handler):
    name = "demo"

    def __init__(self, prefix="demo://"):
        self.prefix = prefix

    def match(self, spec: str) -> bool:
        return spec.startswith(self.prefix)

    def docs(self, spec, *, images, zip_encoding):
        yield SourceDoc(folder="remote", filename=spec[len(self.prefix):] + ".pdf",
                        member=spec, origin=spec, kind="pdf",
                        read=lambda: b"%PDF-demo")


@pytest.fixture()
def clean_registry():
    saved = list(sources._HANDLERS)
    yield
    sources._HANDLERS[:] = saved


def test_register_adds_a_new_kind_of_source(clean_registry):
    spec = "demo://item1"
    assert sources.handler_for(spec) is None
    h = DemoHandler()
    sources.register(h)
    assert sources.handler_for(spec) is h
    (doc,) = iter_docs([spec])
    assert (doc.folder, doc.filename, doc.origin) == ("remote", "item1.pdf", spec)


def test_registered_handler_is_asked_first(clean_registry, tmp_path):
    folder = tmp_path / "claimed"
    folder.mkdir()
    (folder / "x.pdf").write_bytes(make_pdf())

    class Claim(DemoHandler):
        def match(self, spec):                     # claims an existing folder too
            return Path(spec).is_dir()

        def docs(self, spec, *, images, zip_encoding):
            yield SourceDoc("f", "claimed.pdf", "m", spec, "pdf", read=lambda: b"%PDF-1")

    assert type(sources.handler_for(str(folder))).__name__ == "FolderHandler"
    sources.register(Claim())
    assert type(sources.handler_for(str(folder))).__name__ == "Claim"
    assert [d.filename for d in iter_docs([str(folder)])] == ["claimed.pdf"]


def test_registered_last_handler_does_not_shadow_builtins(clean_registry, tmp_path):
    folder = tmp_path / "f"
    folder.mkdir()

    class Everything(DemoHandler):
        def match(self, spec):
            return True

    sources.register(Everything(), first=False)
    assert type(sources.handler_for(str(folder))).__name__ == "FolderHandler"
    assert type(sources.handler_for("https://example.org/x")).__name__ == "Everything"


# -------------------------------------------------------------------- sha256

def test_sha256_of_a_pdf_is_stable_and_ignores_the_name(tmp_path):
    raw = make_pdf("same")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "first.pdf").write_bytes(raw)
    (tmp_path / "b" / "renamed copy.pdf").write_bytes(raw)
    (tmp_path / "b" / "other.pdf").write_bytes(make_pdf("different"))
    docs = by_filename(iter_docs([str(tmp_path / "a"), str(tmp_path / "b")]))
    a, b, other = docs["first.pdf"], docs["renamed copy.pdf"], docs["other.pdf"]
    assert a.sha256() == b.sha256() != other.sha256()
    assert a.sha256() == a.sha256()
    import hashlib
    assert a.sha256() == hashlib.sha256(raw).hexdigest()
    # The same bytes from a zip hash the same too.
    z = write_zip(tmp_path / "z.zip", {"x/in zip.pdf": raw})
    (zdoc,) = iter_docs([str(z)])
    assert zdoc.sha256() == a.sha256()


def test_sha256_of_an_image_document_depends_on_content_and_order_not_names(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    for folder, names in ((one, ["a.jpg", "b.jpg"]), (two, ["x1.jpg", "x2.jpg"])):
        folder.mkdir()
        for n, shade in zip(names, (10, 90)):
            (folder / n).write_bytes(jpg_bytes(shade))
    swapped = tmp_path / "swapped"
    swapped.mkdir()
    (swapped / "a.jpg").write_bytes(jpg_bytes(90))
    (swapped / "b.jpg").write_bytes(jpg_bytes(10))

    d1, d2, d3 = (next(iter_docs([str(p)])) for p in (one, two, swapped))
    assert d1.sha256() == d2.sha256()                    # different file and folder names
    assert d1.sha256() != d3.sha256()                    # same frames, other order
    assert d1.kind == "images" and len(d1.sha256()) == 64


def test_sha256_of_image_doc_differs_from_pdf_with_same_bytes():
    raw = make_pdf()
    as_pdf = SourceDoc("f", "a", "a", "o", "pdf", read=lambda: raw)
    as_img = SourceDoc("f", "a", "a", "o", "images", pages=[("a", lambda: raw)])
    assert as_pdf.sha256() != as_img.sha256()


def test_sha256_is_computed_once():
    calls = []

    def read():
        calls.append(1)
        return b"abc"

    d = SourceDoc("f", "a.pdf", "a.pdf", "o", "pdf", read=read)
    assert d.sha256() == d.sha256()
    assert len(calls) == 1


# ====================================================================
# ingest.add
# ====================================================================

@pytest.fixture()
def store(tmp_path, monkeypatch):
    """A database and data folder of their own, defaults for the configuration."""
    from metrikon import assemble, config, db, ingest
    settings = config._merge(config.DEFAULTS, {})
    overrides: dict = {}

    def fake_cfg(section, key, default=config._MISSING):
        if (section, key) in overrides:
            return overrides[(section, key)]
        sec = settings.get(section, {})
        if key in sec:
            return sec[key]
        if default is not config._MISSING:
            return default
        raise KeyError(key)

    data = tmp_path / "proj" / "data"
    monkeypatch.setattr(ingest, "cfg", fake_cfg)
    monkeypatch.setattr(ingest, "DATA", data)
    monkeypatch.setattr(assemble, "DATA", data)
    conn = db.init(tmp_path / "proj" / "archive.db")

    def q(sql, params=()):
        return conn.execute(sql, params).fetchall()

    def counts():
        return {t: q(f"SELECT COUNT(*) FROM {t}")[0][0]
                for t in ("document", "scan_pass", "sheet", "sheet_pass")}

    s = SimpleNamespace(conn=conn, data=data, q=q, counts=counts,
                        add=lambda specs, **kw: ingest.add(specs, conn, **kw),
                        set=lambda section, key, v: overrides.__setitem__((section, key), v),
                        root=tmp_path / "in")
    s.root.mkdir()
    yield s
    conn.close()


def test_add_pdf_fills_document_and_keeps_the_original(store):
    raw = make_pdf("birth", pages=2)
    src = store.root / "Metrics" / "1898 manuscript.pdf"
    src.parent.mkdir()
    src.write_bytes(raw)

    stats = store.add([store.root])
    assert stats["documents"] == 1 and stats["passes"] == 2 and stats["known"] == 0
    assert stats["skipped"] == [] and stats["added"] == ["metrics/1898-manuscript"]

    (doc,) = store.q("SELECT * FROM document")
    assert doc["id"] == "metrics/1898-manuscript"
    assert doc["kind"] == "pdf"
    assert doc["source"] == str(store.root.resolve())
    assert doc["folder"] == "Metrics" and doc["filename"] == "1898 manuscript.pdf"
    assert doc["zip_member"] == "Metrics/1898 manuscript.pdf"
    assert doc["year_hint"] == 1898
    assert doc["is_manuscript_hint"] == 1
    assert doc["n_pdf_pages"] == 2 and doc["bytes"] == len(raw)
    assert len(doc["sha256"]) == 64
    assert store.counts() == {"document": 1, "scan_pass": 2, "sheet": 2, "sheet_pass": 2}
    for r in store.q("SELECT image_path FROM scan_pass"):
        assert (store.data / r["image_path"]).read_bytes().startswith(b"\x89PNG")
    # The original is kept under data/originals/<id>.pdf
    assert (store.data / "originals" / "metrics" / "1898-manuscript.pdf").read_bytes() == raw
    assert {r["stitch_state"] for r in store.q("SELECT stitch_state FROM sheet")} == {"single"}


def test_add_images_sets_kind_and_source_and_keeps_no_original(store):
    make_frames(store.root / "Film", ["f1.jpg", "f2.jpg", "f3.jpg"])
    store.add([store.root / "Film"])
    (doc,) = store.q("SELECT * FROM document")
    assert doc["kind"] == "images"
    assert doc["source"] == str((store.root / "Film").resolve())
    assert doc["n_pdf_pages"] == 3
    assert doc["id"] == "film/film"
    assert not (store.data / "originals").exists()


def test_add_zip_records_the_zip_as_source(store):
    z = write_zip(store.root / "bundle.zip", {"Docs/a.pdf": make_pdf("a")})
    store.add([z])
    (doc,) = store.q("SELECT source, kind, zip_member FROM document")
    assert doc["source"] == str(z.resolve()) and doc["kind"] == "pdf"
    assert doc["zip_member"] == "Docs/a.pdf"


def test_keep_originals_can_be_switched_off(store):
    store.set("ingest", "keep_originals", False)
    (store.root / "a.pdf").write_bytes(make_pdf())
    store.add([store.root / "a.pdf"])
    assert store.counts()["document"] == 1
    assert not (store.data / "originals").exists()


def test_adding_the_same_content_twice_is_known_and_adds_no_rows(store):
    raw = make_pdf("dup")
    (store.root / "a").mkdir()
    (store.root / "b").mkdir()
    (store.root / "a" / "first.pdf").write_bytes(raw)
    first = store.add([store.root / "a"])
    assert first["documents"] == 1
    before = store.counts()

    # same folder again
    again = store.add([store.root / "a"])
    assert (again["documents"], again["known"], again["passes"]) == (0, 1, 0)
    # the same bytes under another name and folder
    (store.root / "b" / "renamed.pdf").write_bytes(raw)
    renamed = store.add([store.root / "b"])
    assert (renamed["documents"], renamed["known"]) == (0, 1)
    # the same bytes inside a different zip
    z = write_zip(store.root / "elsewhere.zip", {"Other/inside.pdf": raw})
    zipped = store.add([z])
    assert (zipped["documents"], zipped["known"]) == (0, 1)
    assert store.counts() == before
    assert [r[0] for r in store.q("SELECT id FROM document")] == ["a/first"]


def test_same_images_under_other_names_are_known(store):
    one, two = store.root / "one", store.root / "two"
    for folder, names in ((one, ["a.jpg", "b.jpg"]), (two, ["q1.jpg", "q2.jpg"])):
        folder.mkdir()
        for n, shade in zip(names, (30, 120)):
            (folder / n).write_bytes(jpg_bytes(shade))
    assert store.add([one])["documents"] == 1
    stats = store.add([two])
    assert (stats["documents"], stats["known"]) == (0, 1)
    assert store.counts()["document"] == 1


def test_a_different_file_with_a_colliding_name_gets_a_numbered_id(store):
    for i, text in enumerate(("one", "two", "three")):
        d = store.root / f"src{i}" / "scans"
        d.mkdir(parents=True)
        (d / "doc.pdf").write_bytes(make_pdf(text))
    ids = []
    for i in range(3):
        stats = store.add([store.root / f"src{i}"])
        ids += stats["added"]
    assert ids == ["scans/doc", "scans/doc-2", "scans/doc-3"]
    assert store.counts()["document"] == 3
    for doc_id in ids:
        assert (store.data / "pages" / doc_id / "000.png").exists()
        assert (store.data / "originals" / f"{doc_id}.pdf").exists()
    # sheets/passes are distinct per document, nothing was overwritten
    assert store.counts()["sheet"] == 3
    # and re-adding any of them is still a no-op
    assert store.add([store.root / "src1"])["known"] == 1
    assert store.counts()["document"] == 3


def test_collision_with_a_longer_similar_id_still_gets_the_plain_id(store):
    d = store.root / "x" / "scans"
    d.mkdir(parents=True)
    (d / "doc-2023.pdf").write_bytes(make_pdf("long"))
    (d / "doc.pdf").write_bytes(make_pdf("short"))
    stats = store.add([store.root / "x"])
    assert sorted(stats["added"]) == ["scans/doc", "scans/doc-2023"]


def test_a_broken_pdf_is_skipped_and_the_batch_continues(store):
    d = store.root / "batch"
    d.mkdir()
    (d / "a-broken.pdf").write_bytes(b"this is not a pdf at all")
    (d / "b-good.pdf").write_bytes(make_pdf("good"))
    (d / "c-truncated.pdf").write_bytes(make_pdf("cut", pages=3)[:60])
    (d / "d-good.pdf").write_bytes(make_pdf("good2"))
    messages = []
    stats = store.add([d], progress=messages.append)

    assert sorted(stats["added"]) == ["batch/b-good", "batch/d-good"]
    assert stats["documents"] == 2
    names = [n for n, _ in stats["skipped"]]
    assert len(names) == 2
    assert any("a-broken.pdf" in n for n in names) and any("c-truncated.pdf" in n for n in names)
    assert all(err.startswith("unreadable") for _, err in stats["skipped"])
    assert store.counts()["document"] == 2
    assert not (store.data / "pages" / "batch" / "a-broken").exists()
    assert any(m.startswith("unreadable") for m in messages)


def test_a_broken_image_is_skipped_and_the_batch_continues(store):
    d = store.root / "b"
    d.mkdir()
    (d / "bad.jpg").write_bytes(b"\xff\xd8 not really a jpeg")
    good = store.root / "g"
    make_frames(good, ["ok.jpg"])
    stats = store.add([d, good], images="per-file")
    assert stats["documents"] == 1 and len(stats["skipped"]) == 1


def test_jpeg_is_stored_byte_identical(store):
    folder = store.root / "film"
    raws = make_frames(folder, ["f1.jpg", "f2.jpg"])
    store.add([folder])
    pages = store.data / "pages" / "film" / "film"
    assert sorted(p.name for p in pages.iterdir()) == ["000.jpg", "001.jpg"]
    assert (pages / "000.jpg").read_bytes() == raws["f1.jpg"]
    assert (pages / "001.jpg").read_bytes() == raws["f2.jpg"]
    rows = store.q("SELECT width, height, dpi, quality, image_path FROM scan_pass ORDER BY id")
    assert (rows[0]["width"], rows[0]["height"]) == (48, 64)
    assert rows[0]["dpi"] == 300 and rows[0]["quality"] == "img-300"   # no tag: assumed


def test_png_is_kept_and_a_dpi_tag_is_recorded(store):
    raw = make_image(store.root / "pic" / "scan.png", 70, "PNG", dpi=(600, 600))
    store.add([store.root / "pic" / "scan.png"])
    (p,) = store.q("SELECT * FROM scan_pass")
    assert (store.data / p["image_path"]).read_bytes() == raw
    assert p["dpi"] == 600 and p["quality"] == "img-600"


def test_multiframe_tiff_becomes_png_pages(store):
    frames = [Image.new("RGB", (30, 40), (i * 60, 100, 200)) for i in range(3)]
    tif = store.root / "book" / "volume.tif"
    tif.parent.mkdir()
    frames[0].save(tif, format="TIFF", save_all=True, append_images=frames[1:])
    store.add([tif])
    (doc,) = store.q("SELECT * FROM document")
    assert doc["kind"] == "images" and doc["n_pdf_pages"] == 3
    paths = [r["image_path"] for r in store.q("SELECT image_path FROM scan_pass ORDER BY pdf_page")]
    assert [Path(p).name for p in paths] == ["000.png", "001.png", "002.png"]
    for i, p in enumerate(paths):
        raw = (store.data / p).read_bytes()
        assert raw.startswith(b"\x89PNG")
        with Image.open(io.BytesIO(raw)) as im:
            assert im.size == (30, 40)
            assert im.convert("RGB").getpixel((5, 5)) == (i * 60, 100, 200)
    assert store.counts()["sheet"] == 3


def test_single_frame_tiff_and_bmp_become_png(store):
    d = store.root / "odd"
    d.mkdir()
    Image.new("RGB", (20, 20), (1, 2, 3)).save(d / "a.tif", format="TIFF")
    Image.new("RGB", (20, 20), (9, 8, 7)).save(d / "b.bmp", format="BMP")
    store.add([d])
    for r in store.q("SELECT image_path FROM scan_pass"):
        assert r["image_path"].endswith(".png")
        assert (store.data / r["image_path"]).read_bytes().startswith(b"\x89PNG")


def test_exif_rotated_jpeg_becomes_an_upright_png(store):
    im = Image.new("RGB", (40, 20), (255, 255, 255))
    im.paste((255, 0, 0), (0, 0, 10, 10))                # red block at the top-left
    exif = Image.Exif()
    exif[0x0112] = 6                                     # "rotate 90 clockwise to view"
    jpg = store.root / "phone" / "IMG_0001.jpg"
    jpg.parent.mkdir()
    im.save(jpg, "JPEG", quality=100, exif=exif)
    original = jpg.read_bytes()

    store.add([jpg])
    (p,) = store.q("SELECT * FROM scan_pass")
    assert p["image_path"].endswith("000.png")
    raw = (store.data / p["image_path"]).read_bytes()
    assert raw.startswith(b"\x89PNG") and raw != original
    assert (p["width"], p["height"]) == (20, 40)         # dimensions swapped
    with Image.open(io.BytesIO(raw)) as out:
        assert out.size == (20, 40)
        r, g, b = out.convert("RGB").getpixel((16, 3))   # the red block is now top-right
        assert r > 200 and g < 90 and b < 90
        assert out.getexif().get(0x0112, 1) == 1         # and no stale orientation tag


def test_jpeg_with_orientation_1_is_still_kept_as_is(store):
    exif = Image.Exif()
    exif[0x0112] = 1
    jpg = store.root / "up.jpg"
    Image.new("RGB", (16, 16), (5, 5, 5)).save(jpg, "JPEG", exif=exif)
    store.add([jpg])
    (p,) = store.q("SELECT image_path FROM scan_pass")
    assert p["image_path"].endswith(".jpg")
    assert (store.data / p["image_path"]).read_bytes() == jpg.read_bytes()


def test_dry_run_changes_nothing_but_reports(store):
    (store.root / "a.pdf").write_bytes(make_pdf("a"))
    (store.root / "b.pdf").write_bytes(make_pdf("b"))
    stats = store.add([store.root], dry_run=True)
    assert stats["documents"] == 2 and sorted(stats["added"]) == [f"{store.root.name}/a",
                                                                f"{store.root.name}/b"]
    assert store.counts()["document"] == 0
    assert not (store.data / "pages").exists()
    store.add([store.root / "a.pdf"])
    again = store.add([store.root], dry_run=True)
    assert (again["documents"], again["known"]) == (1, 1)


def test_limit_stops_after_n_documents(store):
    for n in "abc":
        (store.root / f"{n}.pdf").write_bytes(make_pdf(n))
    assert store.add([store.root], limit=2)["documents"] == 2
    assert store.counts()["document"] == 2


def test_legacy_ingest_entry_point_is_add_for_one_zip(store):
    from metrikon import ingest
    z = write_zip(store.root / "z.zip", {"F/a.pdf": make_pdf("a")})
    stats = ingest.ingest(z, store.conn)
    assert stats["documents"] == 1


# --------------------------------------- the key regression: nothing is lost

def _seed_line(conn, sheet_id: str, n: int = 0, text: str | None = None) -> str:
    lid = f"{sheet_id}/l{n:03d}"
    conn.execute("INSERT INTO seg_line (id, sheet_id, ordinal, baseline, boundary, engine)"
                 " VALUES (?,?,?,?,?,?)",
                 (lid, sheet_id, n, "[[0,0],[10,0]]", "[[0,0],[10,0],[10,5],[0,5]]", "test"))
    if text is not None:
        conn.execute("INSERT INTO line_text (line_id, text, engine, routed_by) VALUES (?,?,?,?)",
                     (lid, text, "test", "fallback"))
    conn.commit()
    return lid


def test_readding_the_same_zip_and_reassembling_keeps_segmentation(store):
    from metrikon import assemble
    z = write_zip(store.root / "archive.zip", {
        "Letters/one.pdf": make_pdf("one", pages=2),
        "Receipts/two.pdf": make_pdf("two"),
    })
    store.add([z])
    sheets = [r[0] for r in store.q("SELECT id FROM sheet ORDER BY id")]
    assert len(sheets) == 3
    lines = [_seed_line(store.conn, s, 0, f"text of {s}") for s in sheets]

    again = store.add([z])
    assert again["documents"] == 0 and again["known"] == 2
    # a copy of the zip under another name, and its members as loose files, too
    copy = store.root / "copy of archive.zip"
    copy.write_bytes(z.read_bytes())
    assert store.add([copy])["documents"] == 0
    stats = assemble.apply_all(store.conn)
    assert stats["sheets"] == 0 and stats["failed"] == []

    kept = [r[0] for r in store.q("SELECT id FROM seg_line ORDER BY id")]
    assert kept == sorted(lines)
    assert store.q("SELECT COUNT(*) FROM line_text")[0][0] == 3
    assert store.counts()["sheet"] == 3


# ---- the same, but for a STITCHED sheet, end to end on the synthetic archive

LETTER = "letters/letter-manuscript"


def _clean_env(tools: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("METRIKON_")}
    env.update(METRIKON_TOOLS=str(tools), METRIKON_NO_PLUGINS="1",
               PYTHONPATH=str(REPO) + os.pathsep + env.get("PYTHONPATH", ""),
               PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8")
    return env


def _cli(env, cwd: Path, *args) -> str:
    proc = subprocess.run([sys.executable, "-m", "metrikon", *map(str, args)], cwd=cwd,
                          env=env, capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, (
        f"`metrikon {' '.join(map(str, args))}` exited {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}")
    return proc.stdout


def test_stitched_sheet_keeps_its_lines_after_readd_and_reassemble(tmp_path):
    env = _clean_env(tmp_path / "tools")
    proj = tmp_path / "archive"
    archive = tmp_path / "synthetic-archive.zip"
    gen = subprocess.run([sys.executable, "-W", "ignore", str(GENERATOR), "--out", str(archive)],
                         env=env, capture_output=True, text=True, timeout=120, check=False)
    assert gen.returncode == 0, gen.stderr

    def run(*args):
        return _cli(env, proj, *args)

    subprocess.run([sys.executable, "-m", "metrikon", "init", str(proj)], env=env,
                   cwd=tmp_path, check=True, capture_output=True)
    db_path = proj / "data" / "archive.db"

    def q(sql, params=()):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    run("add", archive)
    run("stitch")
    run("assemble")
    stitched = f"{LETTER}/s000"
    (sheet,) = q("SELECT * FROM sheet WHERE document_id = ?", (LETTER,))
    assert sheet["id"] == stitched and sheet["stitch_state"] == "confirmed"
    image = proj / "data" / sheet["image_path"]
    stamp = (image.stat().st_mtime_ns, image.stat().st_size)

    single = "receipts/1908-receipt/000"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    for sid in (stitched, single):
        _seed_line(conn, sid, 0, "kept")
    conn.close()

    # 1. add the very same archive again (and a renamed copy of it)
    out = run("add", archive)
    assert "documents added: 0" in out and "already present:  4" in out
    renamed = tmp_path / "renamed.zip"
    renamed.write_bytes(archive.read_bytes())
    assert "documents added: 0" in run("add", renamed)
    # 2. assemble again, then the whole `run` (stitch --new, assemble, ...) again
    run("assemble")
    run("run")
    run("assemble")

    lines = {r["sheet_id"]: r for r in q("SELECT l.sheet_id, t.text FROM seg_line l"
                                         " JOIN line_text t ON t.line_id = l.id")}
    assert set(lines) == {stitched, single}
    assert q("SELECT COUNT(*) n FROM document")[0]["n"] == 4
    assert q("SELECT COUNT(*) n FROM sheet")[0]["n"] == 4
    (again,) = q("SELECT * FROM sheet WHERE id = ?", (stitched,))
    assert again["stitch_state"] == "confirmed"
    members = q("SELECT scan_pass_id FROM sheet_pass WHERE sheet_id = ? ORDER BY 1", (stitched,))
    assert [m[0] for m in members] == [f"{LETTER}/000", f"{LETTER}/001"]
    # the stitched image was not rebuilt (that is what the "unchanged" skip is for)
    assert (image.stat().st_mtime_ns, image.stat().st_size) == stamp
