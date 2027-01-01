"""Images for Gramps Web: document pages and lines with mentions.

A Gramps source on its own has only a title — there is no way to open the
scan, an image or the text. So the GEDCOM export brings along:
- every sheet of a document as a JPEG of at most 2000 px (the source's "Media" tab);
- the line where a person is named, as a crop (media of the citation on the
  person's page);
- the original PDF of the document (media of the source), so that every fact
  leads back to the scan itself. Original PDFs are taken from the ingested zip
  archives ([gramps] source_zips) and verified against document.sha256.

Files live in data/export/gramps-media/<SUB>/ and are copied into the
gramps_media volume of the Gramps Web container (push); the GEDCOM refers to
them by the relative path <SUB>/…, which Gramps Web resolves from /app/media.
"""
from __future__ import annotations

import glob
import hashlib
import io
import shutil
import sqlite3
import subprocess
import tarfile
import zipfile
from pathlib import Path

import cv2

from .config import cfg
from .db import DATA, ROOT
from .lines import crop_line

OUT = DATA / "export" / "gramps-media"
# Folder of these files inside the Gramps Web media volume (/app/media/<SUB>).
# Configurable so that a tree published by an older setup keeps its paths:
# a different folder would add every scan and book a second time.
SUB = str(cfg("gramps", "media_subdir", "metrikon") or "metrikon").strip("/")


def book_attr() -> str:
    """The source attribute that ties a blog post to its person book
    ([gramps] book_attr). A post with the same attribute and key is replaced
    when the book is published again, so a tree moved from an earlier setup
    keeps that setup's attribute name and gets no second post."""
    return str(cfg("gramps", "book_attr", "metrikon-book") or "metrikon-book").strip()


def books_private() -> bool:
    """Whether book posts and PDFs in Gramps Web are private ([books] private,
    default true). Private records are hidden from guests and from members
    without the right to see private records; books describe real, possibly
    living people."""
    return bool(cfg("books", "private", True))


PUBLIC_BOOKS_WARNING = ("[books] private = false: book posts and PDFs are visible to every user"
                        " of the tree, guests included")

# Name of the Gramps Web container (docker compose project "gramps-web",
# service "grampsweb" -> gramps-web-grampsweb-1).
CONTAINER = cfg("gramps", "container", "gramps-web-grampsweb-1")


def sheet_file(sheet_id: str) -> str:
    return f"{SUB}/pages/{sheet_id.replace('/', '__')}.jpg"


def line_file(line_id: str) -> str:
    return f"{SUB}/lines/{line_id.replace('/', '__')}.jpg"


def _write(src: Path, dst: Path, max_side: int, quality: int = 80) -> bool:
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return True
    im = cv2.imread(str(src))
    if im is None:
        return False
    h, w = im.shape[:2]
    s = min(1.0, max_side / max(h, w))
    if s < 1:
        im = cv2.resize(im, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    dst.parent.mkdir(parents=True, exist_ok=True)
    return cv2.imwrite(str(dst), im, [cv2.IMWRITE_JPEG_QUALITY, quality])


def build(conn: sqlite3.Connection, docs: set[str], lines: set[str]) -> dict:
    """Prepare JPEGs for the sheets of documents `docs` and for lines `lines`.
    Returns {'sheets': {sheet_id: rel}, 'lines': {line_id: rel}} — only the ones
    that succeeded."""
    out = {"sheets": {}, "lines": {}}
    for sid, doc, img in conn.execute(
            "SELECT s.id, s.document_id, o.image_path FROM sheet s"
            " JOIN sheet_orientation o ON o.sheet_id = s.id ORDER BY s.document_id, s.ordinal"):
        if doc in docs and img and (DATA / img).exists():
            rel = sheet_file(sid)
            if _write(DATA / img, OUT / rel, 2000):
                out["sheets"][sid] = rel
    page: dict = {}
    for lid in sorted(lines):
        try:
            src = crop_line(conn, lid, page)
        except (KeyError, FileNotFoundError):       # no such line, or its page is not here
            continue
        rel = line_file(lid)
        if _write(src, OUT / rel, 1400, 85):
            out["lines"][lid] = rel
    return out


def pdf_file(doc_id: str) -> str:
    return f"{SUB}/pdf/{doc_id.replace('/', '__')}.pdf"


def _source_zips() -> list[Path]:
    """The ingested zip archives: [gramps] source_zips, a glob relative to the
    project folder (absolute patterns work too)."""
    pattern = cfg("gramps", "source_zips", "*.zip") or "*.zip"
    return [Path(p) for p in sorted(glob.glob(str(ROOT / pattern)))]


def pdfs(conn: sqlite3.Connection, docs: set[str]) -> dict[str, str]:
    """Original PDFs of documents `docs` from the source zip archives (SHA-256
    checked against document.sha256). Returns {document_id: rel}; without the
    zips — only those already extracted."""
    from .ingest import decode_member
    want = {d: (m, h) for d, m, h in conn.execute("SELECT id, zip_member, sha256 FROM document")
            if d in docs}
    out = {d: pdf_file(d) for d in want if (OUT / pdf_file(d)).exists()}
    # Copies kept by `metrikon add` (data/originals/) come first: they do not
    # depend on the source zip or folder still being where it was.
    for d in [d for d in want if d not in out]:
        orig = DATA / "originals" / f"{d}.pdf"
        if orig.exists() and hashlib.sha256(orig.read_bytes()).hexdigest() == want[d][1]:
            dst = OUT / pdf_file(d)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(orig, dst)
            out[d] = pdf_file(d)
    missing = {d for d in want if d not in out}
    for zp in _source_zips() if missing else []:
        with zipfile.ZipFile(zp) as z:
            members = {decode_member(i): i for i in z.infolist() if not i.is_dir()}
            for d in sorted(missing):
                m, sha = want[d]
                if m not in members:
                    continue
                data = z.read(members[m])
                if hashlib.sha256(data).hexdigest() != sha:
                    continue
                dst = OUT / pdf_file(d)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                out[d] = pdf_file(d)
        missing -= set(out)
    return out


def push() -> None:
    """Copy into the Gramps Web media volume (both containers share it) only new
    and changed files: rewriting hundreds of megabytes every time is needless
    wear on a small host's flash storage."""
    have = subprocess.run(
        ["docker", "exec", CONTAINER, "sh", "-c",
         f"cd /app/media && find {SUB} -type f -exec stat -c '%s %n' {{}} + 2>/dev/null || true"],
        capture_output=True, text=True).stdout
    sizes = {n: int(sz) for sz, n in (l.split(" ", 1) for l in have.splitlines() if " " in l)}
    new = [f for f in sorted((OUT / SUB).rglob("*")) if f.is_file()
           and sizes.get(str(f.relative_to(OUT))) != f.stat().st_size]
    if not new:
        return
    # In batches as a tar stream into the container, at idle I/O priority where available.
    nice = ["ionice", "-c3"] if shutil.which("ionice") else []
    for i in range(0, len(new), 200):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            for f in new[i:i + 200]:
                t.add(f, arcname=str(f.relative_to(OUT)))
        subprocess.run([*nice, "docker", "exec", "-i", CONTAINER, "tar", "-xf", "-",
                        "-C", "/app/media"], input=buf.getvalue(), check=True)
