"""Build a small synthetic archive to try the pipeline without real scans.

Writes ``examples/synthetic-archive.zip`` with a few fictitious documents that
exercise the early stages:

* ``Metrical extracts/1898 extract.pdf`` — a ruled printed form with a
  handwritten-looking entry (template clustering, classification);
* ``Receipts/1908 receipt.pdf`` and ``Receipts/1909 receipt.pdf`` — two copies
  of the same printed receipt form (template clustering);
* ``Letters/letter (manuscript).pdf`` — a large sheet scanned in two
  overlapping passes (stitching).

File names inside the zip are encoded in CP866 without the UTF-8 flag, the
way old Windows archivers wrote them, so ingest's decoding is exercised too.
All names, places and text are invented.

Usage::

    python examples/make_synthetic_archive.py [--out examples/synthetic-archive.zip]
"""
from __future__ import annotations

import argparse
import io
import random
import zipfile
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
DPI = 150


def _font(size: int, italic: bool = False) -> ImageFont.ImageFont:
    names = (["DejaVuSerif-Italic.ttf", "Times New Roman Italic.ttf", "Georgia Italic.ttf"]
             if italic else ["DejaVuSerif.ttf", "Times New Roman.ttf", "Georgia.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _paper(w: int, h: int, seed: int) -> Image.Image:
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h), (236, 228, 208))
    d = ImageDraw.Draw(img)
    for _ in range(w * h // 900):  # foxing and fibre noise
        x, y = rnd.randrange(w), rnd.randrange(h)
        c = rnd.randrange(200, 230)
        d.point((x, y), fill=(c, c - 8, c - 25))
    return img


def _handwriting(d: ImageDraw.ImageDraw, xy, text: str, size: int, seed: int) -> None:
    """Slightly jittered italic text: not real handwriting, but not print either."""
    rnd = random.Random(seed)
    x, y = xy
    f = _font(size, italic=True)
    for ch in text:
        d.text((x, y + rnd.randint(-2, 2)), ch, font=f, fill=(40, 32, 60))
        x += d.textlength(ch, font=f) + rnd.uniform(-0.5, 1.2)


def metrical_form(seed: int) -> Image.Image:
    w, h = 1240, 1754  # A4 at 150 dpi
    img = _paper(w, h, seed)
    d = ImageDraw.Draw(img)
    d.text((w // 2 - 330, 90), "EXTRACTUS EX LIBRO NATORUM", font=_font(40), fill=(20, 20, 20))
    d.text((w // 2 - 170, 150), "Parochia Example Village", font=_font(28), fill=(20, 20, 20))
    cols = [80, 230, 420, 700, 960, 1160]
    heads = ["Annus", "Nomen", "Parentes", "Patrini", "Obstetrix"]
    top, bottom = 240, 1500
    for x in cols:
        d.line([(x, top), (x, bottom)], fill=(30, 30, 30), width=3)
    for y in (top, top + 70, bottom):
        d.line([(cols[0], y), (cols[-1], y)], fill=(30, 30, 30), width=3)
    for x, t in zip(cols, heads):
        d.text((x + 12, top + 20), t, font=_font(24), fill=(20, 20, 20))
    entry = [("1898", 0), ("Joannes", 1), ("Petrus Nowak", 2), ("Paulus Kowal", 3), ("Maria", 4)]
    for i, (t, c) in enumerate(entry):
        _handwriting(d, (cols[c] + 14, top + 110), t, 30, seed + i)
    _handwriting(d, (cols[2] + 14, top + 160), "et Anna", 30, seed + 9)
    _handwriting(d, (cols[3] + 14, top + 160), "Agricola", 30, seed + 10)
    d.text((780, 1580), "Parochus loci", font=_font(26), fill=(20, 20, 20))
    _handwriting(d, (760, 1630), "Thomas Example", 32, seed + 11)
    return img.filter(ImageFilter.GaussianBlur(0.6))


def receipt_form(year: int, amount: str, seed: int) -> Image.Image:
    w, h = 1240, 600
    img = _paper(w, h, seed)
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, w - 40, h - 40], outline=(30, 30, 30), width=4)
    d.text((70, 60), "POKWITOWANIE  /  QUITTUNG", font=_font(36), fill=(20, 20, 20))
    for i, label in enumerate(["Od / Von:", "Kwota / Betrag:", "Data / Datum:"]):
        y = 170 + i * 110
        d.text((70, y), label, font=_font(28), fill=(20, 20, 20))
        d.line([(340, y + 40), (w - 80, y + 40)], fill=(30, 30, 30), width=2)
    _handwriting(d, (360, 165), "Jan Nowak", 34, seed)
    _handwriting(d, (360, 275), amount, 34, seed + 1)
    _handwriting(d, (360, 385), f"12. III. {year}", 34, seed + 2)
    return img.filter(ImageFilter.GaussianBlur(0.6))


def big_letter(seed: int) -> Image.Image:
    w, h = 2000, 1500
    img = _paper(w, h, seed)
    d = ImageDraw.Draw(img)
    text = ("Dear brother, we write to tell you that the harvest this year was good "
            "and the new roof on the barn is finished. Mother sends her greetings "
            "and asks when you will come home from the city. The children are well "
            "and go to school in Example Village every day.").split()
    x, y, line = 120, 140, 0
    for word in text:
        wl = len(word) * 26
        if x + wl > w - 120:
            x, y, line = 120, y + 90, line + 1
        _handwriting(d, (x, y), word, 44, seed + line * 31 + x)
        x += wl + 30
    return img.filter(ImageFilter.GaussianBlur(0.7))


def two_passes(img: Image.Image, overlap: float = 0.3) -> list[Image.Image]:
    """Two scanner passes of a sheet wider than the glass, overlapping by `overlap`."""
    w, h = img.size
    cut = int(w * (0.5 + overlap / 2))
    left = img.crop((0, 0, cut, h))
    right = img.crop((w - cut, 0, w, h)).rotate(0.6, expand=False, fillcolor=(236, 228, 208))
    return [left, right]


def pdf_of(images: list[Image.Image]) -> bytes:
    doc = fitz.open()
    for im in images:
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85)
        wpt, hpt = im.width * 72 / DPI, im.height * 72 / DPI
        page = doc.new_page(width=wpt, height=hpt)
        page.insert_image(page.rect, stream=buf.getvalue())
    return doc.tobytes()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(HERE / "synthetic-archive.zip"))
    a = ap.parse_args()

    docs = {
        "Metrical extracts/1898 extract.pdf": pdf_of([metrical_form(1)]),
        "Receipts/1908 receipt.pdf": pdf_of([receipt_form(1908, "3 fl. 20 kr.", 2)]),
        "Receipts/1909 receipt.pdf": pdf_of([receipt_form(1909, "4 fl. 05 kr.", 3)]),
        "Letters/letter (manuscript).pdf": pdf_of(two_passes(big_letter(4))),
    }
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in docs.items():
            info = zipfile.ZipInfo(name)
            # CP866 bytes without the UTF-8 flag (bit 11), as legacy archivers did.
            info.filename = name.encode("cp866").decode("cp437")
            info.flag_bits &= ~0x800
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    print(f"wrote {out} ({len(docs)} documents)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
