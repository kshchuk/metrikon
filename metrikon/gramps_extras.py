"""Gramps Web beyond the tree: home person, research tasks and blog posts.

GEDCOM carries no tags, so what Gramps Web shows outside the tree goes into a
separate ``data/export/gramps-extras.json``, which
``deploy/gramps-web/sync_tree.py`` writes into the Gramps database after
every import (``deploy/gramps-web/reimport.sh`` picks it up):

- ``home``: the home person for reports and charts ([gedcom] home_person);
- ``tasks`` (tag ToDo in Gramps Web): the archive research plan (gaps.py),
  priority by distance from the root person, contradictions first;
- ``blog`` (tag Blog): about the archive, how to read the tree, the family
  through time, and one post per book (directory, lineage books, person books,
  the full album) with the PDF attached. The PDFs are copied into the Gramps
  media folder (gramps_media.push moves only what changed).

Every post that carries a book, and the PDF itself, is marked
``"private": true`` unless ``[books] private = false``: the books describe
real, possibly living people and must never become public by default.
Research tasks are always private. ``sync_tree.py`` sets the Gramps privacy
flag on such sources, notes and media.

    metrikon gramps-extras
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from collections import Counter
from pathlib import Path

from .books import labels
from .config import DATA, cfg

OUT = DATA / "export" / "gramps-extras.json"
# Gramps Web priority: 0 very low ... 4 very high. Close family first.
PRIO = {0: 3, 1: 3, 2: 2}


def tasks(conn: sqlite3.Connection, t: dict, progress=print) -> list[dict]:
    from . import gaps
    try:
        st = gaps.plan(conn, lang=None)
    except LookupError as exc:
        progress(f"no research tasks: {exc}")
        return []
    out = []
    if st["conflict_list"]:
        out.append({"title": t["task_conflicts_title"], "priority": 4, "private": True,
                    "text": t["task_conflicts_text"] + "\n\n"
                            + "\n".join("• " + c.replace("**", "") for c in st["conflict_list"])})
    for r in st["rows"]:
        if not r["todo"]:
            continue
        what = ", ".join(dict.fromkeys(t["task_kinds"].get(x["kind"], x["kind"])
                                       for x in r["todo"]))
        out.append({"title": t["task_title"].format(name=r["name"], what=what),
                    "priority": PRIO.get(r["distance"], 1), "private": True,
                    "text": t["task_known"].format(known="; ".join(r["known"]).rstrip("."))
                            + "\n" + t["task_written"].format(names="; ".join(r["names"]))
                            + "\n\n" + "\n".join(f"• {x['text']}" for x in r["todo"])
                            + "\n\n" + t["task_distance"].format(root=st["root"],
                                                                 n=r["distance"])})
    return out


def blog(mini: dict, t: dict) -> list[dict]:
    """General posts: about the archive, how to read the tree, the family through time."""
    from .books.album import period_of, periods
    st = mini["stats"]
    archive = str(cfg("archive", "name", "Archive"))
    pers = periods()
    groups: dict[str, list] = {}
    keys: dict[str, int] = {}
    for e in mini["chronicle"]:
        name, years, key = period_of(e["y"], pers, t)
        label = f"{name} ({years})" if years and years not in name else name
        groups.setdefault(label, []).append(e)
        keys[label] = key
    lines = []
    for label in sorted(groups, key=keys.get):
        evs = groups[label]
        k = Counter(e["type"] for e in evs)
        people = Counter(w for e in evs for w in e["who"])
        lines.append(t["blog_time_period"].format(
            period=label, n=len(evs),
            kinds=", ".join(f"{x.lower()} {n}" for x, n in k.most_common(5)),
            people=", ".join(p for p, _ in people.most_common(5))))
    roots = ", ".join(r["name"] for r in mini["roots"][:6])
    return [
        {"title": t["blog_about_title"].format(archive=archive),
         "text": t["blog_about_text"].format(archive=archive, **st)},
        {"title": t["blog_howto_title"], "text": t["blog_howto_text"]},
        {"title": t["blog_time_title"],
         "text": "\n\n".join(x for x in (t["blog_time_roots"].format(roots=roots) if roots else "",
                                         *lines, t["blog_time_more"]) if x)},
    ]


def books(t: dict, books_dir: Path | None = None) -> list[dict]:
    """A private post per book that exists, with the PDF attached."""
    from . import gramps_media
    from .books import directory, person_books
    from .translit import slug
    src_dir = Path(books_dir) if books_dir else directory.OUT
    private = gramps_media.books_private()
    posts = []

    def post(fn: str, title: str, text: str) -> None:
        src = src_dir / fn
        if not src.exists():
            return
        rel = f"{gramps_media.SUB}/books/{fn}"
        dst = gramps_media.OUT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            shutil.copy2(src, dst)
        mb = src.stat().st_size / 2**20
        size = f"{mb:.0f} MB" if mb >= 1 else f"{src.stat().st_size // 1024} KB"
        posts.append({"title": title, "text": text + "\n\n" + t["post_file"], "private": private,
                      "media": [{"path": rel, "title": f"{title} (PDF, {size})",
                                 "mime": "application/pdf", "private": private}]})

    post("directory.pdf", t["post_directory_title"], t["post_directory_text"])
    lineages = []
    for f in sorted(src_dir.glob("directory-*.json")):
        if f.stem == "directory-unattached":
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        lineages.append((len(d.get("persons", [])), f.stem.removeprefix("directory-"), d))
    for _, sl, d in sorted(lineages, key=lambda x: -x[0]):
        surname = next((p["surname"] for p in d["persons"] if slug(p["surname"]) == sl), sl)
        # the documentary book of a lineage goes before its directory
        lt = t["lineage_title"].format(surname=surname)
        post(f"lineage-{sl}.pdf", t["lineage_post_title"].format(title=lt),
             t["lineage_post_text"].format(surname=surname))
        post(f"directory-{sl}.pdf", t["post_lineage_dir_title"].format(surname=surname),
             t["post_lineage_dir_text"].format(intro=d.get("intro", ""), n=len(d["persons"])))
    post("directory-unattached.pdf", t["post_unattached_title"], t["unattached_intro"])
    # Person books (person_books.py): so they survive a full reload of the tree.
    for e in person_books.load_manifest(src_dir).values():
        posts.append({"title": e["title"], "text": e["text"], "private": private,
                      "attrs": [[gramps_media.book_attr(), e["key"]]],
                      "media": [{"path": e["media"], "title": e["title"] + " (PDF)",
                                 "mime": "application/pdf", "private": private}]})
    post("album.pdf", t["post_album_title"], t["post_album_text"])
    return posts


def home() -> dict | None:
    """[gedcom] home_person "Given Surname [year]" -> {"given", "surname", "birth"}."""
    words = str(cfg("archive", "home_person", "") or cfg("gedcom", "home_person", "")
                or "").split()
    if not words:
        return None    # sync_tree.py takes the first person of the GEDCOM (the home person)
    year = int(words[-1]) if words[-1].isdigit() else None
    names = words[:-1] if year else words
    return {"given": names[0] if names else "", "surname": " ".join(names[1:]), "birth": year}


def build(conn: sqlite3.Connection, out: Path | None = None, progress=print,
          ged: Path | None = None, books_dir: Path | None = None) -> Path:
    from .books import directory
    t = labels.table()
    out = Path(out) if out else OUT
    try:
        mini = directory.load(ged)
    except directory.BooksError as exc:
        progress(f"no tree yet ({exc}): no blog posts about the tree")
        mini = None
    data: dict = {"tasks": tasks(conn, t, progress),
                  "blog": (blog(mini, t) if mini else []) + books(t, books_dir)}
    h = home()
    if h:
        data["home"] = h
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    progress(f"tasks {len(data['tasks'])}, blog posts {len(data['blog'])} -> {out}")
    return out


def add_arguments(p) -> None:
    """`metrikon gramps-extras`: research tasks and blog posts for Gramps Web."""
    p.add_argument("--out", help="file; default data/export/gramps-extras.json")


def cmd_gramps_extras(args) -> int:
    from . import db
    build(db.init(), Path(args.out) if args.out else None, progress=lambda m: print(m, flush=True))
    from . import gramps_media
    if gramps_media.books_private():
        print("Load with deploy/gramps-web/reimport.sh [--extras-only]. Book posts are marked private.")
    else:
        print("Load with deploy/gramps-web/reimport.sh [--extras-only].")
        print("note:", gramps_media.PUBLIC_BOOKS_WARNING)
    return 0
