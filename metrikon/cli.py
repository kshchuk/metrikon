"""Command-line interface of the pipeline.

Every heavy dependency is imported inside its command: `metrikon --help`
must work with the base install, and the machine-readable output of
`metrikon job claim` (parsed by the worker over SSH) must not be polluted by
libraries that print warnings to stdout on import.
"""
from __future__ import annotations

import argparse
import json as _json_mod
import os
import re
import sys
from pathlib import Path

from . import db
from .config import DATA, ROOT, cfg, path as cfg_path


def _say(msg: str) -> None:
    print(msg, flush=True)


def _indent(msg: str) -> None:
    print("  " + msg, flush=True)


def cmd_init(args) -> int:
    from . import config
    from .project import init_project
    langs = [x.strip() for x in args.languages.split(",")] if args.languages else None
    folder = Path(args.folder).expanduser().resolve() if args.folder else config.PROJECT
    here = folder == config.PROJECT
    created = init_project(folder, name=args.name, languages=langs,
                           target_language=args.target_language,
                           config_path=config.CONFIG_PATH if here else None,
                           db_path=db.DB_PATH if here else None)
    print(f"project: {folder}")
    for c in created:
        _indent(f"created {c}")
    if not created:
        _indent("everything was already there")
    print("\nnext:")
    if not here:
        _indent(f"cd {folder}")
    _indent("metrikon add <folder | zip | PDF | images>")
    _indent("metrikon run        # every stage that has work and its tools")
    _indent("metrikon status     # what is done, what is next")
    _indent("metrikon doctor     # which optional tools are missing")
    return 0


def _print_add(stats: dict, dry_run: bool = False) -> None:
    verb = "would add" if dry_run else "added"
    print(f"documents {verb}: {stats['documents']}")
    if not dry_run:
        print(f"pages:            {stats['passes']}")
    if stats["known"]:
        print(f"already present:  {stats['known']} (same content; nothing changed)")
    if stats["skipped"]:
        print(f"skipped:          {len(stats['skipped'])}")
        for name, err in stats["skipped"][:10]:
            _indent(f"{name}: {err}")


def cmd_add(args) -> int:
    from .ingest import add
    from .sources import handler_for
    bad = [p for p in args.paths if handler_for(p) is None]
    if bad:
        for p in bad:
            print(f"cannot read {p}: not a folder, zip, PDF or image (or it does not exist)",
                  file=sys.stderr)
        return 1
    conn = db.init()
    stats = add(args.paths, conn, limit=args.limit, images=args.images,
                dry_run=args.dry_run, progress=_indent if args.verbose else None)
    _print_add(stats, args.dry_run)
    if stats["documents"] and not args.dry_run:
        print("\nnext: metrikon run   (or metrikon status)")
    return 0


def cmd_ingest(args) -> int:
    from .ingest import ingest
    zip_path = Path(args.zip)
    if not zip_path.exists():
        print(f"no such file: {zip_path}", file=sys.stderr)
        return 1
    conn = db.init()
    stats = ingest(zip_path, conn, limit=args.limit)
    _print_add(stats)
    return 0


def cmd_status(args) -> int:
    from .pipeline import print_status
    return print_status(db.init())


def cmd_run(args) -> int:
    from .pipeline import run
    only = [x.strip() for x in args.only.split(",")] if args.only else None
    return run(db.init(), until=args.until, only=only, dry_run=args.dry_run,
               queue_heavy=args.queue_heavy)


def cmd_doctor(args) -> int:
    from .doctor import run as doctor_run
    return doctor_run(verbose=args.verbose)


def cmd_stitch(args) -> int:
    from .stitch import scan_all
    conn = db.init()

    def progress(i, n, name):
        print(f"[{i}/{n}] {name[:60]}", flush=True)

    counts = scan_all(conn, progress, only_new=getattr(args, "new", False))
    print("\nverdicts:")
    for k in sorted(counts, key=lambda x: -counts[x]):
        print(f"  {counts[k]:5d}  {k}")
    return 0


def cmd_assemble(args) -> int:
    from .assemble import apply_all
    conn = db.init()

    def progress(i, n, sheet_id):
        print(f"[{i}/{n}] {sheet_id}", flush=True)

    stats = apply_all(conn, progress)
    print(f"\nsheets stitched: {stats['sheets']}")
    print(f"passes merged:   {stats['passes_merged']}")
    if stats.get("skipped_human"):
        print(f"skipped (operator decision): {stats['skipped_human']}")
    if stats["failed"]:
        print(f"failed: {len(stats['failed'])}")
        for g in stats["failed"][:8]:
            print("  " + ", ".join(x.split("/")[-1] for x in g) + f"  ({g[0].rsplit('/',1)[0]})")
    return 0


def cmd_apply(args) -> int:
    from .apply import apply_check_cards, apply_class_decisions, apply_decisions
    conn = db.init()

    def progress(i, n, sid):
        print(f"[{i}/{n}] {sid}", flush=True)

    st = apply_decisions(conn, progress)
    cs = apply_class_decisions(conn)
    if cs["applied"]:
        print(f"confirmed classes: {cs['applied']}")
    from .segment import apply_orientation_decisions
    no = apply_orientation_decisions(conn)
    if no:
        print(f"orientation decisions: {no}")
    for kind, n in apply_check_cards(conn).items():
        if n:
            print(f"{kind} decisions carried over: {n}")
    print(f"\n'same sheet' decisions:      {st['same']}")
    print(f"'different sheets' decisions: {st['different']}")
    print(f"sheets stitched:             {st['sheets_built']}")
    print(f"sheets taken apart:          {st['taken_apart']}")
    if st["failed"]:
        print(f"could not stitch: {len(st['failed'])}")
        for g in st["failed"]:
            print("  " + ", ".join(x.split("/")[-1] for x in g)
                  + f"  ({g[0].rsplit('/', 1)[0]})")
    return 0


def cmd_classify(args) -> int:
    from .classify import classify_cheap, classify_vlm, merge_layers
    conn = db.init()
    if not args.vlm_only:
        st = classify_cheap(conn)
        print(f"classified by the cheap layer: {st['total']}")
        print(f"need the visual layer:         {st['needs_vlm']}"
              f"  ({st['needs_vlm'] / max(st['total'], 1):.0%})")
    if args.vlm or args.vlm_only:
        def vp(i, n, dt):
            print(f"  [{i}/{n}] {dt:.1f} s/sheet", flush=True)

        vs = classify_vlm(conn, limit=args.limit, progress=vp,
                          all_sheets=args.vlm_all, rotated=args.rotated)
        if "error" in vs:
            print(f"visual layer: {vs['error']}")
            return 1
        print(f"visual layer: {vs['done']} of {vs['total']},"
              f" rejected as unusable {vs['rejected']}")
    ms = merge_layers(conn)
    print(f"merged: both layers {ms['both']}, text only {ms['cheap']},"
          f" model only {ms['vlm']}, conflicts {ms['conflict']}")
    return 0


def cmd_dedup(args) -> int:
    from . import dedup
    conn = db.init()
    st = dedup.apply(conn, dry_run=args.dry_run)
    print(("DRY RUN - " if args.dry_run else "")
          + f"duplicates applied: {st['auto']}, for review: {st['review']}")
    for d in st["items"]:
        print(f"  [{d['action']}] {d['filename']}: kept {d['keep_sheet']},"
              f" duplicate {d['drop_sheet']} (agreement {d['agreement']:.2f})")
    if not args.dry_run:
        n = dedup.build_tasks(conn)
        print(f"duplicate-review cards created: {n}")
    return 0


