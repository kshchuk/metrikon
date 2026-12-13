"""Where scans come from: folders, PDF files, images and zip archives.

``metrikon add`` takes any mix of paths and turns each into *source
documents*: a PDF is one document; images are grouped into one document per
folder (a microfilm or a scanned book is usually a folder of frames) or, with
``images="per-file"``, one document per image. A zip archive is read like a
folder, including zips that contain more zips.

The handlers are a small registry (:func:`register`), so other kinds of
sources -- a Wikimedia Commons category, an IIIF manifest, a list of frames
found by a surname spotter -- can be added without touching the ingest code:
a handler only has to say whether it understands a spec and yield
:class:`SourceDoc` objects.
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".jp2"}
ZIP_EXT = {".zip"}
# Junk that archivers and file managers leave behind.
_SKIP_PARTS = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}


def natural_key(s: str) -> list:
    """'frame2' before 'frame10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def _skip(parts: Iterable[str]) -> bool:
    return any(p in _SKIP_PARTS or p.startswith(".") for p in parts)


@dataclass
class SourceDoc:
    """One document to add: a PDF, or an ordered group of page images."""
    folder: str                 # logical folder (part of the document id)
    filename: str               # display name: the PDF file or the image folder
    member: str                 # provenance: path inside the zip / relative path
    origin: str                 # the spec it came from (zip path, folder, URL)
    kind: str                   # 'pdf' | 'images'
    read: Callable[[], bytes] | None = None                 # PDF bytes
    pages: list[tuple[str, Callable[[], bytes]]] = field(default_factory=list)
    _sha: str | None = None

    def sha256(self) -> str:
        """Content hash: of the PDF bytes, or of the ordered page hashes.
        The same content added twice is recognised whatever its name."""
        if self._sha is None:
            if self.kind == "pdf":
                self._sha = hashlib.sha256(self.read()).hexdigest()
            else:
                h = hashlib.sha256(b"images\n")
                for _, load in self.pages:
                    h.update(hashlib.sha256(load()).hexdigest().encode() + b"\n")
                self._sha = h.hexdigest()
        return self._sha


# ---------------------------------------------------------------- grouping

def _group(entries: list[tuple[PurePosixPath, Callable[[], bytes]]], origin: str,
           root_name: str, images: str) -> Iterator[SourceDoc]:
    """PDFs and images of one container (folder tree or zip) -> documents."""
    by_dir: dict[PurePosixPath, list] = defaultdict(list)
    for rel, load in sorted(entries, key=lambda e: natural_key(str(e[0]))):
        ext = rel.suffix.lower()
        if ext in PDF_EXT:
            folder = rel.parent.name or root_name
            yield SourceDoc(folder=folder, filename=rel.name, member=str(rel),
                            origin=origin, kind="pdf", read=load)
        elif ext in IMAGE_EXT:
            by_dir[rel.parent].append((rel, load))
    for d, items in by_dir.items():
        if images == "per-file":
            for rel, load in items:
                yield SourceDoc(folder=d.name or root_name, filename=rel.name,
                                member=str(rel), origin=origin, kind="images",
                                pages=[(rel.name, load)])
        else:
            name = d.name or root_name
            parent = d.parent.name if d.name else ""
            yield SourceDoc(folder=parent or root_name, filename=name,
                            member=str(d) if d.name else ".", origin=origin,
                            kind="images", pages=[(rel.name, load) for rel, load in items])


# ---------------------------------------------------------------- handlers

class Handler:
    """A kind of source. ``match`` decides, ``docs`` yields the documents."""
    name = "base"

    def match(self, spec: str) -> bool:  # pragma: no cover - interface
        raise NotImplementedError

    def docs(self, spec: str, *, images: str, zip_encoding: str) -> Iterator[SourceDoc]:
        raise NotImplementedError  # pragma: no cover - interface


def decode_zip_name(info: zipfile.ZipInfo, encoding: str) -> str:
    """Zip member name; a legacy code page unless the UTF-8 flag (0x800) is set.

    Windows tools store names in CP866 (Cyrillic DOS) or CP437/CP852 without
    the flag; zipfile has already decoded the raw bytes as CP437, so undo that
    and decode with the code page the archiver actually used.
    """
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode(encoding or "cp437")
    except (UnicodeDecodeError, UnicodeEncodeError, LookupError):
        return info.filename


