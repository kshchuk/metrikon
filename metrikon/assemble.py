"""Stage 1b, application: stitching passes into one logical sheet.

Detection (stitch.py) said which passes belong to one sheet. Here they are
actually glued into one image, on which segmentation and HTR then work.

Two subtleties where it is easy to go wrong:

1. The homographies from the detection stage were computed on copies scaled
   down to 900 px. They can be scaled back, but precision is lost exactly
   where it is needed most: at the seams. Multi-pass groups are few, so we
   recompute them at full resolution.

2. Overlapping areas must not be blended by simple averaging: scan edges carry
   the shadow of the glass and the dark frame of the background, and they
   would show through as a stripe along the seam. A pixel's weight is its
   distance to the border of its valid area, so the edge of each pass has
   almost no influence.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Collection
from pathlib import Path

import cv2
import numpy as np

from .db import DATA
from .segment import drop_raw
from .stitch import detect_and_match

MIN_INLIERS_FULL = 20
# How much longer one side of a pass may come out than the opposite one when the pass is placed
# through others: errors of a chain add up, and a flat sheet of paper has to stay one. The same
# tolerance as for the scale of a pair in stitch.py.
MAX_SIDE_RATIO = 1.25

# Verdicts of people that make one sheet of two passes. A "duplicate" is not glued: dedup keeps
# the sharper scan and folds the other one into it.
ONE_SHEET = ("same_sheet", "same_manual")


class PassGroups:
    """Passes sorted into sheets by statements about pairs that may contradict each other.

    The weightiest statement comes first: what it keeps apart no later one can join, not even
    through a third pass, and what it joined stays together.
    """

    def __init__(self):
        self._group: dict[str, set[str]] = {}
        self._apart: set[frozenset[str]] = set()

    def join(self, a: str, b: str) -> None:
        ga, gb = self._of(a), self._of(b)
        if ga is gb or any(self.apart(x, y) for x in ga for y in gb):
            return
        ga |= gb
        self._group.update(dict.fromkeys(gb, ga))

    def separate(self, a: str, b: str) -> None:
        if self._of(a) is not self._of(b):
            self._apart.add(frozenset((a, b)))

    def apart(self, a: str, b: str) -> bool:
        return frozenset((a, b)) in self._apart

    def sheets(self) -> list[list[str]]:
        """The groups of more than one pass."""
        return sorted(sorted(g) for g in {id(g): g for g in self._group.values()}.values()
                      if len(g) > 1)

    def _of(self, p: str) -> set[str]:
        return self._group.setdefault(p, {p})


def overlaps(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Pairs of passes that detection took for one sheet, the best supported first. A folded
    duplicate is spoken of as the scan it was folded into."""
    original = StitchedSheets(conn).originals()
    return [(original.get(a, a), original.get(b, b)) for a, b in conn.execute(
        "SELECT pass_a, pass_b FROM stitch_pair WHERE verdict = 'overlap'"
        " ORDER BY n_inliers DESC, pass_a, pass_b")]


def _groups(conn: sqlite3.Connection) -> list[list[str]]:
    """Passes that detection recognised as one sheet, unless a person said otherwise.

    The operator's decision overrides automation: a pair that a human called different sheets is
    not glued even if detection now says otherwise. Without this a re-run would silently
    override human decisions.
    """
    original = StitchedSheets(conn).originals()
    groups = PassGroups()
    for a, b in conn.execute("SELECT pass_a, pass_b FROM human_pair WHERE verdict NOT IN"
                             f" ({_marks(ONE_SHEET)})", ONE_SHEET):
        groups.separate(original.get(a, a), original.get(b, b))
    for a, b in overlaps(conn):
        groups.join(a, b)
    return groups.sheets()


