"""Stages 0–1: sources (folders, PDFs, images, zips) → SQLite + page images.

Three decisions are fixed here, and all are easy to get wrong:

1. File names inside a zip written by Windows tools are stored in a legacy
   code page (CP866 for Cyrillic, CP852/CP437 elsewhere) without the UTF-8
   flag. Without decoding them, Cyrillic turns into '?????' and half of the
   archive becomes nameless. The code page is ``[ingest] zip_encoding``.

2. Scanned PDFs are often MRC composites (e.g. Acrobat's "Mixed Raster
   Content" optimisation): a background layer (with the text ERASED from it)
   and a separate posterised text layer with an SMask. Neither layer alone is
   the scan, so we render the composite, but at the native resolution of the
   embedded images, so as not to add yet another resampling on top of an
   already lossy one. ``[ingest] render_dpi`` overrides this.

3. Adding is idempotent and never destructive. A document is recognised by
   the SHA-256 of its content, so adding the same scans again (under any
   name, in any zip) is a no-op. Rows are only ever INSERTed: an earlier
   version used INSERT OR REPLACE, which with ``ON DELETE CASCADE`` silently
   deleted segmentation, transcriptions and facts of every re-ingested sheet.
   A different file whose name collides with an existing document gets a
   numbered id instead.
"""
from __future__ import annotations

import io
import re
import sqlite3
import zipfile
from collections.abc import Iterable
from pathlib import Path

import pymupdf as fitz

from .config import cfg
from .db import DATA
from .sources import SourceDoc, decode_zip_name, iter_docs
from .translit import slug

YEAR_RE = re.compile(r"\b(\d{4})\b")
# Images without a usable resolution tag (cameras write 72) are assumed to be
# scans at this resolution. It is informational: no stage scales by it.
ASSUMED_DPI = 300


def _manuscript_re() -> re.Pattern | None:
    """Words in a file name that mark a manuscript (``[ingest] manuscript_markers``)."""
    words = [w for w in (cfg("ingest", "manuscript_markers", []) or []) if w]
    if not words:
        return None
    return re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE)


def _year_hint(stem: str) -> int | None:
    """First four-digit number in the name that falls into the archive's year range."""
    lo = int(cfg("archive", "year_min"))
    hi = int(cfg("archive", "year_max"))
    for m in YEAR_RE.findall(stem):
        y = int(m)
        if lo <= y <= hi:
            return y
    return None


def decode_member(info: zipfile.ZipInfo) -> str:
    """Zip member name, decoded with ``[ingest] zip_encoding`` (see sources)."""
    return decode_zip_name(info, cfg("ingest", "zip_encoding") or "cp437")


def native_dpi(page: fitz.Page) -> tuple[int, int]:
    """DPI at which rendering matches the resolution of the embedded images.

    Returns (dpi, n_layers). Without images, 150 is a reasonable default.
    """
    images = page.get_images(full=True)
    if not images:
        return 150, 0
    doc = page.parent
    best_px = 0
    for im in images:
        try:
            info = doc.extract_image(im[0])
        except Exception:  # noqa: BLE001,S112 - a damaged embedded image is just skipped
            continue
        best_px = max(best_px, info["width"] * info["height"])
    page_area_pt = page.rect.width * page.rect.height
    if best_px == 0 or page_area_pt <= 0:
        return 150, len(images)
    # By area rather than width: pages with /Rotate 90 carry a portrait image
    # on a landscape page, and comparing widths underestimates (109 instead
    # of 150).
    dpi = round(72.0 * (best_px / page_area_pt) ** 0.5)
    return max(72, min(dpi, 1200)), len(images)


def doc_id_for(folder: str, filename: str) -> str:
    stem = Path(filename).stem if Path(filename).suffix else filename
    return f"{slug(folder)}/{slug(stem)}"


def _free_id(conn: sqlite3.Connection, base: str) -> str:
    """``base``, or ``base-2``, ``base-3``… if a different document holds it."""
    taken = {r[0] for r in conn.execute(
        "SELECT id FROM document WHERE id = ? OR id LIKE ?", (base, base + "-%"))}
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


# ------------------------------------------------------------- page writers

def _pdf_pages(raw: bytes, forced_dpi: int):
    """Per page: (bytes, ext, width, height, dpi, quality, n_layers, legacy_text)."""
    pdf = fitz.open(stream=raw, filetype="pdf")
    try:
        for pno in range(pdf.page_count):
            page = pdf[pno]
            dpi, n_layers = native_dpi(page)
            if forced_dpi:
                dpi = forced_dpi
            pix = page.get_pixmap(dpi=dpi)
            # Source-quality label: several image layers mean an MRC composite.
            quality = f"{'mrc' if n_layers > 1 else 'pdf'}-{dpi}"
            yield (pix.tobytes("png"), ".png", pix.width, pix.height, dpi, quality,
                   n_layers, page.get_text().strip() or None)
    finally:
        pdf.close()


def _image_pages(raw: bytes):
    """One image file -> pages. JPEG/PNG/WebP are kept byte for byte (no
    second lossy round); TIFF frames, other formats and photos that carry an
    EXIF rotation are stored as PNG, upright."""
    from PIL import Image, ImageOps, ImageSequence
    im = Image.open(io.BytesIO(raw))
    dpi_tag = im.info.get("dpi")
    try:
        dpi = round(float(dpi_tag[0])) if dpi_tag and float(dpi_tag[0]) >= 100 else ASSUMED_DPI
    except (TypeError, ValueError):
        dpi = ASSUMED_DPI
    rotated = im.getexif().get(0x0112, 1) not in (None, 1)
    keep = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
    if im.format in keep and getattr(im, "n_frames", 1) == 1 and not rotated:
        yield raw, keep[im.format], im.width, im.height, dpi, f"img-{dpi}", None, None
        return
    for frame in ImageSequence.Iterator(im):
        fr = ImageOps.exif_transpose(frame.copy())
        if fr.mode not in ("RGB", "L"):
            fr = fr.convert("RGB")
        buf = io.BytesIO()
        fr.save(buf, format="PNG")
        yield buf.getvalue(), ".png", fr.width, fr.height, dpi, f"img-{dpi}", None, None


