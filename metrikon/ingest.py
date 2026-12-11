"""Stages 0–1: zip → SQLite + page images.

Two decisions are fixed here, and both are easy to get wrong:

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
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import zipfile
from pathlib import Path

import fitz

from .config import cfg
from .db import DATA
from .translit import slug

YEAR_RE = re.compile(r"\b(\d{4})\b")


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
    """Zip member name; legacy code page unless the UTF-8 flag (0x800) is set."""
    if info.flag_bits & 0x800:
        return info.filename
    enc = cfg("ingest", "zip_encoding") or "cp437"
    try:
        # zipfile has already decoded the raw bytes as CP437; undo that and
        # decode them with the code page the archiver actually used.
        return info.filename.encode("cp437").decode(enc)
    except (UnicodeDecodeError, UnicodeEncodeError, LookupError):
        return info.filename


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
        except Exception:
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
    stem = Path(filename).stem
    return f"{slug(folder)}/{slug(stem)}"


def ingest(zip_path: Path, conn: sqlite3.Connection, limit: int | None = None) -> dict:
    pages_dir = DATA / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    manuscript_re = _manuscript_re()
    forced_dpi = int(cfg("ingest", "render_dpi") or 0)

    zf = zipfile.ZipFile(zip_path)
    members = [i for i in zf.infolist() if not i.is_dir()
               and decode_member(i).lower().endswith(".pdf")]
    members.sort(key=decode_member)
    if limit:
        members = members[:limit]

    seen_ids: dict[str, int] = {}
    stats = {"documents": 0, "passes": 0, "skipped": []}

    for info in members:
        name = decode_member(info)
        parts = name.split("/")
        folder = parts[-2] if len(parts) >= 2 else "root"
        filename = parts[-1]

        base = doc_id_for(folder, filename)
        # Slug collisions (e.g. 'Register' and 'Register_1') get a suffix.
        if base in seen_ids:
            seen_ids[base] += 1
            doc_id = f"{base}-{seen_ids[base]}"
        else:
            seen_ids[base] = 0
            doc_id = base

        raw = zf.read(info.filename)
        sha = hashlib.sha256(raw).hexdigest()

        try:
            pdf = fitz.open(stream=raw, filetype="pdf")
        except Exception as exc:
            stats["skipped"].append((name, str(exc)))
            continue

        conn.execute(
            "INSERT OR REPLACE INTO document "
            "(id, folder, filename, zip_member, year_hint, is_manuscript_hint,"
            " n_pdf_pages, sha256, bytes) VALUES (?,?,?,?,?,?,?,?,?)",
            (doc_id, folder, filename, info.filename,
             _year_hint(Path(filename).stem),
             1 if manuscript_re and manuscript_re.search(filename) else 0,
             pdf.page_count, sha, len(raw)),
        )

        out_dir = pages_dir / doc_id
        out_dir.mkdir(parents=True, exist_ok=True)

        for pno in range(pdf.page_count):
            page = pdf[pno]
            dpi, n_layers = native_dpi(page)
            if forced_dpi:
                dpi = forced_dpi
            pix = page.get_pixmap(dpi=dpi)
            rel = f"pages/{doc_id}/{pno:03d}.png"
            pix.save(DATA / rel)

            # Source-quality label: several image layers mean an MRC composite.
            quality = f"{'mrc' if n_layers > 1 else 'pdf'}-{dpi}"
            pass_id = f"{doc_id}/{pno:03d}"
            conn.execute(
                "INSERT OR REPLACE INTO scan_pass "
                "(id, document_id, pdf_page, width, height, dpi, image_path,"
                " n_mrc_layers, quality, legacy_text) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pass_id, doc_id, pno, pix.width, pix.height, dpi, rel,
                 n_layers, quality, page.get_text().strip() or None),
            )

            # For now every pass is a sheet of its own. The stitch stage revisits this.
            sheet_id = pass_id
            conn.execute(
                "INSERT OR REPLACE INTO sheet (id, document_id, ordinal, image_path,"
                " stitch_state) VALUES (?,?,?,?,'single')",
                (sheet_id, doc_id, pno, rel),
            )
            conn.execute(
                "INSERT OR REPLACE INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?,?)",
                (sheet_id, pass_id),
            )
            stats["passes"] += 1

        pdf.close()
        stats["documents"] += 1
        conn.commit()

    return stats