def _homography_full(pa: Path, pb: Path) -> tuple[np.ndarray | None, int]:
    """H that maps full-size A into the coordinate system of full-size B."""
    ia = cv2.imread(str(pa), cv2.IMREAD_GRAYSCALE)
    ib = cv2.imread(str(pb), cv2.IMREAD_GRAYSCALE)
    if ia is None or ib is None:
        return None, 0
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    ka, kb, good = detect_and_match(clahe.apply(ia), clahe.apply(ib))
    if len(good) < MIN_INLIERS_FULL:
        return None, len(good)
    src = np.float32([ka[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if H is None or mask is None or int(mask.sum()) < MIN_INLIERS_FULL:
        return None, int(mask.sum()) if mask is not None else 0
    return H, int(mask.sum())


def _weight(valid: np.ndarray) -> np.ndarray:
    """Weight = distance to the border of the valid area, so the seam does not show.

    Outside the valid area the weight must be EXACTLY zero. If even 1e-3 is
    added there "against division by zero", uncovered corners of the canvas
    become "covered" by the black background of warpPerspective, and the sheet
    grows black rectangles. The epsilon is added only inside.
    """
    d = cv2.distanceTransform(valid.astype(np.uint8), cv2.DIST_L2, 3)
    return np.where(valid, d.astype(np.float32) + 1e-3, 0.0).astype(np.float32)


def _still_flat(H: np.ndarray, image: np.ndarray) -> bool:
    """Whether a pass placed by ``H`` keeps the shape of a sheet of paper."""
    quad = _outline(H, image)
    sides = np.linalg.norm(quad - np.roll(quad, -1, axis=0), axis=1)
    return (cv2.isContourConvex(quad)
            and all(max(a, b) <= MAX_SIDE_RATIO * min(a, b)
                    for a, b in ((sides[0], sides[2]), (sides[1], sides[3]))))


def _outline(H: np.ndarray, image: np.ndarray) -> np.ndarray:
    h, w = image.shape[:2]
    c = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(c, H).reshape(-1, 2)


def _place(paths: list[Path], imgs: list[np.ndarray]) -> list[np.ndarray] | None:
    """Homographies of all passes into the frame of the first one; None if one has no place.

    The passes of a long sheet often overlap only their neighbours, so a pass may be placed
    through any pass that has its place already. Breadth first: the shortest chain drifts least.
    """
    placed = {0: np.eye(3, dtype=np.float64)}
    queue = [0]
    for via in queue:
        for k in range(len(paths)):
            if k in placed:
                continue
            step, _ = _homography_full(paths[k], paths[via])
            if step is None:
                continue
            H = placed[via] @ step
            if via and not _still_flat(H, imgs[k]):
                continue
            placed[k] = H
            queue.append(k)
    return [placed[k] for k in range(len(paths))] if len(placed) == len(paths) else None


def assemble(paths: list[Path]) -> np.ndarray | None:
    """Stitch passes into one image. The first one is the reference.

    None if even one of them cannot be aligned: a sheet without one of its pages would look
    complete. The caller then stacks the passes or asks a person.
    """
    imgs = [cv2.imread(str(p), cv2.IMREAD_COLOR) for p in paths]
    if len(imgs) < 2 or any(i is None for i in imgs):
        return None
    Hs = _place(paths, imgs)
    if Hs is None:
        return None

    allc = np.vstack([_outline(H, img) for img, H in zip(imgs, Hs)])
    x0, y0 = np.floor(allc.min(axis=0)).astype(int)
    x1, y1 = np.ceil(allc.max(axis=0)).astype(int)
    W, Hh = int(x1 - x0), int(y1 - y0)
    if W <= 0 or Hh <= 0 or W * Hh > 80_000_000:
        return None

    shift = np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], dtype=np.float64)
    acc = np.zeros((Hh, W, 3), np.float32)
    wsum = np.zeros((Hh, W), np.float32)

    for img, H in zip(imgs, Hs):
        M = shift @ H
        warped = cv2.warpPerspective(img, M, (W, Hh), flags=cv2.INTER_LANCZOS4,
                                     borderValue=(0, 0, 0))
        ones = np.full(img.shape[:2], 255, np.uint8)
        valid = cv2.warpPerspective(ones, M, (W, Hh),
                                    flags=cv2.INTER_NEAREST, borderValue=0) > 0
        wt = _weight(valid)
        acc += warped.astype(np.float32) * wt[..., None]
        wsum += wt

    covered = wsum > 1e-6
    out = np.full((Hh, W, 3), 255, np.uint8)
    blended = np.zeros_like(acc)
    np.divide(acc, wsum[..., None], out=blended, where=covered[..., None])
    out[covered] = np.clip(blended[covered], 0, 255).astype(np.uint8)
    return out


def _marks(values: Collection) -> str:
    return ",".join("?" * len(values))


class StitchedSheets:
    """The sheets glued from several passes. Every pass is on exactly one sheet.

    Everything read on a sheet hangs on its row with ON DELETE CASCADE, so a sheet is written
    only when its passes changed. Callers ask :meth:`holding` first.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def holding(self, passes: Collection[str], exactly: bool = False) -> sqlite3.Row | None:
        """The stitched sheet these passes are on already, if its image is still there.
        ``exactly``: no other passes on it, apart from duplicates folded into it."""
        for r in self.conn.execute(
                "SELECT s.id, s.image_path, s.stitch_state,"
                f"      SUM(p.scan_pass_id IN ({_marks(passes)})) AS n_here,"
                f"      SUM(p.scan_pass_id NOT IN ({_marks(passes)}) AND d.pass_id IS NULL)"
                "         AS n_other"
                "  FROM sheet s JOIN sheet_pass p ON p.sheet_id = s.id"
                "  LEFT JOIN duplicate_pass d ON d.pass_id = p.scan_pass_id"
                " WHERE s.stitch_state <> 'single' GROUP BY s.id", (*passes, *passes)):
            if (r["n_here"] == len(passes) and not (exactly and r["n_other"])
                    and r["image_path"] and (DATA / r["image_path"]).exists()):
                return r
        return None

    def whole(self, passes: Collection[str]) -> list[sqlite3.Row]:
        """These passes and all others that share a sheet with them, in reading order. Without
        the others a pass would end up on two sheets or on none."""
        return self.conn.execute(
            "SELECT sp.id, sp.document_id, sp.pdf_page, sp.image_path,"
            "       d.pass_id IS NOT NULL AS duplicate"
            "  FROM scan_pass sp LEFT JOIN duplicate_pass d ON d.pass_id = sp.id"
            f" WHERE sp.id IN ({_marks(passes)}) OR sp.id IN ("
            "    SELECT b.scan_pass_id FROM sheet_pass a JOIN sheet_pass b USING (sheet_id)"
            f"    WHERE a.scan_pass_id IN ({_marks(passes)}))"
            " ORDER BY sp.document_id, sp.pdf_page", (*passes, *passes)).fetchall()

    def with_duplicates(self, passes: Collection[str]) -> list[sqlite3.Row]:
        """These passes and the duplicates folded into them, in reading order."""
        original = self.originals()
        return [r for r in self.whole(passes) if original.get(r["id"], r["id"]) in passes]

    def originals(self) -> dict[str, str]:
        """pass -> the pass whose scan stands for it: itself, or the one it was folded into."""
        of = dict(self.conn.execute("SELECT pass_id, of_pass FROM duplicate_pass").fetchall())
        sheet = dict(self.conn.execute("SELECT scan_pass_id, sheet_id FROM sheet_pass").fetchall())
        out = {}
        for p in {*sheet, *of}:
            top, seen = p, {p}
            while (up := of.get(top)) and up not in seen and sheet.get(up) == sheet.get(top):
                top = up
                seen.add(up)
            out[p] = top
        return out

    def images(self) -> dict[str, list[str]]:
        """sheet -> the passes its image shows. A document carved out of a sheet has none."""
        original = self.originals()
        out: dict[str, list[str]] = {}
        for sheet, p in self.conn.execute(
                "SELECT s.id, p.scan_pass_id FROM sheet s LEFT JOIN sheet_pass p"
                " ON p.sheet_id = s.id ORDER BY 1, 2"):
            out.setdefault(sheet, []).extend([p] if p and original[p] == p else [])
        return out

    def write(self, passes: list[sqlite3.Row], image: np.ndarray, prefix: str,
              state: str) -> str:
        """Store the glued image of these passes as one sheet in the place of the first one.
        What was read on the sheets it replaces goes with them: it belongs to other images.
        Other passes that were on those sheets get their own sheets back."""
        doc, page = passes[0]["document_id"], passes[0]["pdf_page"]
        sheet_id = f"{doc}/{prefix}{page:03d}"
        rel = f"sheets/{sheet_id.replace('/', '__')}.png"
        (DATA / rel).parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(DATA / rel), image, [cv2.IMWRITE_PNG_COMPRESSION, 6]):
            raise OSError(f"could not write {rel}")
        drop_raw(sheet_id)

        ids = [r["id"] for r in passes]
        replaced = [r[0] for r in self.conn.execute(
            f"SELECT sheet_id FROM sheet_pass WHERE scan_pass_id IN ({_marks(ids)})"
            " UNION SELECT id FROM sheet WHERE id = ?", (*ids, sheet_id))]
        others = self._remove(replaced) - set(ids)
        self._make_room(doc, page)
        self.conn.execute(
            "INSERT INTO sheet (id, document_id, ordinal, image_path, stitch_state)"
            " VALUES (?,?,?,?,?)", (sheet_id, doc, page, rel, state))
        self.conn.executemany("INSERT INTO sheet_pass (sheet_id, scan_pass_id) VALUES (?,?)",
                              [(sheet_id, i) for i in ids])
        self._single(others)
        return sheet_id

    def take_apart(self, sheet_id: str) -> None:
        """Give every pass of a sheet its own sheet back. What was read on the glued image goes
        with it."""
        self._single(self._remove([sheet_id]))

    def unfold(self, duplicate: str) -> None:
        """Give a scan that is no duplicate after all its own sheet back. The sheet it was folded
        into keeps its image and its text."""
        self.conn.execute("DELETE FROM duplicate_pass WHERE pass_id = ?", (duplicate,))
        mine = {p for p, top in self.originals().items() if top == duplicate}
        self.conn.execute(f"DELETE FROM sheet_pass WHERE scan_pass_id IN ({_marks(mine)})",
                          tuple(mine))
        self._single(mine)

    def _remove(self, sheets: Collection[str]) -> set[str]:
        """Delete sheets; returns the passes that were on them."""
        passes = {r[0] for r in self.conn.execute(
            f"SELECT scan_pass_id FROM sheet_pass WHERE sheet_id IN ({_marks(sheets)})",
            tuple(sheets))}
        self.conn.execute(f"DELETE FROM sheet WHERE id IN ({_marks(sheets)})", tuple(sheets))
        return passes

    def _single(self, passes: set[str]) -> None:
        """One sheet per pass, as when the document was added; duplicates stay folded."""
        original = self.originals()
        for p in sorted(passes):
            home = original.get(p, p)
            if home not in passes:
                home = p
            if home == p:
                doc, page = self.conn.execute("SELECT document_id, pdf_page FROM scan_pass"
                                              " WHERE id = ?", (p,)).fetchone()
                self._make_room(doc, page, but=p)
                self.conn.execute(
                    "INSERT OR IGNORE INTO sheet (id, document_id, ordinal, image_path,"
                    " stitch_state) SELECT id, document_id, pdf_page, image_path, 'single'"
                    " FROM scan_pass WHERE id = ?", (p,))
        for p in sorted(passes):
            home = original.get(p, p)
            self.conn.execute("INSERT OR IGNORE INTO sheet_pass (sheet_id, scan_pass_id)"
                              " VALUES (?,?)", (home if home in passes else p, p))

    def _make_room(self, doc: str, page: int, but: str = "") -> None:
        """A document carved out of a sheet may have taken the place of this page meanwhile; it
        goes to the end."""
        self.conn.execute(
            "UPDATE sheet SET ordinal = (SELECT MAX(ordinal) + 1 FROM sheet WHERE document_id = ?)"
            " WHERE document_id = ? AND ordinal = ? AND id <> ?", (doc, doc, page, but))


def apply_all(conn: sqlite3.Connection, progress=None) -> dict:
    """Stitch all confident groups and rewrite the sheet table."""
    groups = _groups(conn)
    sheets = StitchedSheets(conn)
    stats = {"sheets": 0, "passes_merged": 0, "failed": []}

    # Sheets assembled by an operator decision are not rebuilt by automation:
    # otherwise a re-run would replace the 'manual' state with 'confirmed'
    # and lose the trace that a human decided it.
    human_passes = {r[0] for r in conn.execute(
        "SELECT p.scan_pass_id FROM sheet_pass p JOIN sheet s ON s.id = p.sheet_id"
        " WHERE s.stitch_state IN ('manual','manual-stacked')")}

    items = [g for g in groups if not (set(g) & human_passes)]
    stats["skipped_human"] = len(groups) - len(items)
    stats["unchanged"] = 0
    for k, group in enumerate(items):
        if sheets.holding(group, exactly=True):
            stats["unchanged"] += 1
            continue
        rows = sheets.with_duplicates(group)
        merged = assemble([DATA / r["image_path"] for r in rows if r["id"] in group])
        if merged is None:
            stats["failed"].append(group)
            continue
        sheet_id = sheets.write(rows, merged, "s", "confirmed")
        stats["sheets"] += 1
        stats["passes_merged"] += len(rows)
        conn.commit()
        if progress:
            progress(k + 1, len(items), sheet_id)
    return stats
