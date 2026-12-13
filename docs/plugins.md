# Plugins

A plugin is a Python package that adds commands, pipeline stages or tool checks to metrikon without changing metrikon itself. metrikon finds plugins through the `metrikon.plugins` entry-point group, so installing the package into the same environment is all it takes: `metrikon status` lists the plugin's stages, `metrikon run` runs them, and the plugin's commands work like built-in ones.

## Writing a plugin

Declare the entry point in the plugin's `pyproject.toml`. It names a function that takes the argparse sub-parsers of the `metrikon` command:

```toml
[project]
name = "metrikon-thumbnails"
dependencies = ["metrikon"]

[project.entry-points."metrikon.plugins"]
thumbnails = "metrikon_thumbnails:register"
```

The function adds commands with `add_parser` and `set_defaults(fn=...)`, stages with `metrikon.pipeline.register`, and the tools a stage needs with `metrikon.pipeline.NEEDS`:

```python
"""metrikon_thumbnails: one command and the pipeline stage that runs it."""
from metrikon import pipeline


def cmd_thumbnails(args) -> int:
    from metrikon import db          # import inside the command, not at the top
    conn = db.init()
    ...                              # resumable: skip the sheets that are done
    return 0                         # the exit code


def _pending(conn) -> int:
    """How much work is left. Cheap, 0 when done, and safe before our table exists."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'thumbnail'").fetchone():
        return conn.execute("SELECT COUNT(*) FROM sheet").fetchone()[0]
    return conn.execute("SELECT COUNT(*) FROM sheet s WHERE NOT EXISTS"
                        " (SELECT 1 FROM thumbnail t WHERE t.sheet_id = s.id)").fetchone()[0]


def _need_magick() -> str | None:
    """None when the tool is there, otherwise what is missing and where to get it."""
    import shutil
    return None if shutil.which("magick") else "ImageMagick (https://imagemagick.org)"


def register(subparsers) -> None:
    p = subparsers.add_parser("thumbnails", help="small previews of every sheet")
    p.add_argument("--size", type=int, default=256)
    p.set_defaults(fn=cmd_thumbnails)

    pipeline.NEEDS["magick"] = _need_magick
    pipeline.register(pipeline.Stage(
        "thumbnails", "small previews of every sheet", ["thumbnails"], _pending, "sheets",
        needs=("magick",)), after="classify")
```

Install it next to metrikon (`pip install -e .`) and check:

```bash
metrikon doctor        # ok    plugin thumbnails   metrikon_thumbnails:register (...)
metrikon status        # the stage is listed after classify
metrikon run --only thumbnails
```

A stage is a command line (`argv`, which `run` executes in the same process) plus `pending(conn)`, the number of units of work left. With `default=False` a stage is only run when asked for (`metrikon run --only NAME`). Without `after=` it goes to the end of the pipeline.

## What metrikon guarantees

- `register(subparsers)` is called **once per process**, after every built-in command is in place. `metrikon run` builds the command line again for each stage it runs; the commands your plugin added are carried over, so `register` never runs twice and does not need to be idempotent.
- The plugin module is imported by **every** `metrikon` command, including `metrikon job claim`, whose output a worker parses. Keep the import cheap and silent: import heavy libraries inside your commands, and print nothing at import time.
- A plugin that fails (an import error, an exception in `register`, a command name that is already taken) does not break metrikon. One warning line goes to stderr, everything the plugin registered before failing is taken back, and the rest of metrikon and the other plugins keep working. `metrikon doctor -v` shows the traceback.
- `METRIKON_NO_PLUGINS=1` starts metrikon without any plugin, to tell whether a problem comes from one.

New kinds of input (a URL scheme, an archive's own export format) are a separate extension point: a handler registered with `metrikon.sources.register`, which a plugin can call from its `register` as well.
