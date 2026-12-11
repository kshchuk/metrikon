"""Compare local VLMs on sheet classification against a known truth.

The truth is a small hand-checked table: which script and language each
sampled sheet really has, established by looking at the scan. The sample is
small (a dozen sheets or so), so conclusions are drawn only about gross
failures — for instance whether a model can say 'kurrent' and 'fraktur' at
all. Those two classes decide the HTR route, so failing them disqualifies a
model regardless of how it behaves on the rest.

Build the table by looking at exactly the sheet the benchmark takes (the
first sheet whose id contains the pattern), not from memory or file names.
In our experience a table compiled from file names was wrong for several
sheets — a "Kurrent" document turned out to be Polish cursive, a "contract"
page a typewritten Cyrillic one — and every model was underrated because of it.

Truth file (``config.path("vlm_truth")``, default config/vlm-truth.toml)::

    # Sets, because a genuinely mixed document (a bilingual form) has no
    # single correct answer. "verified" = the truth was established on
    # exactly the sheet the benchmark takes; unverified rows are not scored.
    [[sheet]]
    pattern = "example-parish/births-1890/003"   # substring of sheet.id
    scripts = ["latin-cursive"]
    languages = ["pl", "la"]
    verified = true
    set = "main"                                 # optional, default "main"

    [[sheet]]
    pattern = "example-village/tax-form-1910/000"
    scripts = ["fraktur", "mixed"]
    languages = ["de"]
    verified = true
    set = "extra"

Usage::

    python tests/bench_vlm.py [MODEL ...] [--set=NAME] [--only=pat1,pat2] [--truth=PATH]
    python tests/bench_vlm.py --rescore LOG [LOG ...]

This is a benchmark script, not a unit test (pytest does not collect it).
It needs a populated database and a truth file; without them it prints why
and exits with status 0.
"""
import re
import sqlite3
import sys
import time
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from metrikon import config, db  # noqa: E402
from metrikon.db import DATA  # noqa: E402

INCLUDE_UNVERIFIED = False

# Entry: (sheet pattern, acceptable scripts, acceptable languages, verified).
Truth = tuple[str, set[str], set[str], bool]


def truth_path() -> Path:
    try:
        return config.path("vlm_truth")
    except KeyError:
        return config.ROOT / "config" / "vlm-truth.toml"


def load_truth(path: Path | None = None) -> dict[str, list[Truth]]:
    """Truth table grouped by set name. Empty if there is no file."""
    path = path or truth_path()
    if not path.exists():
        return {}
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    out: dict[str, list[Truth]] = {}
    for row in data.get("sheet", []):
        out.setdefault(row.get("set", "main"), []).append(
            (row["pattern"], set(row.get("scripts", [])),
             set(row.get("languages", [])), bool(row.get("verified", False))))
    return out


def all_truth(truth: dict[str, list[Truth]]) -> list[Truth]:
    return [row for rows in truth.values() for row in rows]


def rescore(*log_paths, truth: list[Truth] | None = None):
    """Recompute scores from a saved log without running the models.

    Log line: '  ✗ <pattern[:46]>  <truth>  → <script>/<language>'.
    """
    truth = truth if truth is not None else all_truth(load_truth())
    per_model, cur = {}, None
    for log_path in log_paths:
        for line in open(log_path, encoding="utf-8"):
            m = re.match(r"=== (\S+) ===", line.strip())
            if m and m.group(1) != "summary":
                cur = m.group(1)
                per_model.setdefault(cur, {})
                continue
            m = re.match(r"\s+[✓✗~]\s+(\S+)\s+.*→\s+(\S+)/(\S+)\s*$", line)
            if m and cur:
                per_model[cur][m.group(1)] = (m.group(2), m.group(3))
    for model, ans in per_model.items():
        sc = lg = both = n = bad = 0
        k_hit = k_tot = k_fp = 0
        print(f"\n=== {model} (rescored against the current truth) ===")
        for pat, ts, tl, verified in truth:
            if not verified:
                continue
            # The key in the log is a truncated pattern. Truncation can merge
            # /000 and /001 of the same document, so take the longest key that
            # is a prefix of the pattern.
            keys = [k for k in ans if pat.startswith(k)]
            got = ans[max(keys, key=len)] if keys else None
            if got is None:
                continue
            n += 1
            gs, gl = got
            if gs == "—":
                bad += 1
                print(f"  ✗ {pat[:46]:48s} no answer")
                continue
            s_ok, l_ok = gs in ts, gl in tl
            sc += s_ok
            lg += l_ok
            both += s_ok and l_ok
            if "kurrent" in ts:
                k_tot += 1
                k_hit += gs == "kurrent"
            elif gs == "kurrent":
                k_fp += 1
            mark = "✓" if s_ok and l_ok else ("~" if s_ok or l_ok else "✗")
            print(f"  {mark} {pat[:46]:48s} {'|'.join(sorted(ts))}/{'|'.join(sorted(tl)):10s} → {gs}/{gl}")
        print(f"  script {sc}/{n}, language {lg}/{n}, both {both}/{n}, no answer {bad}")
        print(f"  kurrent: found {k_hit}/{k_tot}, false 'kurrent' {k_fp}")


