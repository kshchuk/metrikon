"""Rendering helpers for the books: Typst, Graphviz and scan images.

Data go to Typst as JSON (``sys.inputs``), never spliced into markup: old texts
are full of brackets, asterisks and ``#`` that would otherwise need escaping.

Typst: the ``typst`` command-line binary (``[books] typst``, default ``typst``
on PATH); the ``typst`` Python package is used when the binary is missing.
Without either, rendering stops with :class:`RenderError` and says how to
install it. Commands that call a language model check this BEFORE the first
request, so no money is spent on text that cannot be typeset.

Graphviz draws the family charts: a local ``dot`` (``[books] dot``) or, on a
host without it (a small server running Gramps Web, say), ``dot`` inside a
container named by ``[books] dot_container`` (the Gramps Web image ships
Graphviz). Without both, books are built without charts.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

from ..config import DATA, cfg

TYPST_HINT = ("Typst is not installed. Install the typst command-line tool "
              "(https://github.com/typst/typst: e.g. `brew install typst`, "
              "`cargo install --locked typst-cli`, or a release binary) or the Python package "
              "(`pip install typst`), or point [books] typst in metrikon.toml at the binary.")


class RenderError(RuntimeError):
    pass


def typst_binary() -> str | None:
    exe = str(cfg("books", "typst", "typst") or "typst")
    return shutil.which(exe) or (exe if Path(exe).is_file() else None)


def typst_available() -> bool:
    if typst_binary():
        return True
    try:
        import typst  # noqa: F401
    except ImportError:
        return False
    return True


def require_typst() -> None:
    """Raise RenderError with installation advice if nothing can compile Typst."""
    if not typst_available():
        raise RenderError(TYPST_HINT)


def compile_pdf(typ: Path, out: Path | None = None, inputs: dict | None = None,
                root: Path | None = None) -> Path:
    """Compile a Typst file into a PDF; ``inputs`` become ``sys.inputs``."""
    typ = Path(typ)
    out = Path(out) if out else typ.with_suffix(".pdf")
    root = Path(root) if root else typ.parent
    out.parent.mkdir(parents=True, exist_ok=True)
    exe = typst_binary()
    if exe:
        cmd = [exe, "compile", "--root", str(root)]
        for k, v in (inputs or {}).items():
            cmd += ["--input", f"{k}={v}"]
        cmd += [str(typ), str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise RenderError(f"typst failed on {typ.name}:\n{(r.stderr or r.stdout)[-3000:]}")
        return out
    try:
        import typst
    except ImportError:
        raise RenderError(TYPST_HINT) from None
    try:
        typst.compile(str(typ), output=str(out), root=str(root), sys_inputs=inputs or {})
    except Exception as exc:  # the package raises its own error types
        raise RenderError(f"typst failed on {typ.name}: {exc}") from exc
    return out


def template(name: str) -> Path:
    return Path(__file__).with_name("templates") / name


def install_template(name: str, out_dir: Path) -> Path:
    """Copy a template next to its data: Typst resolves paths relative to the file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / name
    dst.write_text(template(name).read_text(encoding="utf-8"), encoding="utf-8")
    return dst


# ---------- Graphviz ----------

def dot_svg(src: str, timeout: int = 120) -> tuple[str, float, float] | None:
    """Render DOT source to SVG. Returns (svg, width_pt, height_pt) or None when
    Graphviz is not available or fails (books are then built without charts)."""
    exe = shutil.which(str(cfg("books", "dot", "dot") or "dot"))
    container = str(cfg("books", "dot_container", "") or "")
    if exe:
        cmd = [exe, "-Tsvg"]
    elif container and shutil.which("docker"):
        cmd = ["docker", "exec", "-i", container, "dot", "-Tsvg"]
    else:
        return None
    try:
        r = subprocess.run(cmd, input=src, capture_output=True, text=True, timeout=timeout,
                           check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r'<svg width="([\d.]+)pt" height="([\d.]+)pt"', r.stdout)
    if r.returncode != 0 or not m:
        return None
    return r.stdout, float(m.group(1)), float(m.group(2))


def dot_label(text: str) -> str:
    return (text or "").replace("\\", "/").replace('"', "'")


# ---------- Scans ----------

def resize_image(src: Path, dst: Path, max_side: int = 1500, quality: int = 72) -> bool:
    """A JPEG of at most ``max_side`` px; skipped when ``dst`` is newer than ``src``."""
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return True
    import cv2
    im = cv2.imread(str(src))
    if im is None:
        return False
    h, w = im.shape[:2]
    s = min(1.0, max_side / max(h, w))
    if s < 1:
        im = cv2.resize(im, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    dst.parent.mkdir(parents=True, exist_ok=True)
    return bool(cv2.imwrite(str(dst), im, [cv2.IMWRITE_JPEG_QUALITY, quality]))


def sheet_source(conn: sqlite3.Connection, sheet_id: str, data: Path | None = None) -> Path | None:
    """The best image of a sheet: upright (orientation stage), stitched, or the
    first scanner pass. Paths in the database are relative to data/."""
    data = data or DATA
    cands = []
    for sql in ("SELECT image_path FROM sheet_orientation WHERE sheet_id = ?",
                "SELECT image_path FROM sheet WHERE id = ?",
                ("SELECT p.image_path FROM sheet_pass sp JOIN scan_pass p"
                 " ON p.id = sp.scan_pass_id WHERE sp.sheet_id = ? ORDER BY p.pdf_page")):
        try:
            cands += [r[0] for r in conn.execute(sql, (sheet_id,)) if r[0]]
        except sqlite3.OperationalError:      # stage not run yet: no such table
            continue
    for c in cands:
        p = Path(c) if Path(c).is_absolute() else data / c
        if p.exists():
            return p
    return None


def sheet_image(conn: sqlite3.Connection, sheet_id: str, out_root: Path,
                data: Path | None = None) -> str | None:
    """A book-sized JPEG of the sheet under ``out_root/img/``; returns the path
    relative to ``out_root`` (where the templates live) or None."""
    src = sheet_source(conn, sheet_id, data)
    if src is None:
        return None
    rel = f"img/{sheet_id.replace('/', '__')}.jpg"
    return rel if resize_image(src, out_root / rel) else None
