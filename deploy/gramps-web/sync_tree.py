"""Inside the Gramps Web container: reload the tree from a GEDCOM file without an API login.

    docker exec gramps-web-grampsweb-1 python /tmp/sync_tree.py \
        /tmp/metrikon.ged [/tmp/gramps-extras.json] [--force] [--no-index] [--extras-only]

(see reimport.sh, which also sets GRAMPSWEB_SECRET_KEY). Uses the same
functions Gramps Web's celery tasks call (delete everything, import, indexes),
plus what GEDCOM cannot carry:
- the home person for reports and charts: from the extras file ("home":
  {"given", "surname", "birth"}), otherwise the first person in the GEDCOM
  (metrikon's export writes the home person first);
- optional research tasks (tag ToDo) and blog posts (tag Blog) from the
  extras file: {"tasks": [{"title", "text", "priority"}],
  "blog": [{"title", "text", "attrs": [[k, v]], "media": [{"path", "title", "mime"}]}]}.
  Tasks, posts and their media are private unless an entry says "private": false.
The container has a CPU ceiling (docker-compose.yml), so this process cannot
overload a small host either.
"""
import json
import re
import shutil
import sqlite3
import sys
import time
import warnings

warnings.filterwarnings("ignore")

from gramps.gen.db import DbTxn
from gramps.gen.lib import Media, MediaRef, Note, NoteType, Source, SrcAttribute, StyledText, Tag
from gramps_webapi.api.resources.delete import delete_all_objects
from gramps_webapi.api.resources.util import run_import
from gramps_webapi.api.tasks import _search_reindex_full, _search_reindex_incremental
from gramps_webapi.api.util import close_db, get_db_outside_request, update_usage_people
from gramps_webapi.app import create_app
from gramps_webapi.dbmanager import WebDbManager

# Every transaction of metrikon's own scripts starts with this prefix; any other
# one after the last full reload is a manual edit made in Gramps Web.
MARK = "metrikon:"
RELOADED = f"{MARK} home person, tasks, blog"   # the last transaction of a full reload
CLEARED = f"{MARK} replace tasks and blog"      # the first one of an --extras-only run
EDITS_FILE = "/app/media/metrikon-manual-edits.json"

flags = {a for a in sys.argv[1:] if a.startswith("--")}
paths = [a for a in sys.argv[1:] if not a.startswith("--")]
ged = paths[0]
extras = {"tasks": [], "blog": []}
if len(paths) > 1:
    extras.update(json.load(open(paths[1], encoding="utf-8")))


