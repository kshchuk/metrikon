"""Documentary books about single persons, the most documented first.

For every person with at least ``[books] min_documents`` documents and a
family in the tree: life story (biography.py) -> family circle chart
(Graphviz) -> an A5 book (templates/person.typ): title page with a scan,
chapters with drop caps, quotations from the documents, the family circle, a
chronology, a gallery of documents with their translations, the sources.

What is done is remembered in ``manifest.json``: a book is rebuilt only when
the person's dossier changes. ``--publish`` also attaches the PDF to the
person's page and posts it to the blog of Gramps Web
(``deploy/gramps-web/add_book.py``, private by default); gramps_extras.py
recreates the posts after a full reload of the tree.

    metrikon person-books [--limit N] [--only "Given Surname"] [--publish]

PRIVACY: these books describe real, possibly living people. They are written
under ``data/export/books/people/`` (git-ignored); keep them private and do not
publish them anywhere without the consent of the family.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from ..config import ROOT, cfg
from ..translit import slug as _slug
from . import biography, directory, labels, render

OUT = directory.OUT
SUB = "people"
TEMPLATE = "person.typ"
ADD_BOOK = ROOT / "deploy" / "gramps-web" / "add_book.py"
MAX_GALLERY = 6
MAX_TR = 1400


def manifest_path(out: Path | None = None) -> Path:
    return (Path(out) if out else OUT) / SUB / "manifest.json"


def load_manifest(out: Path | None = None) -> dict:
    p = manifest_path(out)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def slug(name: str, key: str) -> str:
    return f"{_slug(name)}-{key}"


def media_sub() -> str:
    """Folder of metrikon's files in the Gramps Web media volume."""
    from .. import gramps_media
    return gramps_media.SUB


def media_path(previous: dict | None, pdf_name: str) -> str:
    """Where a book lives in the Gramps Web media volume. A book published
    before keeps its path, so publishing it again replaces the file and the
    post instead of adding a second media object next to the old one (also
    after a move from another setup, once its manifest was carried over and
    [gramps] media_subdir names the old folder)."""
    old = (previous or {}).get("media")
    if old and str(old).startswith(media_sub() + "/"):
        return str(old)
    return f"{media_sub()}/books/{SUB}/{pdf_name}"


def cite(d: dict) -> str:
    """'Title, year', without repeating a year already in the title."""
    y = str(d["year"]) if d["year"] else ""
    return d["title"] if not y or y in d["title"] else f"{d['title']}, {y}"


def family_dot(p: dict, by_id: dict) -> str | None:
    """Family circle: grandparents -> parents -> the person and spouses ->
    children -> grandchildren. None with fewer than two persons."""
    L = ['digraph G {', ('graph [rankdir=TB, nodesep=0.12, ranksep=0.3, splines=ortho,'
                         ' bgcolor="transparent"];'),
         ('node [shape=box, style="rounded,filled", fontname="DejaVu Sans", fontsize=8,'
          ' margin="0.06,0.03", penwidth=0.6, color="#8a5a2b"];'),
         'edge [arrowhead=none, penwidth=0.6, color="#8a7a66"];']
    seen: set[str] = set()

    def box(i, bold=False):
        if i in seen or i not in by_id:
            return i in by_id
        seen.add(i)
        q = by_id[i]
        fill = "#f3e3c7" if bold else {"M": "#e6edf3", "F": "#f5e4e6"}.get(q["sex"], "#eeeeee")
        lab = render.dot_label(q["short"]) + (f"\\n{render.dot_label(q['life'])}"
                                               if q["life"] else "")
        L.append(f'"{i}" [label="{lab}", fillcolor="{fill}"'
                 + (', penwidth=1.4' if bold else '') + '];')
        return True

    def fam(parents, kids, tag):
        f = f"f_{tag}"
        L.append(f'"{f}" [shape=point, width=0.03, label=""];')
        L.extend(f'"{x}" -> "{f}";' for x in parents)
        if len(parents) > 1:
            L.append("{rank=same; " + "; ".join(f'"{x}"' for x in parents) + "}")
        L.extend(f'"{f}" -> "{k}";' for k in kids)

    me = p["id"]
    box(me, bold=True)
    par = [x for x in p["parent_ids"] if box(x)]
    for x in par:
        gp = [g for g in by_id[x]["parent_ids"] if box(g)]
        if gp:
            fam(gp, [x], f"gp{x}")
    if par:
        fam(par, [me], "p")
    sps = [s for s in p["spouse_ids"] if box(s)]
    kids = [k for k in p["kid_ids"] if box(k)]
    if kids or sps:
        fam([me] + sps, kids, "me")
    for k in kids:
        gk = [g for g in by_id[k]["kid_ids"] if box(g)]
        if gk:
            fam([k], gk, f"k{k}")
    L.append("}")
    return "\n".join(L) if len(seen) >= 2 else None


