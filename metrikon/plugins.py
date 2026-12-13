"""Plugins: other packages extend metrikon without patching it.

A plugin is an entry point in the ``metrikon.plugins`` group that names a
function taking the argparse sub-parsers of the ``metrikon`` command::

    # the plugin's pyproject.toml
    [project.entry-points."metrikon.plugins"]
    myplugin = "myplugin:register"

    # myplugin/__init__.py
    def register(subparsers) -> None:
        p = subparsers.add_parser("my-cmd", help="...")
        p.set_defaults(fn=cmd_my)                          # a command
        pipeline.register(pipeline.Stage(...), after="segment")   # a stage
        pipeline.NEEDS["my-tool"] = check_my_tool          # a tool a stage needs

Each plugin is imported and its function called once per process, after the
built-in commands are in place. ``metrikon run`` builds the command line again
for every stage it runs; the commands a plugin added the first time are put
into every later command line, so ``register`` never runs twice and needs not
be idempotent.

A plugin that fails (import error, exception in ``register``, a command name
that is already taken) does not break metrikon: one warning line goes to
stderr, everything it registered before failing is taken back, and the rest
of metrikon and the other plugins keep working. ``metrikon doctor`` lists
every plugin with its state. ``METRIKON_NO_PLUGINS=1`` loads none.
"""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

GROUP = "metrikon.plugins"
DISABLE_ENV = "METRIKON_NO_PLUGINS"


@dataclass
class Plugin:
    name: str                       # entry point name
    target: str                     # "module:function"
    dist: str = ""                  # "package 1.2.3" that provides it, if known
    error: str | None = None        # one line; None when it loaded
    trace: list[str] = field(default_factory=list)
    commands: dict[str, argparse.ArgumentParser] = field(default_factory=dict)
    stages: list[str] = field(default_factory=list)
    _helps: list = field(default_factory=list, repr=False)   # argparse help rows

    @property
    def ok(self) -> bool:
        return self.error is None


_loaded: list[Plugin] | None = None


def disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip() not in ("", "0")


def _entry_points() -> list:
    from importlib.metadata import entry_points
    return sorted(entry_points(group=GROUP), key=lambda ep: ep.name)


def installed() -> list:
    """Entry points of the group, whether loaded or not (sorted by name)."""
    return _entry_points()


def load(sub=None) -> list[Plugin]:
    """Load every plugin once per process; with ``sub``, give it their commands.

    ``sub`` is the ``add_subparsers()`` action of the ``metrikon`` parser. The
    first call imports the plugins and calls them with it (or with a scratch
    one when ``sub`` is None); later calls only put the commands they added
    into the new ``sub``. Returns every plugin with its state.
    """
    global _loaded
    if _loaded is None:
        _loaded = []
        if not disabled():
            target = sub if sub is not None else _scratch()
            for ep in _entry_points():
                _loaded.append(_load_one(ep, target))
    elif sub is not None:
        for plugin in _loaded:
            if plugin.ok:
                _attach(plugin, sub)
    return _loaded


def _scratch():
    return argparse.ArgumentParser(prog="metrikon").add_subparsers(prog="metrikon")


def _dist(ep) -> str:
    try:
        d = ep.dist
        return f"{d.name} {d.version}" if d is not None else ""
    except Exception:
        return ""


def _load_one(ep, sub) -> Plugin:
    from . import pipeline
    plugin = Plugin(ep.name, ep.value, _dist(ep))
    commands, helps = dict(sub.choices), list(_help_rows(sub))
    stages, needs = list(pipeline.STAGES), dict(pipeline.NEEDS)
    try:
        fn: Callable = ep.load()
        fn(sub)
    except (Exception, SystemExit) as exc:
        # Take back whatever it registered before failing.
        for name in [n for n in sub.choices if n not in commands]:
            del sub.choices[name]
        rows = _help_rows(sub)
        rows[:] = helps
        pipeline.STAGES[:] = stages
        pipeline.NEEDS.clear()
        pipeline.NEEDS.update(needs)
        msg = " ".join(f"{type(exc).__name__}: {exc}".split())
        plugin.error = msg[:200]
        plugin.trace = traceback.format_exc().rstrip().splitlines()
        print(f"metrikon: plugin {ep.name!r} ({ep.value}) failed, skipped: {plugin.error}",
              file=sys.stderr, flush=True)
        return plugin
    plugin.commands = {n: p for n, p in sub.choices.items() if n not in commands}
    plugin._helps = _help_rows(sub)[len(helps):]
    have = {s.name for s in stages}
    plugin.stages = [s.name for s in pipeline.STAGES if s.name not in have]
    return plugin


def _help_rows(sub) -> list:
    # The rows of `metrikon --help`: argparse keeps them in a private list. Without
    # it (another Python), plugin commands still work, they are only not listed.
    rows = getattr(sub, "_choices_actions", None)
    return rows if isinstance(rows, list) else []


def _attach(plugin: Plugin, sub) -> None:
    for name, parser in plugin.commands.items():
        sub.choices.setdefault(name, parser)
    rows = _help_rows(sub)
    rows.extend(h for h in plugin._helps if h not in rows)


def describe(plugin: Plugin) -> str:
    """One line: what the plugin added, or why it failed."""
    if not plugin.ok:
        return f"{plugin.target}: {plugin.error}"
    parts = [plugin.target]
    if plugin.dist:
        parts[0] += f" ({plugin.dist})"
    if plugin.commands:
        parts.append(f"commands {', '.join(sorted(plugin.commands))}")
    if plugin.stages:
        parts.append(f"stages {', '.join(plugin.stages)}")
    return "; ".join(parts) if len(parts) > 1 else f"{parts[0]}; adds nothing"


def _reset() -> None:
    """Forget the loaded plugins (tests only)."""
    global _loaded
    _loaded = None
