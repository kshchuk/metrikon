"""Line kind from a VLM — and its check against the operator's labels.

The HTR route rests on the SHEET class: lines on sheets without a known
script go by the fallback path on language alone, and on a hybrid form print
and handwriting lie side by side and get one engine for both. If a VLM can
name the kind of a LINE, that is fixed.

The key point: measure first. The database has lines whose kind the operator
named — the model is checked on them before it is let loose on every line of
the archive. Agreement is counted per class, because an overall accuracy
would hide a failure on Kurrent, and Kurrent and Fraktur are exactly what
sheet classification tends to confuse.
"""
from __future__ import annotations

import collections
import json  # noqa: F401
import sqlite3
import time
from pathlib import Path

from .. import vlm
from ..lines import crop_line  # noqa: F401
from .bench import ground_truth


def validate(conn: sqlite3.Connection, limit: int | None = None,
             progress=None) -> dict:
    gt = ground_truth(conn)
    if limit:
        gt = gt[:limit]
    hit = collections.Counter()
    total = collections.Counter()
    confusion: dict[str, collections.Counter] = {}
    failed = 0
    started = time.time()
    for i, g in enumerate(gt, 1):
        res = vlm.classify_line(Path(g["crop"]))
        if res is None:
            failed += 1
            continue
        want, got = g["kind"], res["line_kind"]
        total[want] += 1
        if want == got:
            hit[want] += 1
        confusion.setdefault(want, collections.Counter())[got] += 1
        if progress and i % 10 == 0:
            el = time.time() - started
            progress(f"{i}/{len(gt)}  {i / el:.1f} lines/s  "
                     f"agreement {sum(hit.values())}/{sum(total.values())}")
    out = {
        "n": sum(total.values()), "failed": failed,
        "accuracy": round(sum(hit.values()) / max(sum(total.values()), 1), 3),
        "seconds": round(time.time() - started, 1),
        "by_kind": {k: {"n": total[k], "hit": hit[k],
                        "accuracy": round(hit[k] / total[k], 3) if total[k] else None,
                        "confused_with": dict(confusion.get(k, {}))}
                    for k in sorted(total)},
    }
    return out