def colophon(t: dict) -> str:
    """Neutral disclosure of how the text was made, plus the privacy notice."""
    url = str(cfg("gramps", "url", "") or "")
    return " ".join(x for x in (
        t["compiled_from"].format(archive=cfg("archive", "name", "Archive")), t["disclosure"],
        t["tree_link"].format(url=url) if url else "", t["private_notice"],
        t["made"].format(date=f"{date.today():%d.%m.%Y}")) if x)


def book_data(conn: sqlite3.Connection, p: dict, by_id: dict, text: str, used: list[dict],
              out: Path, t: dict, lang: str, name: str, data_root: Path | None = None) -> dict:
    """Everything the template needs (JSON); writes the family chart and images."""
    pid = biography.pid_of(p["id"])
    alldocs = biography.documents(conn, pid) if pid < biography.KNOWN_BASE else []
    quotes = []
    for d in used:
        line = next((ln for ln in d["lines"] if 25 <= len(ln) <= 170), None)
        if line:
            quotes.append({"text": line.strip(), "src": cite(d)})
    gallery = []
    for d in used:
        img = next((x for x in (render.sheet_image(conn, s, out, data_root) for s in d["sheets"])
                    if x), None)
        if img:
            tr = (d["tr"] or "").replace("[…]", "…")
            gallery.append({"title": d["title"], "year": str(d["year"] or t["year_unknown"]),
                            "roles": ", ".join(labels.role(t, r) for r in sorted(d["roles"])),
                            "img": img, "tr": tr[:MAX_TR] + ("…" if len(tr) > MAX_TR else ""),
                            "cite": cite(d)})
        if len(gallery) >= MAX_GALLERY:
            break
    front = {"img": gallery[0]["img"], "caption": gallery[0]["cite"]} if gallery else None
    fam = None
    src = family_dot(p, by_id)
    if src:
        fam = render.dot_svg(src)
        if fam:
            (out / SUB / f"{name}-family.svg").write_text(fam[0], encoding="utf-8")
    tl = []
    if p.get("birth_year"):
        tl.append({"date": str(p["birth_year"]), "type": labels.event_type(t, "Birth"), "doc": ""})
    tl += [{"date": (re.search(r"\d{4}", e["date"] or "") or [""])[0] or "—", "type": e["type"],
            "doc": e["doc"]} for e in p["events"]]
    years = sorted({d["year"] for d in alldocs if d["year"]})
    stats = (t["stats_docs"].format(n=len(alldocs))
             + (t["stats_years"].format(y0=years[0], y1=years[-1]) if years else "")
             if alldocs else t["stats_testimony"])
    return {
        "lang": lang, "t": t, "archive": str(cfg("archive", "name", "Archive")),
        "place": str(cfg("gedcom", "home_place", "") or ""),
        "name": p["short"], "life": p["life"],
        "sections": biography.parse_sections(text, t["life_story"]), "quotes": quotes,
        "front": front, "docs": gallery, "timeline": tl,
        "family_svg": f"{SUB}/{name}-family.svg" if fam else None,
        "family_w": fam[1] if fam else 0, "family_h": fam[2] if fam else 0,
        "sources": [cite(d) for d in sorted(alldocs, key=lambda d: (d["year"] or 9999,
                                                                     d["title"]))]
                   or [t["family_testimony"]],
        "stats": stats, "colophon": colophon(t),
    }


def build_one(conn: sqlite3.Connection, p: dict, by_id: dict, text: str, used: list[dict],
              out: Path | None = None, lang: str | None = None,
              data_root: Path | None = None) -> Path:
    out = Path(out) if out else OUT
    lang = lang or labels.language()
    t = labels.table(lang)
    (out / SUB).mkdir(parents=True, exist_ok=True)
    name = slug(p["short"], biography.person_key(conn, p["id"]))
    data = book_data(conn, p, by_id, text, used, out, t, lang, name, data_root)
    (out / SUB / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    typ = render.install_template(TEMPLATE, out)
    return render.compile_pdf(typ, out / SUB / f"{name}.pdf", {"data": f"{SUB}/{name}.json"},
                              root=out)


def publish(entry: dict, pdf: Path) -> None:
    """PDF -> Gramps Web media; a PRIVATE blog post and the PDF on the person's
    page, written straight into the Gramps database by add_book.py inside the
    container (no reindexing, so the site is not blocked; the nightly reload
    recomputes the search index)."""
    from .. import gramps_media
    dst = gramps_media.OUT / entry["media"]
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf, dst)
    gramps_media.push()
    container = gramps_media.CONTAINER
    subprocess.run(["docker", "cp", str(ADD_BOOK), f"{container}:/tmp/add_book.py"], check=True)
    # Without the semantic search model the script needs about 1 GB less memory.
    subprocess.run(["docker", "exec", "-i", container, "sh", "-c",
                    ('GRAMPSWEB_SECRET_KEY="$(cat /app/secret/secret)" '
                     'GRAMPSWEB_VECTOR_EMBEDDING_MODEL= exec nice -n 10 python /tmp/add_book.py')],
                   input=json.dumps(entry, ensure_ascii=False), text=True, check=True)


