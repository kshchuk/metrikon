"""``metrikon init``: a project folder, separate from the code.

A project is one archive::

    my-archive/
      metrikon.toml          what differs between archives (from metrikon.example.toml)
      config/router.toml     which HTR engine reads which kind of line
      data/                  database, page images, crops, exports (never in git)
      .gitignore

The project folder can be a private git repository of its own: configuration
and notes are versioned, scans and the database are not. Model weights and the
HTR/Kraken virtualenvs are shared between projects (see ``config.TOOLS``).
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .config import CODE, CONFIG_NAME

GITIGNORE = """\
# Scans, crops, the database and exports are private and large.
data/
*.db
*.db-wal
*.db-shm
.env
*.env
"""


def skeleton(name: str) -> Path:
    """A template file: packaged with the wheel, or in the source checkout."""
    packaged = Path(__file__).resolve().parent / "skeleton" / Path(name).name
    if packaged.exists():
        return packaged
    return CODE / name


def _render_config(name: str | None, languages: list[str] | None,
                   target_language: str | None) -> str:
    text = skeleton("metrikon.example.toml").read_text(encoding="utf-8")
    text = text.replace("# metrikon configuration — copy to metrikon.toml and edit.",
                        "# metrikon project configuration (created by `metrikon init`).")
    # json.dumps gives a valid TOML basic string (quotes, backslashes, unicode);
    # a function replacement keeps re.sub from reading backslashes as escapes.
    if name:
        text = re.sub(r'(?m)^name = ".*"$', lambda _: f"name = {json.dumps(name)}",
                      text, count=1)
    if languages:
        langs = ", ".join(json.dumps(x) for x in languages)
        text = re.sub(r"(?m)^languages = \[.*\]$", lambda _: f"languages = [{langs}]",
                      text, count=1)
    if target_language:
        text = re.sub(r'(?m)^target_language = ".*"$',
                      lambda _: f"target_language = {json.dumps(target_language)}",
                      text, count=1)
    return text


def init_project(folder: Path, *, name: str | None = None,
                 languages: list[str] | None = None,
                 target_language: str | None = None,
                 config_path: Path | None = None,
                 db_path: Path | None = None) -> list[str]:
    """Create (or complete) a project. Existing files are never overwritten.
    Returns what was created, for the user."""
    from . import db
    folder = folder.expanduser().resolve()
    created: list[str] = []
    folder.mkdir(parents=True, exist_ok=True)

    cfg_file = config_path or folder / CONFIG_NAME
    if not cfg_file.exists():
        cfg_file.parent.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(_render_config(name or folder.name, languages, target_language),
                            encoding="utf-8")
        created.append(str(cfg_file))

    router = folder / "config" / "router.toml"
    if not router.exists():
        router.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(skeleton("config/router.example.toml"), router)
        created.append(str(router))

    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text(GITIGNORE, encoding="utf-8")
        created.append(str(ignore))

    dbp = db_path or folder / "data" / "archive.db"
    existed = dbp.exists()
    db.init(dbp).close()
    if not existed:
        created.append(str(dbp))
    return created