def cmd_templates(args) -> int:
    from .templates import build as build_desc, candidates, verify as verify_templates
    conn = db.init()

    def progress(i, n):
        print(f"  {i}/{n}", flush=True)

    st = build_desc(conn, progress)
    print(f"sheets: {st['sheets']}, with a printed grid: {st['with_grid']}")
    cands = candidates(conn, threshold=args.threshold)
    print(f"candidate pairs for one form (cos >= {args.threshold}): {len(cands)}")
    if not args.verify:
        return 0

    def vp(i, n):
        print(f"  verified {i}/{n}", flush=True)

    st = verify_templates(conn, threshold=args.threshold, progress=vp)
    print(f"\nconfirmed pairs: {st['accepted']} of {st['candidates']}")
    print(f"form clusters: {st['clusters']} over {st['sheets_clustered']} sheets")
    print("verdicts:", st["verdicts"])
    return 0


def cmd_segment(args) -> int:
    from .segment import orient_all, redecide, store_lines
    conn = db.init()

    def progress(stage, i, n):
        print(f"  [{stage}] {i}/{n}", flush=True)

    if args.redecide:
        st = redecide(conn)
        print(f"recomputed: {st['sheets']}, rotated: {st['rotated']},"
              f" direction uncertain: {st['uncertain']}, by operator: {st['human']}")
        ls = store_lines(conn)
        print(f"lines in the database: {ls['lines']} on {ls['sheets']} sheets")
        return 0
    st = orient_all(conn, progress, limit=args.limit, only=args.sheet or None)
    print(f"\nsheets: {st['sheets']}, Kraken failed: {st['failed']}")
    print(f"rotated: {st['rotated']}, direction uncertain: {st['uncertain']},"
          f" by operator decision: {st['human']}")
    ls = store_lines(conn)
    print(f"lines in the database: {ls['lines']} on {ls['sheets']} sheets")
    return 0


def cmd_search_index(args) -> int:
    from . import search
    conn = db.init()
    print(f"lines in the search index: {search.build(conn)}")
    if not args.no_embed:
        from . import rag
        print("embeddings for the chat:", rag.build(conn))
    return 0


def cmd_ask(args) -> int:
    from . import rag
    a = rag.ask(db.init(), " ".join(args.question), who="cli")
    print(a["answer"], "\n")
    for s in a["sources"]:
        mark = "*" if s["cited"] else " "
        where = s.get("sheet_id") or s.get("person_id") or ""
        print(f"{mark}[{s['n']}] {s['type']:6} {s.get('year') or ''}"
              f" {s.get('filename') or s.get('title')}  {where}")
    print(f"\ntokens: {a['tokens']}")
    return 0


def cmd_gedcom(args) -> int:
    from .gedcom import export
    st = export(db.init(), Path(args.out) if args.out else None)
    print(f"persons {st['persons']}, families {st['families']}, sources {st['sources']}"
          f" -> {st['path']}")
    return 0


def cmd_identity(args) -> int:
    """Mentions -> persons: apply human decisions, normalise names, link (Splink),
    cluster, and optionally create cards for doubtful merges."""
    from . import docyear, identity
    from .decisions import identity_mark
    conn = db.init()
    print(f"rules from annotations: {identity.close_by_rules(conn)}")     # decisions of its own
    # Before the first decision is read: one that arrives while this runs (the site, a sync)
    # may be too late for some step, so it has to stay waiting for the next run.
    mark = identity_mark(conn)
    seen = mark.latest()
    print(f"merge decisions: {identity.apply_merge_decisions(conn)}")
    print(f"which-person decisions: {identity.apply_which_person(conn)}")
    print(f"surname groups merged: {identity.apply_surname_decisions(conn)}")
    print(f"surnames in mentions: {identity.apply_surname_check_decisions(conn)}")
    print(f"reviewer notes: {identity.apply_owner_notes(conn)}")
    print(f"namesakes / deceased: {identity.apply_dead_alive_decisions(conn)}")
    print(f"document years: {docyear.apply_decisions(conn)}")
    print(f"names normalised: {identity.normalize(conn)}")
    pairs = identity.link(conn, progress=_indent)
    st = identity.cluster(conn, pairs)
    mark.set(seen)
    conn.commit()
    print(f"persons {st['persons']}, with several mentions {st['multi']}")
    gone = identity.decisions_about_gone_mentions(conn)
    if gone:
        print(f"decisions about mentions that are not in the archive any more: {', '.join(gone)}")
    if args.cards:
        print(f"same-person cards: {identity.build_merge_cards(conn, pairs)}")
        print(f"namesake cards: {identity.build_namesake_cards(conn)}")
        print(f"surname-group cards: {identity.build_surname_cards(conn)}")
        print(f"surname-check cards: {identity.build_surname_check_cards(conn)}")
        print(f"dead-alive cards: {identity.build_dead_alive_cards(conn)}")
        print(f"doc-year cards: {docyear.build_cards(conn)}")
    return 0


def cmd_persons(args) -> int:
    from . import cloud, persons
    conn = db.init()
    st = persons.run(conn, args.model, limit=args.limit, redo=args.redo, progress=_indent)
    print(f"sheets {st['sheets']}, person mentions {st['persons']}, rejected {st['rejected']},"
          f" failed {st['failed']}; tokens {cloud.usage['in_tokens']}"
          f"+{cloud.usage['out_tokens']}")
    if st["kept"]:
        print("not found again, but kept because people decided about them (mention, sheet):")
        for mention, name, sheet in st["kept"]:
            print(f"  {mention} “{name}” ({sheet})")
    return 0


def cmd_fact_cards(args) -> int:
    from .facts import apply_check_decisions, build_check_cards
    conn = db.init()
    if args.apply:
        print(f"facts from human decisions: {apply_check_decisions(conn)}")
        return 0
    if args.reconsider:
        from .facts import reconsider_rejected
        st = reconsider_rejected(conn)
        print(f"checked {st['checked']}, found in neighbouring lines {st['rescued']},"
              f" cards for the rest {st['cards']}")
        return 0
    print(f"fact-check cards: {build_check_cards(conn)}")
    return 0


def cmd_apply_human(args) -> int:
    from .htr.human import apply
    st = apply(db.init())
    print(f"written {st['written']}, unchanged {st['same']}, line gone {st['no_line']},"
          f" skipped (empty field or no class) {st['skipped']}")
    if st["lost_cards"]:
        print(f"  cards {', '.join(map(str, st['lost_cards']))}: a line of theirs is not on its"
              " sheet any more (it was segmented anew); the text stays in the decision")
    return 0


def cmd_split_sheet(args) -> int:
    from .pieces import split_sheet
    box = [int(v) for v in args.box.split(",")]
    res = split_sheet(db.init(), args.sheet, box, deskew=not args.no_deskew,
                      rotate=args.rotate, keep=args.keep)
    print(f"new sheet {res['sheet']} ({res['image']}), skew corrected by"
          f" {res['deskew']} deg, lines removed from the old sheet: {res['removed_lines']}")
    print("next: segment (orientation and lines of the new sheet), then htr"
          " -- on a worker: metrikon job add segment")
    return 0


def cmd_gt(args) -> int:
    from .htr.gt import build_cards, sample
    conn = db.init()
    groups = [g.strip() for g in args.groups.split(",")] if args.groups else None
    if args.dry_run:
        for g, items in sample(conn, args.per_group, groups).items():
            sheets = len({i["sheet_id"] for i in items})
            print(f"  {g:17} lines {len(items):3} from {sheets} sheets")
        return 0

    def progress(group, n):
        print(f"  {group}: drafts ready for {n} lines", flush=True)

    st = build_cards(conn, args.per_group, progress, groups, args.no_draft_share)
    print("transcription cards created:", st)
    return 0