def run(model, truth: list[Truth]):
    from metrikon import vlm
    c = db.connect()
    sc = lg = ok_pair = n = bad = 0
    said = set()
    t0 = time.perf_counter()
    rows = []
    for pat, t_script, t_lang, verified in truth:
        if not verified and not INCLUDE_UNVERIFIED:
            continue
        r = c.execute("SELECT id, image_path FROM sheet WHERE id LIKE ? LIMIT 1",
                      (f"%{pat}%",)).fetchone()
        if not r:
            continue
        res = vlm.classify_image(DATA / r["image_path"], model=model)
        n += 1
        if res is None:
            bad += 1
            rows.append((pat, "|".join(sorted(t_script)), "|".join(sorted(t_lang)), "—", "—"))
            continue
        said.add(res["script"])
        s_ok = res["script"] in t_script
        l_ok = res["language"] in t_lang
        sc += s_ok
        lg += l_ok
        ok_pair += (s_ok and l_ok)
        rows.append((pat, "|".join(sorted(t_script)), "|".join(sorted(t_lang)),
                     res["script"], res["language"]))
    dt = (time.perf_counter() - t0) / max(n, 1)
    return dict(model=model, n=n, script=sc, lang=lg, both=ok_pair, bad=bad,
                sec=round(dt, 1),
                kurrent="kurrent" in said, fraktur="fraktur" in said, rows=rows)


def unload(model):
    """Unload a model from memory before the next one.

    With limited (unified) memory two models at once push the system into
    swap, and then the second model's timing measures the disk, not the model.
    """
    import subprocess
    subprocess.run(["ollama", "stop", model], capture_output=True)


def why_skip() -> str | None:
    """Reason the benchmark cannot run here, or None."""
    if not db.DB_PATH.exists():
        return f"no database at {db.DB_PATH}"
    c = db.connect()
    try:
        n = c.execute("SELECT COUNT(*) FROM sheet").fetchone()[0]
    except sqlite3.OperationalError:
        return "the database has no sheet table"
    if not n:
        return "the database has no sheets"
    return None


def main(argv: list[str]) -> int:
    truth_arg = next((a.split("=", 1)[1] for a in argv if a.startswith("--truth=")), None)
    truth = load_truth(Path(truth_arg) if truth_arg else None)
    if len(argv) > 1 and argv[0] == "--rescore":
        rescore(*[a for a in argv[1:] if not a.startswith("--")], truth=all_truth(truth))
        return 0
    if not truth:
        print(f"skipped: no truth table at {truth_arg or truth_path()}")
        return 0
    reason = why_skip()
    if reason:
        print(f"skipped: {reason}")
        return 0
    from metrikon import vlm
    if not vlm.available():
        print(f"skipped: the local VLM ({vlm.MODEL}) is not available")
        return 0
    which = next((a.split("=", 1)[1] for a in argv if a.startswith("--set=")), "main")
    # --only=pattern1,pattern2 — rerun only these sheets, from all sets.
    only = next((a.split("=", 1)[1].split(",") for a in argv if a.startswith("--only=")), None)
    models = [a for a in argv if not a.startswith("--")] or [vlm.MODEL]
    out = []
    for i, m in enumerate(models):
        if i:
            unload(models[i - 1])
        print(f"\n=== {m} ===", flush=True)
        if only:
            sel = [row for row in all_truth(truth) if any(o in row[0] for o in only)]
        else:
            sel = truth.get(which, [])
        r = run(m, sel)
        out.append(r)
        for pat, ts, tl, gs, gl in r["rows"]:
            s_ok, l_ok = gs in ts.split("|"), gl in tl.split("|")
            mark = "✓" if s_ok and l_ok else ("~" if s_ok else "✗")
            print(f"  {mark} {pat[:46]:48s} {ts}/{tl:6s} → {gs}/{gl}")
        print(f"  script {r['script']}/{r['n']}, language {r['lang']}/{r['n']}, "
              f"both {r['both']}/{r['n']}, no answer {r['bad']}, {r['sec']} s/sheet")
        print(f"  says kurrent: {r['kurrent']}, fraktur: {r['fraktur']}")
    if len(out) > 1:
        print("\n=== summary ===")
        print(f"{'model':34s} {'script':>8s} {'lang':>6s} {'both':>7s} "
              f"{'none':>5s} {'s/sheet':>7s} {'kurrent':>8s}")
        for r in out:
            print(f"  {r['model']:32s} {r['script']:4d}/{r['n']:<3d} "
                  f"{r['lang']:3d}/{r['n']:<2d} {r['both']:3d}/{r['n']:<3d} "
                  f"{r['bad']:5d} {r['sec']:7.1f} {str(r['kurrent']):>8s}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
