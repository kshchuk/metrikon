"""sync_tree.py must see every edit people made in Gramps Web since the last full reload.

The script imports Gramps Web at the top and only runs in its container, so the
one function is taken out of the source here.
"""
import ast
import sqlite3
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "gramps-web" / "sync_tree.py"
RELOAD = "metrikon: home person, tasks, blog"
CLEARED = "metrikon: replace tasks and blog"


def _manual_edits():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    wanted = [n for n in tree.body
              if (isinstance(n, ast.FunctionDef) and n.name == "manual_edits")
              or (isinstance(n, ast.Assign) and n.targets[0].id in ("MARK", "RELOADED", "CLEARED"))]
    space = {"sqlite3": sqlite3}
    exec(compile(ast.Module(wanted, []), str(SCRIPT), "exec"), space)
    return space["manual_edits"]


def _edits(tmp_path, *descriptions):
    u = sqlite3.connect(tmp_path / "undo.db")
    u.executescript("CREATE TABLE connections (id INTEGER PRIMARY KEY, user_id TEXT);"
                    "CREATE TABLE transactions (id INTEGER PRIMARY KEY, connection_id INTEGER,"
                    " description TEXT, first INTEGER, last INTEGER);"
                    "CREATE TABLE changes (id INTEGER PRIMARY KEY, obj_class TEXT,"
                    " trans_type INTEGER, obj_handle TEXT, old_json TEXT, new_json TEXT);"
                    "INSERT INTO connections VALUES (1, 'anna');")
    u.executemany("INSERT INTO transactions (connection_id, description) VALUES (1, ?)",
                  [(d,) for d in descriptions])
    u.commit()
    u.close()
    return [e["description"] for e in _manual_edits()(tmp_path)]


def test_an_edit_before_a_published_book_still_counts(tmp_path):
    assert _edits(tmp_path, "Import", RELOAD, "Edit person", "metrikon: book Jan Nowak") == ["Edit person"]


def test_an_edit_before_new_extras_or_places_still_counts(tmp_path):
    assert _edits(tmp_path, RELOAD, "Edit note", CLEARED, "metrikon: tasks and blog",
                  "metrikon: land places", "Add event") == ["Edit note", "Add event"]


def test_an_old_extras_run_is_not_taken_for_a_reload(tmp_path):
    assert _edits(tmp_path, RELOAD, "Edit note", CLEARED, RELOAD) == ["Edit note"]


def test_nothing_after_a_reload_means_nothing_to_lose(tmp_path):
    assert _edits(tmp_path, "Edit person", "Import", RELOAD, "metrikon: book Jan Nowak") == []


def test_a_tree_never_reloaded_is_all_manual(tmp_path):
    assert _edits(tmp_path, "Add person", "Edit person") == ["Add person", "Edit person"]
