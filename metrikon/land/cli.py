"""``metrikon land draft | check | build``."""
from __future__ import annotations

import sys
from pathlib import Path

from ..config import DATA, cfg, path

DEFAULT_OUT = DATA / "export" / "land"


def add_arguments(p) -> None:
    sub = p.add_subparsers(dest="land_cmd", required=True, metavar="draft|check|build")
    d = sub.add_parser("draft", help="propose plots from the land facts of the archive")
    d.add_argument("--out", help="file; default data/export/land/draft.toml")
    d.add_argument("--all", action="store_true",
                   help="also documents the land file already refers to")
    c = sub.add_parser("check", help="contradictions and gaps in the land file")
    c.add_argument("--file", help="land file; default [paths] land (config/land.toml)")
    b = sub.add_parser("build", help="map page, tables and places for Gramps Web")
    b.add_argument("--file", help="land file; default [paths] land (config/land.toml)")
    b.add_argument("--out", help="folder; default data/export/land")
    b.add_argument("--lang", help="language of the page; default [archive] target_language")


def cmd_land(args) -> int:
    from .model import LandError
    try:
        return {"draft": _draft, "check": _check, "build": _build}[args.land_cmd](args)
    except LandError as exc:
        print(exc, file=sys.stderr)
        return 2


def _file(args):
    from .model import LandFile
    return LandFile(Path(args.file) if getattr(args, "file", None) else path("land"))


def _units():
    from .model import LandError
    from .units import UnitSystem
    try:
        return UnitSystem.named(str(cfg("land", "units")))
    except ValueError as exc:
        raise LandError(f"[land] {exc}") from None


def _archive():
    """The archive database, or None: a land file can also be used without one."""
    from .. import db
    return db.init() if Path(db.DB_PATH).exists() else None


def _checker(conn):
    from . import check
    rules = check.default_rules(_units(), int(cfg("archive", "year_max")))
    return check.LandChecker(rules + ([check.ArchiveDocumentsRule(conn)] if conn else []))


def _draft(args) -> int:
    from .. import db
    from .draft import DraftWriter, PlotDrafter
    kept = _file(args)
    known = kept.load().documents() if kept.exists() and not args.all else set()
    years = int(cfg("archive", "year_min")), int(cfg("archive", "year_max"))
    plots = PlotDrafter(db.init(), known, units=_units(), years=years).propose()
    out = Path(args.out) if args.out else DEFAULT_OUT / "draft.toml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(DraftWriter().to_toml(plots), encoding="utf-8")
    steps = [s for p in plots for s in p.steps]
    print(f"plots {len(plots)}, steps {len(steps)}, with doubts {sum(bool(s.check) for s in steps)}"
          f" -> {out}")
    if plots:
        print(f"next: compare each step with its scan and move what is right to {kept.path}")
    return 0


def _check(args) -> int:
    land = _file(args).load()
    found = _checker(_archive()).problems(land)
    for p in found:
        print(f"{p.level:<7} {p.where}: {p.text}")
    errors = sum(p.level == "error" for p in found)
    steps = [s for p in land.plots for s in p.steps]
    print(f"plots {len(land.plots)}, steps {len(steps)},"
          f" compared with the scan {sum(s.checked for s in steps)};"
          f" errors {errors}, warnings {len(found) - errors}")
    return 1 if errors else 0


def _exporters(lang: str | None, conn) -> list:
    from .gramps import GrampsExporter, source_titles
    from .labels import table
    from .page import CsvExporter, GeoJsonExporter, PageExporter
    labels, units = table(lang), _units()
    return [PageExporter(labels, units, cfg("land", "tiles")), CsvExporter(labels, units),
            GeoJsonExporter(units),
            GrampsExporter(labels, units, source_titles(conn), str(cfg("land", "gramps_tag")))]


def _build(args) -> int:
    from .georef import SheetWarper
    land, conn = _file(args).load(), _archive()
    errors = [p for p in _checker(None).problems(land) if p.level == "error"]
    for p in errors:
        print(f"error   {p.where}: {p.text}", file=sys.stderr)
    if errors:
        print("nothing built; fix these first (`metrikon land check`)", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else DEFAULT_OUT
    out.mkdir(parents=True, exist_ok=True)
    warper, maps = SheetWarper(out), []
    for i, sheet in enumerate(land.maps, 1):
        m = warper.warp(sheet)
        print(f"map {i}/{len(land.maps)} {m.id}: {m.width}x{m.height} px,"
              f" points off by {m.residual_m:.0f} m" + (" (unchanged)" if m.cached else ""))
        maps.append(m)
    for exporter in _exporters(args.lang, conn):
        print(f"{len(land.plots)} plots -> {exporter.export(land, maps, out)}")
    return 0