def step(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def tag(db, trans, name):
    t = db.get_tag_from_name(name)
    if t is None:
        t = Tag()
        t.set_name(name)
        db.add_tag(t, trans)
    return t.handle


def source(db, trans, title, text, tag_handle, note_type, attrs=(), media=(),
           private=True):
    """A task or a blog post. Private unless the entry says "private": false:
    they are built from documents about real, possibly living people, and a
    private object is hidden from guests and from members without the right to
    see private records."""
    n = Note()
    n.set_privacy(private)
    n.set_styledtext(StyledText(text))
    n.set_type(note_type)
    n.add_tag(tag_handle)
    db.add_note(n, trans)
    s = Source()
    s.set_privacy(private)
    s.set_title(title)
    s.add_note(n.handle)
    s.add_tag(tag_handle)
    for m in media:          # post attachments: path relative to /app/media
        o = Media()
        o.set_privacy(m.get("private", private))
        o.set_path(m["path"])
        o.set_mime_type(m.get("mime", "application/pdf"))
        o.set_description(m["title"])
        o.add_tag(tag_handle)
        db.add_media(o, trans)
        r = MediaRef()
        r.set_privacy(m.get("private", private))
        r.set_reference_handle(o.handle)
        s.add_media_reference(r)
    for k, v in attrs:
        a = SrcAttribute()
        a.set_type(k)
        a.set_value(str(v))
        s.add_attribute(a)
    db.add_source(s, trans)


def manual_edits(tree_dir):
    """People's edits in Gramps Web since the last full reload; a reload would destroy them.

    Counted from the reload, not from metrikon's latest transaction: a book or
    a plot published in between must not hide the edits made before it."""
    u = sqlite3.connect(f"file:{tree_dir}/undo.db?mode=ro", uri=True)
    # Up to 0.3.0 an --extras-only run ended with the same description as a reload.
    last = u.execute(
        "SELECT MAX(id) FROM transactions t WHERE description = ? AND ? IS NOT"
        " (SELECT description FROM transactions WHERE id < t.id ORDER BY id DESC LIMIT 1)",
        (RELOADED, CLEARED)).fetchone()[0] or 0
    rows = u.execute(
        "SELECT t.id, t.description, t.first, t.last, cn.user_id FROM transactions t"
        " JOIN connections cn ON cn.id = t.connection_id WHERE t.id > ?"
        " AND t.description NOT LIKE ? ORDER BY t.id", (last, MARK + "%")).fetchall()
    out = []
    for tid, desc, first, lastc, user in rows:
        ch = u.execute("SELECT obj_class, trans_type, obj_handle, old_json, new_json FROM changes"
                       " WHERE id BETWEEN ? AND ?", (first, lastc)).fetchall() if first is not None else []
        out.append({"id": tid, "description": desc, "user_id": user,
                    "changes": [dict(zip(("class", "type", "handle", "old", "new"), c)) for c in ch]})
    return out


def wal(paths):
    """WAL journal: while the script writes (import, indexes) the site reads the
    last committed state instead of failing with "database is locked" (HTTP 500s
    during a reload). The mode is stored in the database file; if someone is
    writing right now, it is tried again next time."""
    for p in paths:
        try:
            c = sqlite3.connect(p, timeout=5)
            mode = c.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            c.close()
            if mode != "wal":
                step(f"WAL not enabled for {p}: {mode}")
        except sqlite3.Error as e:
            step(f"WAL not enabled for {p}: {e}")


def first_indi(path):
    """Xref of the first individual in the GEDCOM file ("I123")."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"0 @(I[^@]+)@ INDI", line)
            if m:
                return m.group(1)
    return None


def find_home(db):
    h = extras.get("home")
    if h:
        for p in db.iter_people():
            n = p.get_primary_name()
            if n.get_first_name() == h.get("given") and n.get_surname() == h.get("surname"):
                if not h.get("birth"):
                    return p
                ref = p.get_birth_ref()
                ev = db.get_event_from_handle(ref.ref) if ref else None
                if ev and ev.get_date_object().get_year() == h["birth"]:
                    return p
        return None
    xref = first_indi(ged)
    if not xref:
        return None
    # Gramps may reformat imported ids to its own pattern (I123 -> I0123).
    cands = [xref]
    num = re.sub(r"\D", "", xref)
    try:
        if num:
            cands.append(db.person_prefix % int(num))
    except Exception:
        pass
    for gid in cands:
        p = db.get_person_from_gramps_id(gid)
        if p:
            return p
    return None


app = create_app()
with app.app_context():
    tree = WebDbManager(name=app.config["TREE"]).dirname
    tree_dir = WebDbManager(name=app.config["TREE"]).path
    wal([f"{tree_dir}/sqlite.db", f"{tree_dir}/undo.db", "/app/indexdir/search_index.db",
         "/app/users/users.sqlite"])
    edits = manual_edits(tree_dir)
    if edits and "--force" not in flags and "--extras-only" not in flags:
        json.dump(edits, open(EDITS_FILE, "w"), ensure_ascii=False)
        step(f"STOP: Gramps has {len(edits)} manual edits since the last reload "
             f"({', '.join(sorted({e['description'] for e in edits})[:5])}). A reload would destroy them. "
             f"Saved to {EDITS_FILE}; carry them over into the archive first (or use --force).")
        sys.exit(2)
    # As the tree owner (highest role) — like tasks started from the interface.
    users = sqlite3.connect("/app/users/users.sqlite")
    user_id = users.execute("SELECT id FROM users ORDER BY role DESC LIMIT 1").fetchone()[0]

    only_extras = "--extras-only" in flags
    db = get_db_outside_request(tree=tree, view_private=True, readonly=False, user_id=user_id)
    try:
        if only_extras:
            # Replace only our tasks and blog posts (tags ToDo/Blog) with their
            # notes and attachments; the tree and people's edits stay untouched,
            # also the tasks and posts people wrote or changed themselves.
            theirs = {c["handle"] for e in edits for c in e["changes"]}
            with DbTxn(CLEARED, db) as trans:
                for name in ("ToDo", "Blog"):
                    t = db.get_tag_from_name(name)
                    for src in list(db.iter_sources()) if t else []:
                        if t.handle in src.get_tag_list() and src.handle not in theirs:
                            for nh in src.get_note_list():
                                db.remove_note(nh, trans)
                            for mr in src.get_media_list():
                                db.remove_media(mr.ref, trans)
                            db.remove_source(src.handle, trans)
            step("old tasks and blog removed")
        else:
            step("deleting the old tree")
            delete_all_objects(db_handle=db)
            step("importing GEDCOM")
            tmp = "/tmp/metrikon-import.ged"
            shutil.copy(ged, tmp)
            msgs = run_import(db_handle=db, file_name=tmp, extension="ged", delete=True)
            for m in (msgs or [])[:5]:
                print("   ", str(m)[:200])
            step(f"people {db.get_number_of_people()}, families {db.get_number_of_families()}, "
                 f"events {db.get_number_of_events()}, sources {db.get_number_of_sources()}")
        home = None if only_extras else find_home(db)
        with DbTxn(f"{MARK} tasks and blog" if only_extras else RELOADED, db) as trans:
            if home:
                db.set_default_person_handle(home.handle)
                step(f"home person: {home.gramps_id} {home.get_primary_name().get_name()}")
            if extras["tasks"]:
                todo = tag(db, trans, "ToDo")
                for t in extras["tasks"]:
                    source(db, trans, t["title"], t["text"], todo, NoteType.TODO,
                           [("Status", "Open"), ("Priority", t.get("priority", 1))],
                           private=t.get("private", True))
            if extras["blog"]:
                blog = tag(db, trans, "Blog")
                for b in extras["blog"]:
                    source(db, trans, b["title"], b["text"], blog, NoteType.SOURCE_TEXT,
                           attrs=b.get("attrs", ()), media=b.get("media", ()),
                           private=b.get("private", True))
        step(f"tasks {len(extras['tasks'])}, blog posts {len(extras['blog'])}")
    finally:
        close_db(db)
    update_usage_people(tree=tree, user_id=user_id)
    if "--no-index" in flags:
        step("indexes left as they are (rebuild later)")
    elif only_extras:
        # A few dozen objects changed: update the indexes instead of rebuilding.
        step("indexes (incremental)")
        _search_reindex_incremental(tree=tree, user_id=user_id, semantic=False)
        if app.config.get("VECTOR_EMBEDDING_MODEL"):
            _search_reindex_incremental(tree=tree, user_id=user_id, semantic=True)
    else:
        step("search index")
        _search_reindex_full(tree=tree, user_id=user_id, semantic=False)
        if app.config.get("VECTOR_EMBEDDING_MODEL"):
            step("semantic index (AI chat)")
            _search_reindex_full(tree=tree, user_id=user_id, semantic=True)
    step("done")