def cmd_finetune(args) -> int:
    """Fine-tuning lives in the HTR environment (torch, peft), so it runs as a
    script there, like hf_worker: the main environment only passes arguments."""
    import subprocess
    from .htr.engines import HF_PY
    script = Path(__file__).parent / "htr" / "finetune.py"
    out = args.out or str(cfg_path("models") / "ft" / "trocr-pl-ft")
    cmd = [str(HF_PY), str(script), "--base", args.base, "--out", out]
    for flag, value in (("--epochs", args.epochs), ("--group", args.group),
                        ("--rank", args.rank), ("--alpha", args.alpha),
                        ("--lr", args.lr), ("--dropout", args.dropout)):
        if value:
            cmd += [flag, str(value)]
    if args.sweep:
        cmd += ["--sweep"]
    if args.pseudo:
        cmd += ["--pseudo"]
    return subprocess.run(cmd, cwd=ROOT).returncode


def cmd_confidence(args) -> int:
    """Which predicts the true CER better: the model's own confidence or the
    agreement of two engines. Both signals on the same ground-truth lines."""
    import subprocess
    import tempfile
    from .htr.bench import error_rates, ground_truth
    from .htr.engines import HF_PY
    conn = db.init()
    gt = [g for g in ground_truth(conn) if g["kind"] == args.kind]
    if not gt:
        print(f"no ground truth for {args.kind}")
        return 1
    print(f"ground-truth lines of {args.kind}: {len(gt)}")

    out = DATA / "htr" / f"confidence-{args.kind}.json"
    if not out.exists() or args.redo:
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            _json_mod.dump([g["crop"] for g in gt], f)
            inp = f.name
        r = subprocess.run(
            [str(HF_PY), str(Path(__file__).parent / "htr" / "confidence.py"),
             "--engine", args.engine, "--input", inp, "--output", str(out)],
            cwd=ROOT)
        Path(inp).unlink(missing_ok=True)
        if r.returncode != 0:
            return 1
    conf = _json_mod.loads(out.read_text())

    rows = []
    for g in gt:
        c = conf.get(g["crop"])
        if not c:
            continue
        cer, _ = error_rates(c["text"], g["text"], soft=True)
        a = conn.execute("SELECT agreement FROM line_text WHERE line_id = ?",
                         (g["line_id"],)).fetchone()
        rows.append({"cer": cer, "conf": c["mean_logprob"],
                     "agr": a[0] if a and a[0] is not None else None})
    have_agr = [r for r in rows if r["agr"] is not None]
    print(f"comparing on {len(rows)} lines; with agreement: {len(have_agr)}")

    def bands(key, edges, label, src):
        print(f"\n  by {label}:")
        for lo, hi, name in edges:
            v = [r["cer"] for r in src if lo <= r[key] < hi]
            if v:
                print(f"    {name:26} {len(v):4} lines   CER {sum(v)/len(v):.3f}")

    # Confidence: the closer the log-probability is to zero, the surer the model.
    bands("conf", [(-0.05, 0, "very sure (>-0.05)"), (-0.2, -0.05, "sure"),
                   (-0.5, -0.2, "doubtful"), (-99, -0.5, "very unsure (<-0.5)")],
          "the model's own confidence", rows)
    bands("agr", [(0, 0.2, "high (<0.2)"), (0.2, 0.5, "medium"),
                  (0.5, 1.0, "low"), (1.0, 1e9, "diverged (>1.0)")],
          "engine agreement", have_agr)

    def corr(key, src):
        xs = [r[key] for r in src]
        ys = [r["cer"] for r in src]
        n = len(xs)
        if not n:
            return 0.0
        mx, my = sum(xs) / n, sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        sx = sum((x - mx) ** 2 for x in xs) ** .5
        sy = sum((y - my) ** 2 for y in ys) ** .5
        return cov / (sx * sy) if sx and sy else 0.0

    print(f"\n  correlation with CER: confidence {corr('conf', rows):+.2f},"
          f" agreement {corr('agr', have_agr):+.2f}")
    print("  (confidence should be NEGATIVE, agreement POSITIVE; larger magnitude is better)")
    return 0


def cmd_facts(args) -> int:
    from .facts import DOC_SCHEMA, run
    conn = db.init()
    if args.dry_run:
        rows = conn.execute(
            "SELECT doc_type, COUNT(*) n FROM sheet_class_final GROUP BY 1").fetchall()
        tot = 0
        for r in sorted(rows, key=lambda x: -x["n"]):
            sch = DOC_SCHEMA.get(r["doc_type"])
            mark = f"-> {sch}" if sch else "(no schema)"
            print(f"  {str(r['doc_type']):20} {r['n']:4}  {mark}")
            if sch:
                tot += r["n"]
        print(f"\nsheets covered by schemas: {tot}")
        return 0
    if args.reground:
        from .facts import reground
        st = reground(conn, args.drop, progress=_indent)
        print(f"\nchecked {st['checked']}; text changed in {st['changed']};"
              f" lost grounding {st['stale']}; deleted {st['dropped']}")
        return 0
    st = run(conn, args.limit, args.redo, progress=_indent)
    print(f"\nsheets: {st['sheets']}; facts: {st['facts']};"
          f" rejected without grounding: {st['rejected']}; empty: {st['empty']}")
    for k, v in sorted(st["by_field"].items(), key=lambda x: -x[1]):
        print(f"  {k:14} {v}")
    return 0


def cmd_layers(args) -> int:
    from . import layers
    conn = db.init()
    if args.dry_run:
        cov = layers.coverage(conn)
        n = c = 0
        for (gate, kind), (ln, ch) in sorted(cov["by_gate"].items()):
            print(f"  {gate:10} {kind:18} lines {ln:6}  chars {ch:8}")
            n, c = n + ln, c + ch
        print(f"\n{n} of {cov['lines']} lines go to the model"
              f" ({100 * c / max(cov['chars'], 1):.0f}% of characters)")
        return 0
    if args.cards:
        print(f"norm-check cards: {layers.build_norm_cards(conn)}")
        return 0
    if args.apply:
        print(f"normalisations from human decisions: {layers.apply_norm_decisions(conn)}")
        return 0
    st = layers.run(conn, args.limit, args.redo, not args.no_translate,
                    progress=_indent, redo_rejected=args.redo_rejected)
    print(f"\nsheets: {st['sheets']}; lines: {st['lines']}; changed: {st['ok']};"
          f" unchanged: {st['same']}; rejected: {st['rejected']}")
    for k, v in sorted(st["reasons"].items(), key=lambda x: -x[1]):
        print(f"  {k:30} {v}")
    print(f"translation: done {st['translated']}, rejected {st['tr_rejected']},"
          f" too little reliable text {st['tr_skipped']}")
    return 0


def _usage_line(u: dict) -> str:
    return (f"tokens: in {u.get('in_tokens', 0)}, out {u.get('out_tokens', 0)},"
            f" requests {u.get('requests', 0)}, errors {u.get('errors', 0)}")


def _set_budget(cloud, args) -> None:
    """Per-run budget guards: --budget (tokens) and --budget-usd."""
    if args.budget:
        cloud.BUDGET = args.budget
    if args.budget_usd:
        cloud.BUDGET_USD = args.budget_usd


