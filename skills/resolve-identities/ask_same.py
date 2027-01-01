"""Put the question "is this the same person?" into the review queue.

For two mentions no card asks about, usually because a rule has already joined
them. A person answers in the review site, and the next `metrikon run` joins or
splits. Run it in the project folder with metrikon's Python:

    python <checkout>/skills/resolve-identities/ask_same.py 12 57 "why it is doubtful"
"""
from __future__ import annotations

import json
import sqlite3
import sys

from metrikon import db
from metrikon.htr.gt import page_image

LEVERAGE = 80.0         # above the cards `metrikon identity --cards` makes


def describe(conn: sqlite3.Connection, mention: int) -> tuple[str, str | None]:
    """(what a reviewer needs to know about the mention, the line it stands on)."""
    row = conn.execute(
        "SELECT pm.name, pm.role, d.filename, COALESCE(d.year_hint, 'no year'), pm.line_id"
        "  FROM person_mention pm JOIN sheet s ON s.id = pm.sheet_id"
        "  JOIN document d ON d.id = s.document_id WHERE pm.id = ?", (mention,)).fetchone()
    if row is None:
        sys.exit(f"no mention {mention}")
    return "{}, {}, {} ({})".format(*row[:4]), row[4]


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    a, b = sorted(int(x) for x in sys.argv[1:3])
    conn = db.init()
    about = {m: describe(conn, m) for m in (a, b)}
    images = [str(page_image(conn, [line]).relative_to(db.DATA))
              for _, line in about.values() if line]
    card = {"question": "Is this the same person?", "folder": "persons", "images": images,
            "document": f"{about[a][0]}  |  {about[b][0]}",
            "metrics": {"A": about[a][0], "B": about[b][0]},
            "hint": sys.argv[3] if len(sys.argv) > 3 else None,
            "options": [{"value": "same", "label": "Yes, the same person"},
                        {"value": "diff", "label": "No, different people"}],
            "mentions": [a, b]}
    added = conn.execute(
        "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
        " VALUES ('same-person', ?, ?, ?)",
        (f"{a}-{b}", json.dumps(card, ensure_ascii=False), LEVERAGE)).rowcount
    conn.commit()
    print("card added" if added else "this pair already has a card")


if __name__ == "__main__":
    main()
