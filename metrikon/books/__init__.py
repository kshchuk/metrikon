"""Documentary books from the archive, rendered with Typst.

- ``biography``: a dossier per person (only what the archive holds) -> a life
  story from a language model (metrikon.cloud, JSON schema, cached by hash);
- ``person_books``: an A5 book about one person (life story, family circle,
  chronology, documents with translations, sources);
- ``lineage_books``: a documentary book of a lineage (prologue, generations,
  every member's life story, family charts);
- ``directory``: small books of people, families and events, without scans;
- ``album``: the full book of the archive (scan | transcription | translation);
- ``labels``: the books' wording per language ([archive] target_language);
- ``render``: Typst, Graphviz and scan images; ``templates/``: the Typst files.

PRIVACY: generated books, dossiers and caches describe real people, some of
whom may be alive. Everything is written under ``data/`` (git-ignored), never
into the code tree. Keep the books private and do not publish them without the
consent of the family.

The commands of this package and of the related modules (``gaps``,
``family_known``, ``gramps_extras``) are listed in :data:`COMMANDS`;
:func:`register` adds them to the argparse sub-parsers of ``metrikon.cli``.
Importing this package is cheap: no heavy dependency is loaded until a
command runs.
"""
from __future__ import annotations

import importlib

# (command, help, module, add_arguments, cmd)
COMMANDS = [
    ("person-books", "documentary books about single persons (needs [cloud] and typst)",
     "metrikon.books.person_books", "add_arguments", "cmd_person_books"),
    ("lineage-books", "documentary books of the big lineages (needs [cloud] and typst)",
     "metrikon.books.lineage_books", "add_arguments", "cmd_lineage_books"),
    ("directory", "small books (A5): people, families, events, without scans (typst)",
     "metrikon.books.directory", "add_arguments", "cmd_directory"),
    ("album", "the full book of the archive: scan | transcription | translation (typst)",
     "metrikon.books.album", "add_arguments", "cmd_album"),
    ("gaps", "archive research plan from the gaps in the genealogy",
     "metrikon.gaps", "add_arguments", "cmd_gaps"),
    ("known", "people and links known from family testimony",
     "metrikon.family_known", "add_arguments", "cmd_known"),
    ("gramps-extras", "research tasks and blog posts for Gramps Web",
     "metrikon.gramps_extras", "add_arguments", "cmd_gramps_extras"),
]


def register(sub) -> None:
    """Add every command of COMMANDS to ``sub`` (argparse sub-parsers)."""
    for name, help_, module, add_args, cmd in COMMANDS:
        m = importlib.import_module(module)
        p = sub.add_parser(name, help=help_)
        getattr(m, add_args)(p)
        p.set_defaults(fn=getattr(m, cmd))