def cmd_cloud(args) -> int:
    """Cloud LLM/VLM (any OpenAI-compatible endpoint): key check, models, volume estimate."""
    from . import cloud
    if not cloud.enabled():
        print("cloud model disabled: set [cloud] base_url and model in metrikon.toml")
        return 1
    if not cloud.api_key():
        # Local OpenAI-compatible servers often need no key; just say so.
        print(f"note: no API key (environment variable {cfg('cloud', 'api_key_env')}"
              f" or {cloud.KEY_FILE}, chmod 600)")
    if args.models:
        for m in cloud.list_models():
            print(" ", m)
        return 0
    print("model:", cloud.model())
    if args.answer_blocks:
        _set_budget(cloud, args)
        st = cloud.answer_open_blocks(db.init(), progress=_indent)
        print(f"\nanswered {st['written']} of {st['todo']} blocks; refusals {st['refused']}"
              + (f"; stopped: {st['stopped']}" if st.get("stopped") else "")
              + "\n" + _usage_line(st["usage"]))
        return 0
    if args.run:
        _set_budget(cloud, args)
        if args.blocks:
            st = cloud.run_blocks(db.init(), args.kinds.split(","), progress=_indent,
                                  limit=args.limit, redo_from=args.redo_from,
                                  min_disagree=args.min_disagree,
                                  min_lines=args.min_lines)
            st["todo"] = st["todo_lines"]
        else:
            st = cloud.run(db.init(), args.kinds.split(","), progress=_indent,
                           empty=args.empty)
        print(f"\nwritten {st['written']} of {st['todo']}; empty answers {st['empty']}"
              + (f"; stopped: {st['stopped']}" if st.get("stopped") else "")
              + "\n" + _usage_line(st["usage"]))
        return 0
    if args.bench:
        only = args.groups.split(",") if args.groups else None
        res = cloud.bench(db.init(), args.bench, progress=_indent, only=only)
        out = DATA / "htr" / f"cloud-bench-{re.sub(r'[^A-Za-z0-9._-]+', '_', cloud.model())}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_json_mod.dumps(res, ensure_ascii=False, indent=1))

        print(f"\n{'group':18} {'n':>4}  {'CER current':>11} {'CER cloud':>10}"
              f"  {'WER current':>11} {'WER cloud':>10}  worse>0.3  empty")
        for k, g in res["groups"].items():
            print(f"{k:18} {g['n']:4}  {g['prod_cer']:11} {g['cloud_cer']:10}"
                  f"  {g['prod_wer']:11} {g['cloud_wer']:10}  {g['cloud_much_worse']:9}"
                  f"  {g['cloud_empty']:5}   ({', '.join(g['prod_engines'])};"
                  f" with draft {g['drafted']})")
        print(f"\n{_usage_line(res['usage'])}; table: {out}")
        return 0
    if args.try_line:
        print("answer:", repr(cloud.transcribe(Path(args.try_line))), cloud.usage)
    conn = db.init()
    kinds = args.kinds.split(",")
    rows = conn.execute(
        f"SELECT kind, COUNT(*), SUM(chars) FROM line_text WHERE TRIM(text) <> ''"
        f" AND kind IN ({','.join('?' * len(kinds))}) GROUP BY kind", kinds).fetchall()
    n = sum(r[1] for r in rows)
    for r in rows:
        print(f"  {r[0]:18} lines {r[1]:6}  chars {r[2]:7}")
    # A line is one small image (a few hundred input tokens with a typical
    # vision model) plus a prompt of ~250; the answer is tens of tokens, more
    # with reasoning models.
    print(f"total {n} lines ~ {n * 510 / 1e6:.1f} M input tokens"
          f" + ~{n * 40 / 1e6:.1f} M output tokens (without model reasoning)")
    return 0


def cmd_blocks(args) -> int:
    from .htr.gt import (build_blocks, build_doubtful_short, build_eval_blocks,
                         build_kind_blocks)
    conn = db.init()
    if args.doubtful_short:
        engine = args.engine or f"cloud:{cfg('cloud', 'model')} block"
        n = build_doubtful_short(conn, args.doubtful_short, engine, progress=_indent)
        print(f"{args.doubtful_short}: fragment cards {n}")
        return 0
    if args.eval_unseen:
        n = build_eval_blocks(conn, args.eval_unseen, args.blocks, args.per_block,
                              progress=_indent, doc_like=args.doc_like)
        print(f"{args.eval_unseen}: evaluation blocks {n}")
        return 0
    if args.all_kind:
        n = build_kind_blocks(conn, args.all_kind, args.per_block, progress=_indent)
        print(f"{args.all_kind}: block cards {n}")
        return 0
    if not args.groups:
        print("need --groups or --all-kind")
        return 2
    total = 0
    for g in args.groups.split(","):
        n = build_blocks(conn, g.strip(), args.blocks, args.per_block,
                         progress=_indent, draft=args.draft)
        print(f"{g.strip()}: block cards {n}")
        total += n
    print(f"total {total}")
    return 0


def cmd_htr(args) -> int:
    from .htr.run import load_router, plan, run
    conn = db.init()
    kinds = args.kinds.split(",") if args.kinds else None
    if args.dry_run:
        if args.second:
            from .htr.run import plan_second
            todo = plan_second(conn, load_router(), args.redo)
        else:
            todo = plan(conn, load_router(), args.redo)
        if kinds:
            todo = [it for it in todo if it["kind"] in set(kinds)]
        by: dict[tuple, int] = {}
        for it in todo:
            # The second pass has no routed_by -- there the line class picks the engine.
            key = (it["engine"], it["lang"], it.get("routed_by", it["kind"]))
            by[key] = by.get(key, 0) + 1
        print(f"lines to run: {len(todo)}")
        for (e, lang, why), n in sorted(by.items(), key=lambda x: -x[1]):
            print(f"  {e:<20}{str(lang or ''):<10}{why:<10}{n:>7}")
        return 0
    if args.second:
        from .htr.run import run_second
        st = run_second(conn, args.limit, args.redo, progress=_indent, kinds=kinds)
        print(f"\nsecond hypotheses: {st['lines']} in {st['seconds']} s")
        tot = max(st["agree"] + st["dispute"], 1)
        print(f"  engines agree (distance <= 0.5): {st['agree']} ({100 * st['agree'] / tot:.0f}%)")
        print(f"  engines disagree:                {st['dispute']}"
              f" ({100 * st['dispute'] / tot:.0f}%)")
        print(f"  by engine: {st['by_engine']}")
        return 0
    st = run(conn, args.limit, args.redo, progress=_indent, kinds=kinds)
    print(f"\nlines read: {st['lines']} in {st['seconds']} s")
    print(f"  empty: {st['empty']}; image missing: {st['skipped_missing']}")
    print(f"  by engine: {st['by_engine']}")
    print(f"  routed by: {st['by_routed']}")
    return 0


def cmd_lineclass(args) -> int:
    from .htr.lineclass import validate
    conn = db.init()
    res = validate(conn, args.limit, progress=_indent)
    print(f"\nlines checked: {res['n']} in {res['seconds']} s;"
          f" model failures: {res['failed']}")
    print(f"overall match with operator labels: {res['accuracy']:.0%}")
    for k, v in res["by_kind"].items():
        worst = sorted(v["confused_with"].items(), key=lambda x: -x[1])
        worst = ", ".join(f"{a}x{b}" for a, b in worst if a != k)[:60]
        print(f"  {k:<18} {v['hit']:>3}/{v['n']:<3} {v['accuracy']:.0%}"
              + (f"   confused with: {worst}" if worst else ""))
    out = DATA / "htr" / "lineclass.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_json_mod.dumps(res, ensure_ascii=False, indent=1))
    print(f"table: {out}")
    return 0


