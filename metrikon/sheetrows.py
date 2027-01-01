"""Lines and regions of a sheet, replaced without losing what was read on them.

line_text, line_hypothesis, line_norm and pseudo_label refer to ``seg_line`` with ON DELETE
CASCADE. Deleting the lines of a sheet and inserting the same ones again would wipe its text,
human transcriptions included.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable


class SheetRows:
    """Rows of whole sheets in ``seg_line`` or ``seg_region``."""

    # Text belongs to a place in the image: a row that lies elsewhere is another line, even
    # under the same id. Everything else about a row can change in place.
    GEOMETRY = ("baseline", "boundary")

    def __init__(self, conn: sqlite3.Connection, table: str):
        self.conn, self.table = conn, table

    def replace(self, rows: list[dict], sheets: Iterable[str] | None = None) -> dict:
        """Make ``rows`` the only rows of their sheets. ``sheets`` also names the sheets where
        nothing was found; without it, only the sheets that occur in ``rows`` are touched."""
        new = {r["id"]: r for r in rows}
        kept: set[str] = set()
        stats = {"inserted": 0, "removed": 0, "changed": 0}
        for sheet in {r["sheet_id"] for r in rows} if sheets is None else set(sheets):
            for old in self.conn.execute(f"SELECT * FROM {self.table} WHERE sheet_id = ?",
                                         (sheet,)).fetchall():
                row = new.get(old["id"])
                if row is not None and self._same_place(row, old):
                    kept.add(old["id"])
                    self._update(row, old)
                    continue
                self.conn.execute(f"DELETE FROM {self.table} WHERE id = ?", (old["id"],))
                stats["removed" if row is None else "changed"] += 1
        fresh = [r for r in rows if r["id"] not in kept]
        if fresh:
            cols = list(fresh[0])
            stats["inserted"] = self.conn.executemany(
                f"INSERT OR IGNORE INTO {self.table} ({', '.join(cols)})"
                f" VALUES ({', '.join(':' + c for c in cols)})", fresh).rowcount
        return stats

    def _same_place(self, row: dict, old: sqlite3.Row) -> bool:
        return all(row[c] == old[c] for c in self.GEOMETRY if c in row)

    def _update(self, row: dict, old: sqlite3.Row) -> None:
        cols = [c for c in row if row[c] != old[c]]
        if cols:
            self.conn.execute(f"UPDATE {self.table} SET {', '.join(f'{c} = :{c}' for c in cols)}"
                              " WHERE id = :id", row)