def candidates(conn: sqlite3.Connection, persons: list[dict], min_docs: int,
               only: str | None = None) -> list[tuple[int, dict]]:
    """(documents, person) of everyone who gets a book, the most documented first."""
    out = []
    for p in persons:
        if only and only not in (p["short"], p["name"]):
            continue
        if not (p["parent_ids"] or p["spouse_ids"] or p["kid_ids"]):
            continue
        n = biography.n_documents(conn, p["id"])
        if n >= min_docs or only:
            out.append((n, p))
    return sorted(out, key=lambda x: -x[0])


def queue(conn: sqlite3.Connection, limit: int | None = None, only: str | None = None,
          progress=print, client=None, publish_to_gramps: bool = False,
          ged: Path | None = None, out: Path | None = None, lang: str | None = None,
          min_docs: int | None = None, data_root: Path | None = None,
          keep: bool | None = None) -> int:
    """Build (and optionally publish) the books whose dossier changed; returns how many."""
    from .. import gramps_media
    out = Path(out) if out else OUT
    lang = lang or labels.language()
    t = labels.table(lang)
    min_docs = int(min_docs if min_docs is not None else cfg("books", "min_documents", 5))
    mini = directory.load(ged, out, lang)
    by_id = {p["id"]: p for p in mini["persons"]}
    cands = candidates(conn, mini["persons"], min_docs, only)
    man = load_manifest(out)
    done = 0
    for n, p in cands[:limit] if limit else cands:
        key = biography.person_key(conn, p["id"])
        d, _ = biography.dossier(conn, p, by_id)
        h = hashlib.sha1(f"{lang}\x00{d}".encode()).hexdigest()
        if man.get(key, {}).get("hash") == h and (out / SUB / man[key]["pdf"]).exists():
            continue
        t0 = time.time()
        bio = biography.write(conn, [p], by_id, progress=lambda *_: None, client=client,
                              lang=lang, keep=keep).get(p["id"])
        if not bio:
            progress(f"{p['short']}: no life story (the model did not answer)")
            continue
        pdf = build_one(conn, p, by_id, *bio, out=out, lang=lang, data_root=data_root)
        secs = biography.parse_sections(bio[0])
        intro = next((s["paras"][0] for s in secs if s["paras"]), "")
        title = t["post_title"].format(name=p["name"])
        # The title keeps the namesake note of the tree ("(father X, b. 1859)"):
        # otherwise two namesakes are indistinguishable in the blog.
        if p["life"] and p["life"] not in p["name"]:
            title += f", {p['life']}"
        entry = {"key": key, "gid": p["id"], "name": p["short"], "hash": h, "pdf": pdf.name,
                 "media": media_path(man.get(key), pdf.name), "title": title,
                 "private": gramps_media.books_private(), "attr": gramps_media.book_attr(),
                 "text": (intro[:700] + ("…" if len(intro) > 700 else ""))
                         + "\n\n" + t["post_text"].format(n=n)}
        if publish_to_gramps:
            publish(entry, pdf)
        man[key] = entry
        manifest_path(out).write_text(json.dumps(man, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
        done += 1
        progress(f"{p['short']}: {n} documents, {len(bio[0].split())} words, "
                 f"{pdf.stat().st_size // 1024} KB, {time.time() - t0:.0f} s"
                 + ((" -> published (private)" if entry["private"] else " -> published")
                    if publish_to_gramps else ""))
    return done


# ---------- CLI ----------

def add_arguments(p) -> None:
    """`metrikon person-books`: documentary books about single persons."""
    p.add_argument("--limit", type=int, help="at most N books in this run")
    p.add_argument("--only", help="only this person (name as in the tree)")
    p.add_argument("--min-documents", type=int,
                   help="a person gets a book from this many documents"
                        " (default [books] min_documents = 5)")
    p.add_argument("--publish", action="store_true",
                   help="also attach each book to the person in Gramps Web and post it to the"
                        " blog (as PRIVATE records; needs docker and the Gramps Web container)")
    p.add_argument("--fresh", action="store_true",
                   help="write life stories anew even with [books] keep_texts = true")
    p.add_argument("--ged", help="GEDCOM file; default: the output of `metrikon gedcom`")
    p.add_argument("--out", help="output folder; default data/export/books")


def cmd_person_books(args) -> int:
    from .. import db
    try:
        biography.require_model()          # before anything else: nothing is sent otherwise
        render.require_typst()             # no money spent on text that cannot be typeset
        biography.apply_budget()
        n = queue(db.init(), limit=args.limit, only=args.only,
                  progress=lambda m: print(m, flush=True),
                  publish_to_gramps=args.publish or bool(cfg("books", "publish", False)),
                  ged=Path(args.ged) if args.ged else None,
                  out=Path(args.out) if args.out else None, min_docs=args.min_documents,
                  keep=False if getattr(args, "fresh", False) else None)
    except (biography.Disabled, render.RenderError, directory.BooksError) as exc:
        print(exc, file=sys.stderr)
        return 2
    from .. import gramps_media
    if not gramps_media.books_private():
        print("note:", gramps_media.PUBLIC_BOOKS_WARNING)
    print(f"new books: {n}. They describe real people: keep them private.")
    return 0