def cmd_bench(args) -> int:
    from .htr.bench import run
    conn = db.init()

    def progress(kind, label, row):
        if row.get("skipped"):
            print(f"  {kind:17} {label:28} - {row['skipped']}", flush=True)
            return
        print(f"  {kind:17} {label:28} n={row['n']:3} clean={row['soft_cer_clean']}"
              f"  overall={row['soft_cer']}"
              + (f"  unseen-docs={row['soft_cer_unseen']} (n={row['n_unseen']})"
                 if row.get("n_unseen") else ""), flush=True)

    res = run(conn, progress,
              variant_set=args.variants.split(",") if args.variants else None,
              only_engines=args.engines.split(",") if args.engines else None)
    print(f"\nground-truth lines: {res['n_lines']};"
          f" table: data/htr/{res.get('file', 'bench.json')}")
    for kind, table in res["by_kind"].items():
        best = table[0] if table else None
        if best:
            print(f"  {kind:17} -> {best['label']} (clean CER {best['soft_cer_clean']})")
            # The gain from upscaling is only visible next to the same engine on raw.
            raw = next((t for t in table if t["engine"] == best["engine"]
                        and t["variant"] == "raw"), None)
            if raw and raw is not best and raw["soft_cer_clean"]:
                d = raw["soft_cer_clean"] - best["soft_cer_clean"]
                print(f"  {'':17}   (same engine on raw: {raw['soft_cer_clean']},"
                      f" gain {d:+.3f})")
    return 0


def cmd_snapshot(args) -> int:
    from .remote import snapshot
    snapshot(Path(args.path))
    print(args.path)
    return 0


def cmd_job(args) -> int:
    from .remote import JOBS, job_add, job_claim, job_finish, job_progress
    conn = db.init()
    if args.action == "add":
        if not args.arg:
            print("job kinds:", ", ".join(JOBS))
            return 2
        try:
            print(job_add(conn, args.arg, args.note, args.priority))
        except KeyError as exc:
            print(exc.args[0], file=sys.stderr)
            return 2
    elif args.action == "claim":
        job = job_claim(conn, args.arg or "worker")
        print(_json_mod.dumps(job, ensure_ascii=False) if job else "")
    elif args.action == "finish":
        log = Path(args.log_file).read_text() if args.log_file else ""
        job_finish(conn, int(args.arg), args.state, log)
    elif args.action == "progress":
        print(job_progress(conn, int(args.arg), args.state or "", args.worker))
    elif args.action == "requeue":
        cur = conn.execute("UPDATE compute_job SET state='queued', worker=NULL, started_at=NULL"
                           " WHERE state='running' AND worker=?", (args.arg or "",))
        conn.commit()
        print(cur.rowcount)
    elif args.action == "list":
        for r in conn.execute("SELECT id, kind, state, worker, created_at, finished_at"
                              " FROM compute_job ORDER BY id DESC LIMIT 30"):
            print(" | ".join(str(x) for x in r))
        print("job kinds:", ", ".join(JOBS))
    return 0


def cmd_import_results(args) -> int:
    from .remote import import_results
    conn = db.init()
    print(import_results(conn, Path(args.path)))
    return 0


def cmd_models(args) -> int:
    from .htr import engines, models
    if args.push_to_hub:
        models.push_to_hub(progress=_say)
        return 0
    if args.prune or args.prune_apply:
        models.prune(apply=args.prune_apply, progress=_say)
        return 0
    if args.download:
        if args.router:
            st = models.download_for_router(progress=_say)
        else:
            st = models.download(args.repo or None, _say)
        if any(v != "ok" for v in st.values()):
            return 1
    for e in sorted(engines.ENGINES):
        print(f"  {e:20} {'present' if engines.available(e) else 'missing'}")
    return 0


def cmd_sync(args) -> int:
    from .remote import HubNotConfigured
    from .sync import sync_loop, sync_once
    if args.loop:
        return sync_loop(args.interval, _say)
    try:
        print(sync_once())
    except HubNotConfigured as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


def cmd_sync_import(args) -> int:
    from .sync import export_changes, import_changes
    conn = db.init()
    st = import_changes(conn, _json_mod.loads(Path(args.path).read_text()))
    out = export_changes(conn, args.since_decision, args.since_task)
    Path(args.out).write_text(_json_mod.dumps(out, ensure_ascii=False))
    print(_json_mod.dumps({"imported": st, "exported": len(out["decisions"])},
                          ensure_ascii=False))
    return 0


def cmd_worker(args) -> int:
    from .remote import worker
    return worker(args.loop, args.interval, _say)


def _base_url() -> str:
    return cfg("web", "public_url") or f"http://127.0.0.1:{cfg('web', 'port')}"


def cmd_invite(args) -> int:
    from .review.app import create_invite
    conn = db.init()
    if args.action == "add":
        if not args.arg:
            print("usage: metrikon invite add NAME [--owner]", file=sys.stderr)
            return 2
        inv_id, token = create_invite(conn, args.arg, "owner" if args.owner else "reviewer",
                                      "cli")
        print(f"#{inv_id} {args.arg}: {(args.base_url or _base_url()).rstrip('/')}/?t={token}")
    elif args.action == "list":
        for r in conn.execute("SELECT id, name, role, created_at, last_seen_at, revoked_at"
                              " FROM invite ORDER BY id"):
            print(" | ".join("" if x is None else str(x) for x in r))
    elif args.action == "revoke":
        conn.execute("UPDATE invite SET revoked_at = datetime('now','localtime')"
                     " WHERE id = ? AND revoked_at IS NULL", (int(args.arg),))
        conn.commit()
        print("revoked")
    return 0


def cmd_queue(args) -> int:
    from .review.tasks import (build_class_tasks, build_failed_stitch_tasks,
                               build_orientation_tasks, build_stitch_tasks)
    conn = db.init()
    n = build_stitch_tasks(conn)
    nf = build_failed_stitch_tasks(conn)
    nc = build_class_tasks(conn, threshold=args.class_threshold, limit=args.class_limit)
    no = build_orientation_tasks(conn)
    total = conn.execute("SELECT COUNT(*) FROM review_task WHERE state='open'").fetchone()[0]
    print(f"orientation cards:               {no}")
    print(f"stitching cards (uncertain):     {n}")
    print(f"stitching cards (failed):        {nf}")
    print(f"classification cards:            {nc}")
    print(f"open cards in the queue: {total}")
    return 0