def _zip_entries(zf: zipfile.ZipFile, encoding: str, prefix: PurePosixPath, origin: str,
                 images: str, nested: list) -> list:
    entries = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        rel = prefix / decode_zip_name(info, encoding)
        if _skip(rel.parts):
            continue
        ext = rel.suffix.lower()
        if ext in ZIP_EXT:
            nested.append((rel, zf.read(info)))
        elif ext in PDF_EXT | IMAGE_EXT:
            entries.append((rel, (lambda z=zf, i=info: z.read(i))))
    return entries


class ZipHandler(Handler):
    name = "zip"

    def match(self, spec: str) -> bool:
        p = Path(spec)
        return p.is_file() and p.suffix.lower() in ZIP_EXT

    def docs(self, spec: str, *, images: str, zip_encoding: str) -> Iterator[SourceDoc]:
        import io
        path = Path(spec).resolve()
        zf = zipfile.ZipFile(path)
        nested: list = []
        entries = _zip_entries(zf, zip_encoding, PurePosixPath(), str(path), images, nested)
        yield from _group(entries, str(path), path.stem, images)
        while nested:                      # zips inside the zip, depth-first
            rel, raw = nested.pop(0)
            inner = zipfile.ZipFile(io.BytesIO(raw))
            more: list = []
            entries = _zip_entries(inner, zip_encoding, rel.with_suffix(""), str(path),
                                   images, more)
            yield from _group(entries, f"{path}!{rel}", rel.stem, images)
            nested.extend(more)


class FolderHandler(Handler):
    name = "folder"

    def match(self, spec: str) -> bool:
        return Path(spec).is_dir()

    def docs(self, spec: str, *, images: str, zip_encoding: str) -> Iterator[SourceDoc]:
        root = Path(spec).resolve()
        entries, zips = [], []
        for f in sorted(root.rglob("*"), key=lambda x: natural_key(str(x))):
            rel = f.relative_to(root)
            if not f.is_file() or _skip(rel.parts):
                continue
            ext = f.suffix.lower()
            if ext in ZIP_EXT:
                zips.append(f)
            elif ext in PDF_EXT | IMAGE_EXT:
                entries.append((PurePosixPath(rel.as_posix()), (lambda p=f: p.read_bytes())))
        yield from _group(entries, str(root), root.name, images)
        for z in zips:
            yield from ZipHandler().docs(str(z), images=images, zip_encoding=zip_encoding)


class FileHandler(Handler):
    """A single PDF or image (a multi-page TIFF is split later, at render time)."""
    name = "file"

    def match(self, spec: str) -> bool:
        p = Path(spec)
        return p.is_file() and p.suffix.lower() in PDF_EXT | IMAGE_EXT

    def docs(self, spec: str, *, images: str, zip_encoding: str) -> Iterator[SourceDoc]:
        p = Path(spec).resolve()
        load = (lambda: p.read_bytes())
        folder = p.parent.name or "root"
        if p.suffix.lower() in PDF_EXT:
            yield SourceDoc(folder=folder, filename=p.name, member=p.name, origin=str(p),
                            kind="pdf", read=load)
        else:
            yield SourceDoc(folder=folder, filename=p.name, member=p.name, origin=str(p),
                            kind="images", pages=[(p.name, load)])


_HANDLERS: list[Handler] = [ZipHandler(), FolderHandler(), FileHandler()]


def register(handler: Handler, first: bool = True) -> None:
    """Add a source kind (e.g. a URL scheme). ``first``: it is asked before
    the built-in handlers, so it can claim specs they would also accept."""
    if first:
        _HANDLERS.insert(0, handler)
    else:
        _HANDLERS.append(handler)


def handler_for(spec: str) -> Handler | None:
    return next((h for h in _HANDLERS if h.match(spec)), None)


def iter_docs(specs: Iterable[str], *, images: str = "per-folder",
              zip_encoding: str = "cp437") -> Iterator[SourceDoc]:
    """Documents of all specs, in order. Unknown specs raise ValueError."""
    if images not in ("per-folder", "per-file"):
        raise ValueError(f"images must be 'per-folder' or 'per-file', not {images!r}")
    for spec in specs:
        h = handler_for(spec)
        if h is None:
            raise ValueError(f"cannot read {spec!r}: not a folder, zip, PDF or image "
                             f"(or it does not exist)")
        yield from h.docs(spec, images=images, zip_encoding=zip_encoding)