# ------------------------------------------------------------------- adding

def add_document(conn: sqlite3.Connection, src: SourceDoc, *,
                 manuscript_re: re.Pattern | None = None, forced_dpi: int = 0,
                 keep_originals: bool = True) -> tuple[str, str | None, int]:
    """Add one source document. Returns (outcome, document id, passes), where
    outcome is 'added', 'known' (the same content is already present), 'empty'
    or 'unreadable: <reason>'."""
    sha = src.sha256()
    known = conn.execute("SELECT id FROM document WHERE sha256 = ?", (sha,)).fetchone()
    if known:
        return "known", known[0], 0

    raw = src.read() if src.kind == "pdf" else None
    try:
        if src.kind == "pdf":
            pages = list(_pdf_pages(raw, forced_dpi))
        else:
            pages = [pg for _, load in src.pages for pg in _image_pages(load())]
    except Exception as exc:  # noqa: BLE001 - one broken file must not stop the batch
        return f"unreadable: {exc}", None, 0
    if not pages:
        return "empty", None, 0

    doc_id = _free_id(conn, doc_id_for(src.folder, src.filename))
    out_dir = DATA / "pages" / doc_id
    out_dir.mkdir(parents=True, exist_ok=True)
    n_bytes = len(raw) if raw is not None else sum(len(load()) for _, load in src.pages)
    stem = Path(src.filename).stem if src.kind == "pdf" else src.filename
    with conn:                                    # one transaction per document
        conn.execute(
            "INSERT INTO document (id, folder, filename, zip_member, year_hint,"
            " is_manuscript_hint, n_pdf_pages, sha256, bytes, source, kind)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (doc_id, src.folder, src.filename, src.member, _year_hint(stem),
             1 if manuscript_re and manuscript_re.search(src.filename) else 0,
             len(pages), sha, n_bytes, src.origin, src.kind))
        for pno, (data, ext, w, h, dpi, quality, n_layers, legacy) in enumerate(pages):
            rel = f"pages/{doc_id}/{pno:03d}{ext}"
            (DATA / rel).write_bytes(data)
            pass_id = f"{doc_id}/{pno:03d}"
            conn.execute(
                "INSERT INTO scan_pass (id, document_id, pdf_page, width, height, dpi,"
                " image_path, n_mrc_layers, quality, legacy_text)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pass_id, doc_id, pno, w, h, dpi, rel, n_layers, quality, legacy))
            # For now every pass is a sheet of its own. The stitch stage revisits this.
            conn.execute(
                "INSERT INTO sheet (id, document_id, ordinal, image_path, stitch_state)"
                " VALUES (?,?,?,?,'single')", (pass_id, doc_id, pno, rel))
            conn.execute("INSERT INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?,?)",
                         (pass_id, pass_id))
    if keep_originals and raw is not None:
        # The project stays self-contained: Gramps media and re-renders do not
        # depend on the original zip or folder still being where it was.
        orig = DATA / "originals" / f"{doc_id}.pdf"
        orig.parent.mkdir(parents=True, exist_ok=True)
        orig.write_bytes(raw)
    return "added", doc_id, len(pages)


def add(specs: Iterable[str | Path], conn: sqlite3.Connection, *, limit: int | None = None,
        images: str = "per-folder", dry_run: bool = False, progress=None) -> dict:
    """Add every document found in ``specs`` (folders, zips, PDFs, images)."""
    manuscript_re = _manuscript_re()
    forced_dpi = int(cfg("ingest", "render_dpi") or 0)
    keep = bool(cfg("ingest", "keep_originals", True))
    stats: dict = {"documents": 0, "passes": 0, "known": 0, "skipped": [], "added": []}
    docs = iter_docs([str(s) for s in specs], images=images,
                     zip_encoding=cfg("ingest", "zip_encoding") or "cp437")
    for n, src in enumerate(docs):
        if limit is not None and n >= limit:
            break
        name = f"{src.origin}:{src.member}"
        if dry_run:
            hit = conn.execute("SELECT id FROM document WHERE sha256 = ?",
                               (src.sha256(),)).fetchone()
            if hit:
                stats["known"] += 1
            else:
                stats["documents"] += 1
                stats["added"].append(doc_id_for(src.folder, src.filename))
            continue
        outcome, doc_id, n_pass = add_document(conn, src, manuscript_re=manuscript_re,
                                               forced_dpi=forced_dpi, keep_originals=keep)
        if outcome == "added":
            stats["documents"] += 1
            stats["passes"] += n_pass
            stats["added"].append(doc_id)
        elif outcome == "known":
            stats["known"] += 1
        else:
            stats["skipped"].append((name, outcome))
        if progress:
            progress(f"{outcome.split(':')[0]:<10} {doc_id or name}")
    return stats


def ingest(zip_path: Path, conn: sqlite3.Connection, limit: int | None = None) -> dict:
    """metrikon 0.1 entry point: one zip of PDFs. Now simply :func:`add`."""
    return add([zip_path], conn, limit=limit)