def _lan_ips() -> list[str]:
    import socket
    import subprocess
    ips: list[str] = []
    try:
        out = subprocess.run(["ipconfig", "getifaddr", "en0"],
                             capture_output=True, text=True, timeout=3)
        if out.returncode == 0 and out.stdout.strip():
            ips.append(out.stdout.strip())
    except Exception:
        pass
    if not ips:
        try:
            # A UDP "connect" sends nothing; it only asks the OS which local
            # address would be used for outbound traffic.
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 80))
            ips.append(s.getsockname()[0])
            s.close()
        except Exception:
            pass
    return ips


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def cmd_serve(args) -> int:
    """Start the web review queue.

    Auth modes (``[web] auth_mode``, env METRIKON_AUTH_MODE, or flags):
      header -- trust the user header set by a reverse proxy that does the
                login (e.g. Cloudflare Access). Only safe if the app is
                reachable ONLY through that proxy, hence loopback is enforced:
                anyone who can reach the port directly can forge the header.
      invite -- personal invite links (``metrikon invite add NAME``); the token
                lives in an HttpOnly cookie. Safe behind any TLS proxy.
      lan    -- local network, optional shared token; the proxy header is NOT
                trusted at all, reviewers type their own name.
      dev    -- loopback only, one fixed user (``--dev-user``).
    """
    import uvicorn

    if args.dev_user:
        mode = "dev"
    elif args.lan:
        # Personal invites configured for the service are not overridden by --lan.
        mode = "invite" if os.environ.get("METRIKON_AUTH_MODE") == "invite" else "lan"
    else:
        mode = args.mode or os.environ.get("METRIKON_AUTH_MODE") or cfg("web", "auth_mode")
    if mode not in ("header", "invite", "lan", "dev"):
        print(f"unknown auth mode: {mode} (header | invite | lan | dev)", file=sys.stderr)
        return 2
    os.environ["METRIKON_AUTH_MODE"] = mode
    port = args.port or int(cfg("web", "port"))
    host = args.host or ("0.0.0.0" if mode == "lan" else cfg("web", "host"))
    proxied = False

    if mode == "header":
        if host not in LOOPBACK:
            print(f"refusing to listen on {host} in header mode: the auth header"
                  f" ({cfg('web', 'auth_header')}) can only be trusted when the app is"
                  " reachable exclusively through the reverse proxy. Listen on 127.0.0.1"
                  " and expose it through the proxy (see docs/DEPLOY.md).", file=sys.stderr)
            return 2
        proxied = True
        print(f"mode: trusted proxy header {cfg('web', 'auth_header')} on {host}:{port}")
    elif mode == "invite":
        proxied = True
        print(f"mode: personal invites (metrikon invite add NAME) on {host}:{port}")
    elif mode == "lan":
        # On a local network a proxy auth header is just text from the client
        # and anyone can set it, hence a separate mode with a shared token.
        # The token is optional: without it everyone on the network gets in.
        # On a server the token comes from the service's EnvironmentFile.
        token = args.token or os.environ.get("METRIKON_LAN_TOKEN", "")
        os.environ["METRIKON_LAN_TOKEN"] = token
        suffix = f"/?t={token}" if token else ""
        print("mode: local network" + (" (shared token)" if token else " (no token)") + "\n")
        if host in LOOPBACK:
            print(f"  http://127.0.0.1:{port}{suffix}")
        else:
            for ip in _lan_ips() or ["<your-ip>"]:
                print(f"  http://{ip}:{port}{suffix}")
        print("\nEveryone enters their own name; it signs their decisions.")
        if not token:
            print("Anyone on your network has access.\n")
        else:
            print("Open the link once - the token is kept in a cookie.\n")
    else:
        os.environ["METRIKON_DEV_USER"] = args.dev_user or os.environ.get(
            "METRIKON_DEV_USER", "")
        host = "127.0.0.1"
        print(f"mode: local development, user {os.environ['METRIKON_DEV_USER'] or '(none)'}")

    sys.stdout.flush()
    kw = {"proxy_headers": True, "forwarded_allow_ips": "127.0.0.1"} if proxied else {}
    uvicorn.run("metrikon.review.app:app", host=host, port=port, reload=args.reload, **kw)
    return 0


def cmd_stats(args) -> int:
    conn = db.connect()
    q = conn.execute
    print(f"documents  {q('SELECT COUNT(*) FROM document').fetchone()[0]}")
    print(f"passes     {q('SELECT COUNT(*) FROM scan_pass').fetchone()[0]}")
    print(f"sheets     {q('SELECT COUNT(*) FROM sheet').fetchone()[0]}")
    print("\nby folder:")
    for r in q("SELECT folder, COUNT(*) n FROM document GROUP BY folder ORDER BY n DESC"):
        print(f"  {r['n']:4d}  {r['folder']}")
    print("\npass resolution:")
    for r in q("SELECT dpi, COUNT(*) n FROM scan_pass GROUP BY dpi ORDER BY n DESC LIMIT 8"):
        print(f"  {r['n']:4d}  {r['dpi']} dpi")
    row = q("SELECT COUNT(*) n FROM scan_pass WHERE legacy_text IS NOT NULL").fetchone()
    print(f"\nwith an embedded OCR text layer: {row['n']}")
    return 0


def _take_project(argv: list[str]) -> str | None:
    """Remove a leading ``-C DIR`` / ``--project DIR`` / ``--project=DIR``."""
    if argv and argv[0] in ("-C", "--project") and len(argv) > 1:
        folder = argv[1]
        del argv[:2]
        return folder
    if argv and argv[0].startswith("--project="):
        return argv.pop(0).split("=", 1)[1]
    return None


