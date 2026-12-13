"""Inside the Gramps Web container: publish one documentary book about a person.

    docker exec -i gramps-web-grampsweb-1 python /tmp/add_book.py < entry.json

(metrikon/books/person_books.py --publish does this, with GRAMPSWEB_SECRET_KEY
set). The JSON entry on stdin: key, gid, name, title, text, media (path under
/app/media), private (default true), attr (default "metrikon-book",
from [gramps] book_attr).

Writes a blog post (tag Blog, attribute <attr> = key; the previous post of the
same person is replaced) and the PDF on the person's own page (tag
Book). PRIVATE BY DEFAULT: the source, its note, the media objects and the
reference on the person's page get the Gramps privacy flag, so only users
allowed to see private records see them. The books describe real, possibly
living people; never make them public without the consent of the family.

Only a database write, no reindexing, so the site is not blocked; the next
full reload (reimport.sh) rebuilds the search indexes. The transaction name
starts with "metrikon:", so sync_tree.py does not take it for a manual edit.
"""
import json
import sqlite3
import sys
import warnings

warnings.filterwarnings("ignore")

from gramps.gen.db import DbTxn
from gramps.gen.lib import Media, MediaRef, Note, NoteType, Source, SrcAttribute, StyledText, Tag
from gramps_webapi.api.util import close_db, get_db_outside_request
from gramps_webapi.app import create_app
from gramps_webapi.dbmanager import WebDbManager

MARK = "metrikon:"
e = json.load(sys.stdin)
ATTR = str(e.get("attr") or "metrikon-book")
private = bool(e.get("private", True))
app = create_app()
with app.app_context():
    tree = WebDbManager(name=app.config["TREE"]).dirname
    uid = sqlite3.connect("/app/users/users.sqlite").execute(
        "SELECT id FROM users ORDER BY role DESC LIMIT 1").fetchone()[0]
    db = get_db_outside_request(tree=tree, view_private=True, readonly=False, user_id=uid)
    p = None
    try:
        with DbTxn(f"{MARK} book {e['name']}", db) as trans:
            tags = {}
            for name in ("Blog", "Book"):
                t = db.get_tag_from_name(name)
                if t is None:
                    t = Tag()
                    t.set_name(name)
                    db.add_tag(t, trans)
                tags[name] = t.handle
            # the previous post about this person
            for src in list(db.iter_sources()):
                if any(a.get_type() == ATTR and a.get_value() == e["key"]
                       for a in src.get_attribute_list()):
                    for nh in src.get_note_list():
                        db.remove_note(nh, trans)
                    for mr in src.get_media_list():
                        db.remove_media(mr.ref, trans)
                    db.remove_source(src.handle, trans)

            def media(tag):
                m = Media()
                m.set_path(e["media"])
                m.set_mime_type("application/pdf")
                m.set_description(e["title"])
                m.add_tag(tags[tag])
                m.set_privacy(private)
                db.add_media(m, trans)
                r = MediaRef()
                r.set_reference_handle(m.handle)
                r.set_privacy(private)
                return r

            n = Note()
            n.set_styledtext(StyledText(e["text"]))
            n.set_type(NoteType.SOURCE_TEXT)
            n.add_tag(tags["Blog"])
            n.set_privacy(private)
            db.add_note(n, trans)
            s = Source()
            s.set_title(e["title"])
            s.add_note(n.handle)
            s.add_tag(tags["Blog"])
            s.set_privacy(private)
            a = SrcAttribute()
            a.set_type(ATTR)
            a.set_value(e["key"])
            s.add_attribute(a)
            s.add_media_reference(media("Blog"))
            db.add_source(s, trans)
            # The PDF on the person's page too (unless it is already there).
            gid = e["gid"]
            p = db.get_person_from_gramps_id(gid)
            if p is None and gid.lstrip("I").isdigit():
                try:
                    p = db.get_person_from_gramps_id(db.person_prefix % int(gid.lstrip("I")))
                except (TypeError, ValueError):
                    p = None
            if p and not any(db.get_media_from_handle(r.ref).get_path() == e["media"]
                             for r in p.get_media_list()):
                p.add_media_reference(media("Book"))
                db.commit_person(p, trans)
        print("published (private)" if private else "published", e["title"],
              "· person:", p.gramps_id if p else "not found")
    finally:
        close_db(db)
