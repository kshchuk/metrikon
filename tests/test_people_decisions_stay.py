"""What people decided about a person or a line stays with that person and that line.

Machine stages run again: a sheet is segmented anew, its persons are read anew, decisions arrive
from another copy in the middle of a run. Mentions and lines are referred to by number, so a
number must never come to mean somebody or something else.

Everything is invented. The language model is replaced by prepared answers, the pages are drawn.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("METRIKON_CONFIG", str(Path(tempfile.gettempdir()) / "no-metrikon.toml"))

import cv2
import numpy as np
import pytest

from metrikon import (
    cli,
    cloud,
    db,
    family_known,
    gramps_media,
    identity,
    lines,
    pipeline,
    sync,
)
from metrikon.htr import bench, finetune, gt, human
from metrikon.sheetrows import SheetRows

DEED, WILL = "deeds/example-deed/000", "wills/example-will/000"
KURRENT = {"text": "Jan Nowak", "line_kind": "kurrent"}
# The default name language is Ukrainian; names without an entry stay as written.
NORMAL = {"Jan": "Іван", "Piotr": "Петро", "Piotra": "Петро", "Paweł": "Павло"}


class Archive:
    """Two drawn sheets, and the stages that matter here in their shortest form."""

    def __init__(self, root: Path):
        self.root = root
        self.conn = db.init()
        self.model: dict[str, list[dict] | None] = {}        # sheet -> what the model answers
        for sheet, year in ((DEED, 1890), (WILL, 1905)):
            doc = sheet.rsplit("/", 1)[0]
            self.conn.execute(
                "INSERT INTO document (id, folder, filename, zip_member, year_hint, n_pdf_pages,"
                " sha256, bytes) VALUES (?,?,?,?,?,1,?,1)",
                (doc, doc.split("/")[0], f"{doc}.pdf", doc, year, doc))
            self._draw(self.image(sheet), seed=year)
            self.add_sheet(sheet, 0, self.image(sheet))

    @staticmethod
    def image(sheet: str) -> str:
        return f"pages/{sheet.replace('/', '__')}.png"

    def _draw(self, image: str, seed: int) -> None:
        rng = np.random.default_rng(seed)
        page = np.full((700, 500, 3), 235, np.uint8)
        for _ in range(900):
            x, y = int(rng.integers(20, 460)), int(rng.integers(10, 690))
            cv2.line(page, (x, y), (x + int(rng.integers(3, 20)), y + int(rng.integers(-6, 6))),
                     (40, 40, 40), 1)
        (self.root / image).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(self.root / image), page)

    def add_sheet(self, sheet: str, ordinal: int, image: str) -> None:
        self.conn.execute("INSERT INTO sheet (id, document_id, ordinal, image_path)"
                          " VALUES (?,?,?,?)", (sheet, sheet.rsplit("/", 1)[0], ordinal, image))
        self.conn.execute("INSERT INTO sheet_orientation (sheet_id, rotate_cw, source, confident,"
                          " image_path) VALUES (?,0,'auto',1,?)", (sheet, image))
        self.conn.execute("INSERT INTO sheet_class_final (sheet_id, script, production, doc_type,"
                          " confidence, origin) VALUES (?,'kurrent','manuscript','contract',1,"
                          " 'vlm')", (sheet,))
        self.conn.commit()

    def segment(self, sheet: str, *ys: int) -> None:
        """One line at every height. A line that did not move keeps its row (store_lines)."""
        SheetRows(self.conn, "seg_line").replace([{
            "id": f"{sheet}/l{n:03d}", "sheet_id": sheet, "ordinal": n, "engine": "kraken",
            "baseline": json.dumps([[20, y], [480, y]]),
            "boundary": json.dumps([[20, y - 14], [480, y - 14], [480, y + 6], [20, y + 6]]),
        } for n, y in enumerate(ys)], [sheet])
        self.conn.commit()

    def read(self, sheet: str, *texts: str) -> None:
        """Machine text for the lines nobody transcribed."""
        for n, text in enumerate(texts):
            self.conn.execute("INSERT OR IGNORE INTO line_text (line_id, text, engine, kind,"
                              " routed_by) VALUES (?,?,'htr','kurrent','kind')",
                              (f"{sheet}/l{n:03d}", text))
        self.conn.commit()

    def text(self, sheet: str, n: int) -> tuple[str, str] | None:
        r = self.conn.execute("SELECT text, engine FROM line_text WHERE line_id = ?",
                              (f"{sheet}/l{n:03d}",)).fetchone()
        return tuple(r) if r else None

    def card(self, kind: str, target: str, payload: dict) -> None:
        self.conn.execute("INSERT INTO review_task (kind, target, payload) VALUES (?,?,?)",
                          (kind, target, json.dumps(payload)))
        self.conn.commit()

    def answer(self, kind: str, target: str, verdict) -> int:
        """A decision as the review site or a sync stores it. Returns the number of the card."""
        task = self.conn.execute("SELECT id FROM review_task WHERE kind = ? AND target = ?",
                                 (kind, target)).fetchone()[0]
        self.conn.execute(
            "INSERT INTO review_decision (task_id, reviewer, verdict, decided_at)"
            " VALUES (?,'Maria Zych',?,strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
            (task, json.dumps(verdict)))
        self.conn.execute("UPDATE review_task SET state = 'done' WHERE id = ?", (task,))
        self.conn.commit()
        return task

    def same_person(self, a: int, b: int, verdict: str = "same") -> None:
        """People decided about these two mentions, and the review site has applied it."""
        self.card("same-person", f"{a}-{b}", {"mentions": [a, b]})
        self.answer("same-person", f"{a}-{b}", verdict)
        identity.apply_merge_decisions(self.conn)

    def mentions(self, sheet: str) -> dict[int, str]:
        return dict(self.rows("SELECT id, name FROM person_mention WHERE sheet_id = ?"
                              " ORDER BY id", sheet))

    def mention(self, sheet: str, name: str) -> int:
        found = [i for i, n in self.mentions(sheet).items() if n == name]
        assert len(found) == 1, f"{name}: {found}"
        return found[0]

    def normalize(self) -> int:
        """Normalised names (a language model makes them in reality)."""
        rows = self.rows("SELECT id, name, sex FROM person_mention WHERE id NOT IN"
                         " (SELECT mention_id FROM mention_name)")
        for i, name, sex in rows:
            given, _, surname = name.partition(" ")
            self.conn.execute("INSERT INTO mention_name (mention_id, given, surname, sex, model)"
                              " VALUES (?,?,?,?,'test')",
                              (i, NORMAL.get(given, given), surname, sex))
        self.conn.commit()
        return len(rows)

    def persons(self) -> None:
        """What `metrikon identity` does last, without the statistics of Splink."""
        self.normalize()
        identity.cluster(self.conn, [])

    def rows(self, sql: str, *params) -> list[tuple]:
        return [tuple(r) for r in self.conn.execute(sql, params)]


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("METRIKON_NO_PLUGINS", "1")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    for module in (db, lines, gt, human, bench, finetune, gramps_media):
        monkeypatch.setattr(module, "DATA", tmp_path, raising=False)
    for module in (lines, gt):
        monkeypatch.setattr(module, "LINES", tmp_path / "lines")
    monkeypatch.setattr(gramps_media, "OUT", tmp_path / "gramps-media")
    a = Archive(tmp_path)

    def model(_prompt, _model=None, _schema=None, max_out=0, image=None):
        answer = a.model[Path(image).stem.replace("__", "/")]
        return None if answer is None else json.dumps({"persons": answer})
    monkeypatch.setattr(cloud, "enabled", lambda: True)
    monkeypatch.setattr(cloud, "model", lambda: "test")
    monkeypatch.setattr(cloud, "generate_structured", model)
    monkeypatch.setattr(identity, "normalize", lambda _conn: a.normalize())
    yield a
    a.conn.close()


def person(n: int, name: str, line: int, role: str = "party", sex: str = "m", links=(),
           **attrs) -> dict:
    return {"id": n, "name": name, "line": line, "role": role, "sex": sex,
            "links": [{"rel": r, "to": t} for r, t in links],
            "attrs": [{"kind": k, "value": v, "line": line} for k, v in attrs.items()]}


@pytest.fixture()
def read(archive) -> Archive:
    """Both sheets read: lines, texts, persons."""
    archive.segment(DEED, 60, 120, 180)
    archive.read(DEED, "Jan Nowak syn Piotra", "Anna Kowal 1852", "Jan Nowak")
    archive.model[DEED] = [person(1, "Jan Nowak", 1, "seller", links=[("son", 2)]),
                           person(2, "Piotra", 1, "parent"),
                           person(3, "Anna Kowal", 2, "buyer", "f", birth_date="1852")]
    archive.segment(WILL, 60, 120)
    archive.read(WILL, "Jan Nowak", "Maria Zych")
    archive.model[WILL] = [person(1, "Jan Nowak", 1, "witness"),
                           person(2, "Maria Zych", 2, "heir", "f")]
    assert cli.main(["persons"]) == 0
    assert len(archive.mentions(DEED)) == 3 and len(archive.mentions(WILL)) == 2
    return archive


OVERRIDES = "SELECT mention_a, mention_b, same FROM identity_override"


# ------------------------------------------------------------- persons read again

def test_persons_read_again_keep_their_numbers_and_what_hangs_on_them(read, capsys):
    jan, other = read.mention(DEED, "Jan Nowak"), read.mention(WILL, "Jan Nowak")
    anna = read.mention(DEED, "Anna Kowal")
    read.same_person(jan, other)
    helena = family_known.add(read.conn, "Helena", "Nowak", "f")
    family_known.link(read.conn, helena, "spouse", anchors=[anna])
    read.conn.commit()
    before = read.mentions(DEED)

    # Another order, other roles, and one more Jan Nowak, on another line.
    read.model[DEED] = [person(1, "Anna Kowal", 2, "party", "f"),
                        person(2, "Jan Nowak", 3, "witness"),
                        person(7, "Jan Nowak", 1, "party", links=[("son", 9)]),
                        person(9, "Piotra", 1, "parent")]
    assert cli.main(["persons", "--redo"]) == 0
    after = read.mentions(DEED)
    assert {i: after.get(i) for i in before} == before
    assert len(after) == len(before) + 1
    assert read.rows(OVERRIDES) == [(jan, other, 1)]
    assert read.rows("SELECT line_id, role FROM person_mention WHERE id = ?", jan) == [
        (f"{DEED}/l000", "party")]
    assert read.rows("SELECT rel, target_id FROM mention_rel WHERE mention_id = ?", jan) == [
        ("son", read.mention(DEED, "Piotra"))]
    assert read.rows("SELECT * FROM mention_attr WHERE mention_id = ?", anna) == []
    read.persons()
    linked = dict(read.rows("SELECT mention_id, person_id FROM person_link"))
    assert linked[jan] == linked[other]
    assert family_known.load(read.conn)[1] == [(helena, "spouse", ("person", linked[anna]))]
    assert "not found again" not in capsys.readouterr().out


def what_is_known(a: Archive) -> list[list[tuple]]:
    return [a.rows(f"SELECT {columns} FROM {table} ORDER BY 1, 2, 3") for table, columns in (
        ("person_mention", "id, name, role, line_id, text_hash, local_id"),
        ("mention_attr", "mention_id, kind, value"), ("mention_rel", "mention_id, rel, target_id"),
        ("mention_name", "mention_id, given, surname"), ("person_link", "mention_id, person_id, how"))]


def test_the_same_answer_changes_nothing(read):
    read.persons()
    before = what_is_known(read)
    assert all(before)
    assert cli.main(["persons", "--redo"]) == 0
    assert what_is_known(read) == before
    assert pipeline.stage("identity").pending(read.conn) == 0


def test_a_changed_reading_is_due_for_identity(read):
    """The numbers stay, so nothing else would tell ``status`` that the persons are stale."""
    read.persons()
    read.model[DEED][0] = person(1, "Jan Nowak", 1, "seller")          # no longer Piotr's son
    assert cli.main(["persons", "--redo"]) == 0
    assert pipeline.stage("identity").pending(read.conn) > 0


def test_persons_keep_their_numbers_when_the_lines_moved(read):
    jan, other = read.mention(DEED, "Jan Nowak"), read.mention(WILL, "Jan Nowak")
    read.same_person(jan, other)
    before = read.mentions(DEED)
    read.segment(DEED, 30, 62, 122)                     # a new line above, the others moved
    read.read(DEED, "Umowa", "Jan Nowak syn Piotra", "Anna Kowal 1852")
    read.model[DEED] = [person(1, "Jan Nowak", 2, "seller", links=[("son", 2)]),
                        person(2, "Piotra", 2, "parent"), person(3, "Anna Kowal", 3, "buyer", "f")]
    assert cli.main(["persons", "--redo"]) == 0
    assert read.mentions(DEED) == before
    assert read.rows("SELECT line_id FROM person_mention WHERE id = ?", jan) == [
        (f"{DEED}/l001",)]
    assert read.rows(OVERRIDES) == [(jan, other, 1)]


def test_a_number_does_not_pass_to_somebody_else(read, capsys):
    """Jan is not found any more and Józef stands on his line. Both numbers of this sheet are
    the highest ones: SQLite would give them out again."""
    sold, jan = read.mention(DEED, "Jan Nowak"), read.mention(WILL, "Jan Nowak")
    maria = read.mention(WILL, "Maria Zych")
    read.same_person(sold, jan)
    read.card("surname-check", f"m{maria}", {"mention_id": maria})     # asked, not answered
    read.conn.execute("UPDATE line_text SET text = 'Józef Nowak' WHERE line_id = ?",
                      (f"{WILL}/l000",))
    read.conn.commit()
    read.model[WILL] = [person(1, "Józef Nowak", 1, "witness")]
    for _ in range(2):                                   # the second time changes nothing
        capsys.readouterr()
        assert cli.main(["persons", "--redo"]) == 0
        now = read.mentions(WILL)
        assert now.pop(jan, None) == "Jan Nowak"         # people decided about him: he stays
        assert maria not in now                          # nobody decided about her
        assert list(now.values()) == ["Józef Nowak"]
        assert read.rows(OVERRIDES) == [(sold, jan, 1)]
        out = capsys.readouterr().out
        assert "not found again" in out and f"{jan} “Jan Nowak” ({WILL})" in out


def test_two_equal_candidates_get_no_number_by_guess(read, capsys):
    """Two people of one name on lines with one text. The lines moved, one is found again."""
    read.conn.execute("DELETE FROM seg_line WHERE sheet_id = ?", (DEED,))
    read.segment(DEED, 60, 120)
    read.read(DEED, "Jan Nowak", "Jan Nowak")
    read.conn.execute("DELETE FROM person_mention WHERE sheet_id = ?", (DEED,))
    read.conn.commit()
    read.model[DEED] = [person(1, "Jan Nowak", 1), person(2, "Jan Nowak", 2)]
    assert cli.main(["persons", "--redo"]) == 0
    first, second = read.mentions(DEED)
    read.same_person(second, read.mention(WILL, "Maria Zych"), "diff")
    read.segment(DEED, 64, 124)
    read.read(DEED, "Jan Nowak", "nieczytelne")
    read.model[DEED] = [person(1, "Jan Nowak", 1)]
    capsys.readouterr()
    assert cli.main(["persons", "--redo"]) == 0
    now = read.mentions(DEED)
    assert second in now and first not in now and len(now) == 2
    assert read.rows("SELECT line_id FROM person_mention WHERE id = ?", second) == [(None,)]
    assert f"{second} “Jan Nowak”" in capsys.readouterr().out


def test_a_refused_answer_takes_nothing_away(read):
    tables = ("person_mention", "mention_rel", "mention_attr", "person_run")
    before = [read.rows(f"SELECT * FROM {t} ORDER BY 1") for t in tables]
    read.model[DEED] = read.model[WILL] = None
    assert cli.main(["persons", "--redo"]) == 0
    assert [read.rows(f"SELECT * FROM {t} ORDER BY 1") for t in tables] == before


def test_decisions_about_people_who_are_gone_do_not_stop_identity(read, capsys):
    """A sheet stitched into another one takes its mentions with it."""
    pytest.importorskip("splink")
    jan, other = read.mention(DEED, "Jan Nowak"), read.mention(WILL, "Jan Nowak")
    for kind, payload, verdict in (
            ("same-person", {"mentions": [jan, other]}, "same"),
            ("which-person", {"mention": other, "anchors": {"1": jan}}, "sep"),
            ("dead-alive", {"dead_mention": other, "later_mentions": [jan]},
             {"answer": "namesakes"})):
        read.card(kind, "x", payload)
        read.answer(kind, "x", verdict)
    read.conn.execute("DELETE FROM sheet WHERE id = ?", (WILL,))
    read.conn.commit()
    capsys.readouterr()
    assert cli.main(["identity"]) == 0
    assert read.rows(OVERRIDES) == []
    out = capsys.readouterr().out
    assert "not in the archive any more" in out and "same-person x" in out


# ------------------------------------------------- transcriptions and moved lines

def line_cards(a: Archive) -> None:
    """A card for every line of the kind (`metrikon gt`), without a draft."""
    gt.build_cards(a.conn, groups=["kurrent"], no_draft_share=1.0)


def made_by_0_4_0(a: Archive) -> None:
    """Cards did not store the place of their lines."""
    for i, p in a.rows("SELECT id, payload FROM review_task WHERE kind = 'transcribe'"):
        p = json.loads(p)
        for shown in (p, *(p.get("lines") or [])):
            shown.pop("box", None)
        a.conn.execute("UPDATE review_task SET payload = ? WHERE id = ?", (json.dumps(p), i))
    a.conn.commit()


@pytest.fixture(params=["new card", "card of 0.4.0"])
def transcribed(archive, request) -> Archive:
    """The second line of three was transcribed on its own card."""
    archive.segment(DEED, 60, 120, 180)
    line_cards(archive)
    if request.param == "card of 0.4.0":
        made_by_0_4_0(archive)
    archive.answer("transcribe", f"{DEED}/l001", KURRENT)
    assert cli.main(["apply-human"]) == 0
    assert archive.text(DEED, 1) == ("Jan Nowak", "human")
    return archive


def test_a_transcription_follows_its_line_to_another_number(transcribed):
    transcribed.segment(DEED, 30, 60, 120, 180)                  # one more line above
    transcribed.read(DEED, "Umowa", "Anna", "Jau Nowik", "Maria")
    assert cli.main(["apply-human"]) == 0
    assert transcribed.text(DEED, 2) == ("Jan Nowak", "human")
    assert transcribed.text(DEED, 1) == ("Anna", "htr")
    before = transcribed.rows("SELECT * FROM line_text ORDER BY 1")
    assert human.apply(transcribed.conn)["written"] == 0
    assert transcribed.rows("SELECT * FROM line_text ORDER BY 1") == before


def test_a_transcription_is_not_put_on_another_line(transcribed, capsys):
    card = transcribed.rows("SELECT id FROM review_task WHERE target = ?", f"{DEED}/l001")[0][0]
    transcribed.segment(DEED, 60, 300, 180)                      # l001 lies elsewhere now
    transcribed.read(DEED, "Anna", "Maria Zych", "Piotr")
    capsys.readouterr()
    assert cli.main(["apply-human"]) == 0
    assert transcribed.text(DEED, 1) == ("Maria Zych", "htr")
    out = capsys.readouterr().out
    assert "line gone 1" in out and f"cards {card}:" in out
    assert transcribed.rows("SELECT verdict FROM review_decision") == [(json.dumps(KURRENT),)]


@pytest.mark.parametrize("old", [False, True], ids=["new card", "card of 0.4.0"])
def test_every_line_of_a_block_goes_to_its_own_place(archive, old):
    archive.segment(DEED, 60, 120, 180)
    archive.read(DEED, "a", "b", "c")
    assert gt.build_kind_blocks(archive.conn, "kurrent") == 1
    if old:
        made_by_0_4_0(archive)
    archive.answer("transcribe", f"{DEED}/l000", {"lines": [
        {"line_id": f"{DEED}/l{n:03d}", "text": t, "line_kind": "kurrent"}
        for n, t in enumerate(("Jan", "Anna", "Maria"))]})
    archive.segment(DEED, 60, 90, 180)                           # the second one is another line
    archive.read(DEED, "a", "x", "c")
    st = human.apply(archive.conn)
    assert (st["written"], st["no_line"]) == (2, 1)
    assert [archive.text(DEED, n)[0] for n in range(3)] == ["Jan", "x", "Maria"]


def test_the_later_of_two_transcriptions_of_a_line_counts(transcribed):
    """The line was given to people again under its new number."""
    transcribed.segment(DEED, 30, 60, 120, 180)
    transcribed.conn.execute("DELETE FROM review_task WHERE target = ?", (f"{DEED}/l002",))
    transcribed.read(DEED, "Umowa", "Anna", "Jau Nowik", "Maria")
    line_cards(transcribed)
    transcribed.answer("transcribe", f"{DEED}/l002", dict(KURRENT, text="Jan Nowak senior"))
    for written in (1, 0):
        assert human.apply(transcribed.conn)["written"] == written
        assert transcribed.text(DEED, 2) == ("Jan Nowak senior", "human")


# ------------------------------------------------------------- pictures of lines

def shows(a: Archive, picture: Path, y: int) -> bool:
    """The picture contains this strip of the deed, pixel by pixel."""
    page = cv2.imread(str(a.root / a.image(DEED)))
    found = cv2.matchTemplate(cv2.imread(str(picture)), page[y - 12:y + 4, 30:470], cv2.TM_SQDIFF)
    return float(found.min()) < 1


def test_a_picture_shows_the_line_that_has_the_number_now(archive):
    archive.segment(DEED, 60, 120)
    line = f"{DEED}/l001"
    old = lines.crop_line(archive.conn, line)
    assert lines.crop_line(archive.conn, line) == old
    assert shows(archive, old, 120)
    archive.segment(DEED, 60, 300)
    new = lines.crop_line(archive.conn, line)
    assert shows(archive, new, 300)
    assert lines.crop_line(archive.conn, line) == new
    # Cards, ground truth and the answers of the engines are kept by file name.
    assert new != old and shows(archive, old, 120)


@pytest.mark.parametrize("draw", [gt.context_image,
                                  lambda conn, i: gt.block_image(conn, [i]),
                                  lambda conn, i: gt.page_image(conn, [i])],
                         ids=["context", "block", "page"])
def test_a_page_with_frames_is_drawn_again_when_the_line_moved(archive, draw):
    archive.segment(DEED, 60, 120)
    line = f"{DEED}/l001"
    old = draw(archive.conn, line)
    before = old.read_bytes()
    assert draw(archive.conn, line) == old
    archive.segment(DEED, 60, 300)
    new = draw(archive.conn, line)
    assert new.read_bytes() != before
    assert old.read_bytes() == before


def test_ground_truth_keeps_the_picture_it_was_typed_from(transcribed):
    transcribed.segment(DEED, 60, 300, 180)
    lines.crop_line(transcribed.conn, f"{DEED}/l001")
    (item,) = bench.ground_truth(transcribed.conn)
    assert item["text"] == "Jan Nowak"
    assert shows(transcribed, Path(item["crop"]), 120)


def test_training_on_model_labels_never_takes_the_picture_of_another_line(archive):
    def label_and_read(n: int) -> None:
        line = f"{DEED}/l{n:03d}"
        archive.conn.execute("INSERT INTO pseudo_label (line_id, text, kind, source)"
                             " VALUES (?,'Maria Zych','kurrent','m')", (line,))
        archive.conn.commit()
        lines.crop_line(archive.conn, line)
    archive.segment(DEED, 60, 120)
    label_and_read(0)
    label_and_read(1)
    assert len(finetune.pseudo_items(db.DB_PATH, ("kurrent",), set())) == 2
    archive.segment(DEED, 60, 300)
    label_and_read(1)
    (item,) = finetune.pseudo_items(db.DB_PATH, ("kurrent",), set())
    assert shows(archive, Path(item["image"]), 60)


def test_the_tree_gets_the_picture_of_the_line(archive):
    line, page = f"{DEED}/l001", cv2.imread(str(archive.root / archive.image(DEED)))
    for y in (120, 300):
        archive.segment(DEED, 60, y)
        lines.crop_line(archive.conn, line)
        rel = gramps_media.build(archive.conn, set(), {line})["lines"][line]
        picture = cv2.imread(str(gramps_media.OUT / rel))                 # a JPEG
        found = cv2.matchTemplate(picture, page[y - 12:y + 4, 30:470], cv2.TM_CCOEFF_NORMED)
        assert float(found.max()) > 0.95, f"the tree shows another line, not the one at {y}"


# ------------------------------------- decisions that arrive while identity runs

def test_a_decision_that_arrives_during_identity_stays_waiting(read, monkeypatch):
    pytest.importorskip("splink")
    anna, maria = read.mention(DEED, "Anna Kowal"), read.mention(WILL, "Maria Zych")
    assert cli.main(["identity"]) == 0
    assert pipeline.stage("identity").pending(read.conn) == 0
    card = {"kind": "same-person", "target": f"{anna}-{maria}"}
    arriving = {"tasks": [{**card, "payload": json.dumps({"mentions": [anna, maria]}),
                           "leverage": 1, "created_at": "2026-01-01 10:00:00"}],
                "decisions": [{**card, "uid": "from-the-hub", "reviewer": "Piotr Kowal",
                               "verdict": '"same"', "unsure": 0, "note": None,
                               "decided_at": "2026-01-01 10:00:00"}]}

    def normalize(conn):                     # the long step: a language model is asked
        sync.import_changes(conn, arriving)
        return 0
    with monkeypatch.context() as m:
        m.setattr(identity, "normalize", normalize)
        assert cli.main(["identity"]) == 0
    assert read.rows(OVERRIDES) == []
    assert pipeline.stage("identity").pending(read.conn) == 1
    assert cli.main(["identity"]) == 0
    assert read.rows(OVERRIDES) == [(anna, maria, 1)]
    assert pipeline.stage("identity").pending(read.conn) == 0


def test_cards_closed_by_a_rule_do_not_keep_identity_busy(read):
    """identity writes these decisions itself."""
    pytest.importorskip("splink")
    read.model[WILL] = [person(1, "Jan Nowak", 1, "witness"),
                        person(2, "Maria Zych", 2, "notary", "f")]
    assert cli.main(["persons", "--redo"]) == 0
    assert cli.main(["identity"]) == 0
    read.card("surname-check", "Zych", {"variant": "Zych"})
    assert cli.main(["identity"]) == 0
    assert read.rows("SELECT reviewer FROM review_decision") == [("rule:official",)]
    assert pipeline.stage("identity").pending(read.conn) == 0


# ------------------------------------------ "the same or a namesake?" in the tree

@pytest.fixture(params=[2, 10])
def namesakes(archive, request) -> Archive:
    """Jan Nowak on some sheets as Piotr's son and on as many as Paweł's: two persons so far.
    People are asked in another way about persons with ten mentions."""
    pytest.importorskip("splink")
    for first, father in ((DEED, "Piotr"), (WILL, "Paweł")):
        for n in range(request.param):
            sheet = f"{first[:-3]}{n:03d}"
            if n:
                archive.add_sheet(sheet, n, archive.image(first))
            archive.segment(sheet, 60)
            archive.read(sheet, f"Anna Kowal Jan Nowak {father}")
            archive.model[sheet] = [person(1, "Jan Nowak", 1, links=[("son", 2)]),
                                    person(2, father, 1, "parent")]
    archive.model[DEED].insert(0, person(3, "Anna Kowal", 1, "witness", "f"))
    assert cli.main(["persons"]) == 0
    return archive


ASKED = ("SELECT kind, target FROM review_task WHERE kind IN ('same-person', 'which-person')"
         " ORDER BY id")


def persons_called_jan(a: Archive) -> set[int]:
    return {p for (p,) in a.rows("SELECT l.person_id FROM person_link l JOIN person_mention m"
                                 " ON m.id = l.mention_id WHERE m.name = 'Jan Nowak'")}


@pytest.mark.parametrize("answer, persons", [("separate", 2), ("the same", 1)])
def test_namesakes_in_the_tree_are_asked_about_once(namesakes, answer, persons):
    a = namesakes
    assert cli.main(["identity", "--cards"]) == 0
    jans = persons_called_jan(a)
    assert len(jans) == 2
    asked = a.rows(ASKED)
    assert len(asked) == 1, "two Jans in the tree: one question"
    # Person numbers change, the question stays the same one.
    a.conn.execute("INSERT INTO mention_fix (mention_id, drop_it) VALUES (?,1)",
                   (a.mention(DEED, "Anna Kowal"),))
    a.conn.commit()
    assert cli.main(["identity", "--cards"]) == 0
    assert persons_called_jan(a) != jans
    assert a.rows(ASKED) == asked

    payload = json.loads(a.rows("SELECT payload FROM review_task WHERE kind = ?", asked[0][0])[0][0])
    same, separate = (o["value"] for o in payload["options"])
    a.answer(*asked[0], separate if answer == "separate" else same)
    for _ in range(2):
        assert cli.main(["identity", "--cards"]) == 0
        assert len(persons_called_jan(a)) == persons
        assert a.rows(ASKED) == asked
    assert pipeline.stage("identity").pending(a.conn) == 0


def test_people_outside_the_tree_are_not_asked_about(namesakes):
    namesakes.persons()
    namesakes.conn.execute("DELETE FROM mention_rel")
    assert identity.build_namesake_cards(namesakes.conn) == 0