def main(argv=None) -> int:
    from . import config
    argv = list(sys.argv[1:] if argv is None else argv)
    folder = _take_project(argv)
    if folder is not None:
        target = Path(folder).expanduser().resolve()
        if target != config.PROJECT:
            # Paths are resolved once, at import: start again with the project pinned.
            os.environ["METRIKON_PROJECT"] = str(target)
            for k in ("METRIKON_HOME", "METRIKON_CONFIG", "METRIKON_DATA", "METRIKON_DB"):
                os.environ.pop(k, None)
            os.execv(sys.executable, [sys.executable, "-m", "metrikon", *argv])
    config.export_env()

    p = argparse.ArgumentParser(
        prog="metrikon",
        usage="metrikon [-C PROJECT] COMMAND ...",
        description=f"{cfg('archive', 'name')}: digitisation pipeline for metrical books"
                    " and family archives. Project: "
                    f"{config.PROJECT} (choose another with -C PROJECT).",
        epilog="Start with: metrikon init <folder>, then metrikon add <scans>,"
               " then metrikon run.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND", prog="metrikon")

    # ---- project
    pin = sub.add_parser("init", help="create a project folder (config, routing table, database)")
    pin.add_argument("folder", nargs="?",
                     help="the project folder (default: the current project)")
    pin.add_argument("--name", help="archive name shown in the UI and exports")
    pin.add_argument("--languages", help="ISO 639-1 codes in the documents, e.g. pl,la,de,uk")
    pin.add_argument("--target-language",
                     help="language of normalised text, translations and answers")
    pin.set_defaults(fn=cmd_init)

    pa = sub.add_parser("add", help="add scans: folders, zips, PDFs, images (repeat-safe)")
    pa.add_argument("paths", nargs="+", metavar="PATH")
    pa.add_argument("--images", choices=["per-folder", "per-file"], default="per-folder",
                    help="images of one folder form one document (default) or one each")
    pa.add_argument("--limit", type=int, help="only the first N documents")
    pa.add_argument("--dry-run", action="store_true", help="only show what would be added")
    pa.add_argument("-v", "--verbose", action="store_true", help="one line per document")
    pa.set_defaults(fn=cmd_add)

    pst_ = sub.add_parser("status", help="what is done, what is left, what is next")
    pst_.set_defaults(fn=cmd_status)

    prn = sub.add_parser("run", help="run every stage that has work left and its tools present")
    prn.add_argument("--until", metavar="STAGE", help="stop after this stage")
    prn.add_argument("--only", metavar="STAGES", help="only these stages, comma-separated")
    prn.add_argument("--dry-run", action="store_true", help="only show what would run")
    prn.add_argument("--queue-heavy", action="store_true",
                     help="hub + worker: queue heavy stages as jobs instead of running them")
    prn.set_defaults(fn=cmd_run)

    pdo = sub.add_parser("doctor", help="check dependencies, tools, models and configuration")
    pdo.add_argument("-v", "--verbose", action="store_true")
    pdo.set_defaults(fn=cmd_doctor)

    # ---- documentary books, family testimony, research plan (metrikon.books)
    from . import books
    books.register(sub)

    # ---- ingest and sheets
    pi = sub.add_parser("ingest", help="(kept for 0.1 scripts) same as: add ZIP")
    pi.add_argument("zip")
    pi.add_argument("--limit", type=int, help="limit the number of documents (for tests)")
    pi.set_defaults(fn=cmd_ingest)

    pst = sub.add_parser("stitch", help="find multi-pass scans")
    pst.add_argument("--new", action="store_true",
                     help="only documents never compared before (what `run` uses)")
    pst.set_defaults(fn=cmd_stitch)
    sub.add_parser("assemble", help="stitch confirmed groups into sheets"
                   ).set_defaults(fn=cmd_assemble)
    sub.add_parser("apply", help="apply operator decisions").set_defaults(fn=cmd_apply)

    pc = sub.add_parser("classify", help="classify sheets")
    pc.add_argument("--vlm", action="store_true", help="add the visual (VLM) layer")
    pc.add_argument("--vlm-only", action="store_true",
                    help="visual layer only, do not recompute the cheap one")
    pc.add_argument("--limit", type=int, help="limit the number of sheets")
    pc.add_argument("--vlm-all", action="store_true",
                    help="visual layer for ALL sheets, not only uncertain ones")
    pc.add_argument("--rotated", action="store_true",
                    help="reclassify sheets that the segment stage rotated")
    pc.set_defaults(fn=cmd_classify)

    pd = sub.add_parser("dedup", help="apply duplicate scans")
    pd.add_argument("--dry-run", action="store_true")
    pd.set_defaults(fn=cmd_dedup)

    pt = sub.add_parser("templates", help="grid descriptors of printed forms")
    pt.add_argument("--threshold", type=float, default=0.55)
    pt.add_argument("--verify", action="store_true",
                    help="confirm candidates with SIFT and build clusters")
    pt.set_defaults(fn=cmd_templates)

    pg = sub.add_parser("segment", help="orientation and line segmentation (Kraken)")
    pg.add_argument("--limit", type=int, help="limit the number of sheets")
    pg.add_argument("--sheet", action="append", help="only this sheet (repeatable)")
    pg.add_argument("--redecide", action="store_true",
                    help="recompute orientation from stored features, without Kraken")
    pg.set_defaults(fn=cmd_segment)

    pss = sub.add_parser("split-sheet", help="cut a document out of a scan into its own sheet")
    pss.add_argument("sheet", help="sheet id, e.g. example-parish/1850/000")
    pss.add_argument("--box", required=True, help="x,y,w,h on the upright sheet image")
    pss.add_argument("--no-deskew", action="store_true", help="do not correct skew")
    pss.add_argument("--rotate", type=int, default=0, choices=[0, 90, 180, 270],
                     help="rotate the cut-out clockwise (the segment stage never sets 180)")
    pss.add_argument("--keep", action="store_true",
                     help="copy instead of cut: two texts on top of each other")
    pss.set_defaults(fn=cmd_split_sheet)

    # ---- handwritten text recognition
    pe = sub.add_parser("gt", help="ground-truth lines: transcription cards with a draft")
    pe.add_argument("--per-group", type=int, default=30)
    pe.add_argument("--groups", help="sample only these groups, comma-separated")
    pe.add_argument("--no-draft-share", type=float, default=0.2,
                    help="share of lines without a draft: the one yardstick shared by all engines")
    pe.add_argument("--dry-run", action="store_true", help="only show the sample")
    pe.set_defaults(fn=cmd_gt)

    pbl = sub.add_parser("blocks", help="block cards: a dozen lines of one page at once")
    pbl.add_argument("--groups", help="comma-separated")
    pbl.add_argument("--blocks", type=int, default=5, help="blocks per group")
    pbl.add_argument("--draft", choices=["cloud-block"],
                     help="draft from the cloud model reading the whole block,"
                          " not from the group's engine")
    pbl.add_argument("--all-kind", help="all not yet annotated lines of this class (full coverage)")
    pbl.add_argument("--per-block", type=int, default=12, help="lines per block")
    pbl.add_argument("--eval-unseen", metavar="CLASS",
                     help="evaluation blocks without a draft from not yet annotated documents")
    pbl.add_argument("--doc-like", help="with --eval-unseen: only documents whose name contains this")
    pbl.add_argument("--doubtful-short", metavar="CLASS",
                     help="fragments of 1-3 doubtful lines as cards for people"
                          " (full blocks go to the stronger cloud model)")
    pbl.add_argument("--engine",
                     help="with --doubtful-short: whose reading counts as doubtful"
                          " (default: 'cloud:<[cloud] model> block')")
    pbl.set_defaults(fn=cmd_blocks)

    pah = sub.add_parser("apply-human", help="human transcriptions into the main text layer")
    pah.set_defaults(fn=cmd_apply_human)

    pl_ = sub.add_parser("lineclass", help="check VLM classification of LINES against operator labels")
    pl_.add_argument("--limit", type=int)
    pl_.set_defaults(fn=cmd_lineclass)

    pb = sub.add_parser("bench", help="compare engines x image variants on the ground truth")
    pb.add_argument("--variants", help="comma-separated: raw,x2,x2-sharp,x3 (default: all)")
    pb.add_argument("--engines", help="narrow the pool, e.g. tesseract (for a CPU-only hub)")
    pb.set_defaults(fn=cmd_bench)

    pf = sub.add_parser("finetune", help="fine-tune an engine with a LoRA adapter on your ground truth")
    pf.add_argument("--base", default="trocr-pl-metrical", help="base engine (see htr/finetune.py)")
    pf.add_argument("--out", help="adapter directory (default: <models>/ft/trocr-pl-ft)")
    pf.add_argument("--epochs", type=int)
    pf.add_argument("--group", help="script group: latin | kurrent | cyrillic")
    pf.add_argument("--rank", type=int)
    pf.add_argument("--alpha", type=int)
    pf.add_argument("--lr", type=float)
    pf.add_argument("--dropout", type=float)
    pf.add_argument("--pseudo", action="store_true",
                    help="add model-made labels (pseudo_label) to the training split only")
    pf.add_argument("--sweep", action="store_true",
                    help="search hyper-parameters on a subsample of the training split")
    pf.set_defaults(fn=cmd_finetune)

    pcf = sub.add_parser("confidence",
                         help="which predicts CER better: model confidence or engine agreement")
    pcf.add_argument("--kind", default="latin-cursive", help="line class")
    pcf.add_argument("--engine", required=True, help="engine to score, e.g. trocr-pl-ft")
    pcf.add_argument("--redo", action="store_true")
    pcf.set_defaults(fn=cmd_confidence)

    ph = sub.add_parser("htr", help="full run: read every line with its engine")
    ph.add_argument("--limit", type=int, help="take only this many lines (probe)")
    ph.add_argument("--redo", action="store_true", help="re-read lines already read")
    ph.add_argument("--dry-run", action="store_true", help="only show the routing")
    ph.add_argument("--kinds", help="comma-separated: only these line classes")
    ph.add_argument("--second", action="store_true",
                    help="a second engine on every line + agreement with the first")
    ph.set_defaults(fn=cmd_htr)

    pcl = sub.add_parser("cloud", help="cloud LLM/VLM ([cloud] in metrikon.toml): key, models, volume")
    pcl.add_argument("--models", action="store_true", help="list models offered by the endpoint")
    pcl.add_argument("--try-line", help="path to a line PNG: a test request")
    pcl.add_argument("--run", action="store_true",
                     help="read --kinds with the cloud model and write the main text layer")
    pcl.add_argument("--budget", type=int,
                     help="token ceiling (input + output) for this run")
    pcl.add_argument("--budget-usd", type=float,
                     help="USD ceiling for this run (overrides [cloud] budget_usd)")
    pcl.add_argument("--blocks", action="store_true",
                     help="with --run: blocks of 12 adjacent lines with page context")
    pcl.add_argument("--limit", type=int, help="with --run --blocks: only this many blocks")
    pcl.add_argument("--redo-from", help="with --blocks: re-read lines of this engine")
    pcl.add_argument("--min-disagree", type=float,
                     help="with --redo-from: only blocks with mean disagreement above this")
    pcl.add_argument("--min-lines", type=int, default=1,
                     help="with --blocks: skip shorter blocks (fragments go to people)")
    pcl.add_argument("--answer-blocks", action="store_true",
                     help="answer open evaluation blocks on behalf of the cloud model")
    pcl.add_argument("--empty", action="store_true",
                     help="with --run: only lines the previous engine read as empty")
    pcl.add_argument("--groups", help="with --bench: only these groups (e.g. latin-cursive)")
    pcl.add_argument("--bench", type=int, metavar="N",
                     help="small benchmark: up to N ground-truth lines per group vs current text")
    pcl.add_argument("--kinds", default="unknown,kurrent,mixed",
                     help="line classes for the volume estimate / run")
    pcl.set_defaults(fn=cmd_cloud)

    # ---- text layers, facts, persons
    pla = sub.add_parser("layers", help="normalised text layer and translation")
    pla.add_argument("--limit", type=int, help="only this many sheets (probe)")
    pla.add_argument("--redo", action="store_true", help="recompute what is done")
    pla.add_argument("--dry-run", action="store_true", help="how many lines pass the gates")
    pla.add_argument("--no-translate", action="store_true", help="normalisation only")
    pla.add_argument("--redo-rejected", action="store_true",
                     help="once more only the rejected ones (to keep a draft for people)")
    pla.add_argument("--cards", action="store_true", help="rejected ones -> norm-check cards")
    pla.add_argument("--apply", action="store_true", help="apply norm-check decisions")
    pla.set_defaults(fn=cmd_layers)

    pfa = sub.add_parser("facts", help="structured facts from the text")
    pfa.add_argument("--limit", type=int, help="only this many sheets (probe)")
    pfa.add_argument("--redo", action="store_true", help="re-parse sheets already done")
    pfa.add_argument("--dry-run", action="store_true", help="which document types have schemas")
    pfa.add_argument("--reground", action="store_true",
                     help="re-check facts against the current line text")
    pfa.add_argument("--drop", action="store_true",
                     help="with --reground: delete facts that lost their grounding")
    pfa.set_defaults(fn=cmd_facts)

    pfc = sub.add_parser("fact-cards", help="rejected fact values -> cards for people, per sheet")
    pfc.add_argument("--apply", action="store_true", help="apply decisions from the cards")
    pfc.add_argument("--reconsider", action="store_true",
                     help="re-check rejected values, also in neighbouring lines")
    pfc.set_defaults(fn=cmd_fact_cards)

    ppe = sub.add_parser("persons", help="person mentions with attributes and relations")
    ppe.add_argument("--model", help="default: [cloud] model")
    ppe.add_argument("--limit", type=int)
    ppe.add_argument("--redo", action="store_true")
    ppe.set_defaults(fn=cmd_persons)

    pid_ = sub.add_parser("identity", help="mentions -> persons (Splink), merge cards")
    pid_.add_argument("--cards", action="store_true", help="create review cards (same-person etc.)")
    pid_.set_defaults(fn=cmd_identity)

    pge = sub.add_parser("gedcom", help="family tree as GEDCOM 5.5.1 (Gramps)")
    pge.add_argument("--out", help="file; default data/export/archive.ged")
    pge.set_defaults(fn=cmd_gedcom)

    from .land.cli import add_arguments as _land_args, cmd_land
    pla2 = sub.add_parser("land", help="plots of the family: draft from the papers, check, map page")
    _land_args(pla2)
    pla2.set_defaults(fn=cmd_land)

    psi = sub.add_parser("search-index", help="rebuild the full-text search index")
    psi.add_argument("--no-embed", action="store_true",
                     help="no embeddings for the chat (FTS only, no cloud calls)")
    psi.set_defaults(fn=cmd_search_index)

    pask = sub.add_parser("ask", help="ask the archive (answer with citations)")
    pask.add_argument("question", nargs="+")
    pask.set_defaults(fn=cmd_ask)

    # ---- review queue and web
    pq = sub.add_parser("queue", help="fill the review queue")
    pq.add_argument("--class-threshold", type=float, default=0.6)
    pq.add_argument("--class-limit", type=int, default=120,
                    help="how many classification cards to create at once")
    pq.set_defaults(fn=cmd_queue)

    pi_ = sub.add_parser("invite", help="personal invites: add NAME [--owner] / list / revoke ID")
    pi_.add_argument("action", choices=["add", "list", "revoke"])
    pi_.add_argument("arg", nargs="?")
    pi_.add_argument("--owner", action="store_true")
    pi_.add_argument("--base-url", help="public URL of the review site (default: [web] public_url)")
    pi_.set_defaults(fn=cmd_invite)

    ps = sub.add_parser("serve", help="run the web review queue")
    ps.add_argument("--port", type=int, help="default: [web] port")
    ps.add_argument("--host", help="listen address (default: [web] host; 0.0.0.0 with --lan)")
    ps.add_argument("--mode", choices=["header", "invite", "lan", "dev"],
                    help="auth mode (default: METRIKON_AUTH_MODE, else [web] auth_mode)")
    ps.add_argument("--dev-user", help="dev mode: fixed user, loopback only")
    ps.add_argument("--lan", action="store_true",
                    help="open to the local network (optional shared token)")
    ps.add_argument("--token", help="lan mode: fixed shared token")
    ps.add_argument("--reload", action="store_true")
    ps.set_defaults(fn=cmd_serve)

    sub.add_parser("stats", help="what is in the database").set_defaults(fn=cmd_stats)

    # ---- hub / worker
    pn = sub.add_parser("snapshot", help="consistent copy of the database (for a worker)")
    pn.add_argument("path")
    pn.set_defaults(fn=cmd_snapshot)

    pj = sub.add_parser("job", help="heavy-compute queue on the hub: add/claim/finish/list")
    pj.add_argument("action",
                    choices=["add", "claim", "finish", "list", "requeue", "progress"])
    pj.add_argument("arg", nargs="?", help="job kind | worker name | job id")
    # For finish this is the state, for progress an arbitrary progress line.
    pj.add_argument("state", nargs="?")
    pj.add_argument("--note")
    pj.add_argument("--priority", type=int, default=0, help="higher = earlier; default 0")
    pj.add_argument("--worker", help="with progress: also refresh the worker heartbeat")
    pj.add_argument("--log-file")
    pj.set_defaults(fn=cmd_job)

    pr = sub.add_parser("import-results", help="on the hub: merge machine layers from a worker")
    pr.add_argument("path")
    pr.set_defaults(fn=cmd_import_results)

    pw = sub.add_parser("worker", help="on a worker: claim jobs from the hub and compute")
    pw.add_argument("--loop", action="store_true")
    pw.add_argument("--interval", type=int, default=60)
    pw.set_defaults(fn=cmd_worker)

    py = sub.add_parser("sync", help="on a worker: exchange human decisions with the hub")
    py.add_argument("--loop", action="store_true")
    py.add_argument("--interval", type=int, default=60)
    py.set_defaults(fn=cmd_sync)

    pz = sub.add_parser("sync-import", help="on the hub: accept a worker's changes, return ours")
    pz.add_argument("path")
    pz.add_argument("--since-decision", type=int, default=0)
    pz.add_argument("--since-task", type=int, default=0)
    pz.add_argument("--out", required=True)
    pz.set_defaults(fn=cmd_sync_import)

    pm = sub.add_parser("models", help="which models are present; --download fetches missing ones")
    pm.add_argument("--download", action="store_true")
    pm.add_argument("--repo", action="append", help="only this Hugging Face repo (repeatable)")
    pm.add_argument("--router", action="store_true",
                    help="with --download: only the models the routing table ([paths] router) uses")
    pm.add_argument("--push-to-hub", action="store_true",
                    help="copy the weights to the model mirror on the hub")
    pm.add_argument("--prune", action="store_true",
                    help="show what could be removed and how much space it frees")
    pm.add_argument("--prune-apply", action="store_true", help="actually remove it")
    pm.set_defaults(fn=cmd_models)

    # ---- plugins (entry points "metrikon.plugins"), after every built-in command so
    # that a plugin taking a built-in name fails alone instead of breaking metrikon
    from . import plugins
    plugins.load(sub)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
