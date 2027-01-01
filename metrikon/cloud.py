"""Remote LLM/VLM as an HTR engine for what does not read locally.

Why: Kurrent, mixed lines and sheets with an unknown script are where local
models are weak or unmeasured. Large VLMs read historical handwriting
noticeably better than 300M-parameter TrOCR models, but they also invent
more convincingly, so first measure on the ground truth (``bench``), and only
then run.

Provider-neutral: any OpenAI-compatible HTTP API (``POST {base_url}/chat/completions``,
``POST {base_url}/embeddings``; images as ``image_url`` data URIs; JSON mode
via ``response_format``). Configured in ``[cloud]``; an empty ``base_url``
disables every call. The API key is read from the environment variable
named by ``[cloud] api_key_env`` (default ``METRIKON_LLM_API_KEY``), or from
``~/.config/metrikon/cloud.key`` (outside the repository, mode 600); local
endpoints that need no key work without one.

Requests are light (a line image in, a line of text back), so they can go
from the hub; a worker is not needed for them.

Spending guard: ``[cloud] budget_usd`` with ``usd_per_mtok_in/out`` stops new
requests once the estimated cost of this process reaches the budget; text
already read stays in the cache. ``METRIKON_CLOUD_BUDGET`` (or assigning
``cloud.BUDGET``) adds a ceiling in tokens.

Public API (callers must not talk to the provider directly)::

    enabled() -> bool
    api_key() -> str | None
    list_models() -> list[str]
    model() / pro_model() / text_model() / embed_model() -> str
    cache_path(tag="") -> Path
    spent_usd() -> float;  over_budget() -> bool;  usage (dict)
    transcribe(path, hint=None, retries=6, prompt=None, json_mode=False,
               max_out=None, model_name=None, schema=None, images=None,
               media=None, budget=True) -> str | None
    transcribe_many(paths, cache, hints=None, progress=None) -> dict[str, str]
    transcribe_ctx(image, k, retries=6) -> str | None
    transcribe_block(image, n, max_out=None) -> list[str] | None
    transcribe_block_kinds(image, n) -> list[dict] | None
    generate(prompt, model_name=None, json_mode=False, max_out=4096) -> str | None
    generate_structured(prompt, model_name=None, schema=None, max_out=8192,
                        image=None) -> str | None
    embed(texts, model=None) -> list[list[float]]
    clean(text) -> str
    bench(conn, per_group=40, progress=None, only=None) -> dict
    bench_context(conn, line_ids, around=2, progress=None) -> dict
    run(conn, kinds, progress=None, chunk=200, limit=None, empty=False) -> dict
    run_blocks(conn, kinds, progress=None, per_block=12, chunk=40, limit=None,
               redo_from=None, min_disagree=None, min_lines=1) -> dict
    answer_open_blocks(conn, eval_only=True, progress=None) -> dict

Engine / reviewer labels written to the database: ``cloud:<model>`` and
``cloud:<model> block``. Lines marked ``human`` or ``curated:*`` are never
re-read.
"""
from __future__ import annotations

import base64
import collections
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import DATA, cfg, env
from .vlm import languages_text, years_text


def base_url() -> str:
    return str(env("CLOUD_BASE_URL") or cfg("cloud", "base_url", "") or "").rstrip("/")


# Kept as a module constant for callers that print where requests go.
API = base_url()
KEY_FILE = Path.home() / ".config" / "metrikon" / "cloud.key"
# Parallel requests. Some providers answer a burst from many threads with
# transient 403/429 and let the same key in a minute later; requests are
# retried, but if that happens a lot, lower this.
WORKERS = int(env("CLOUD_WORKERS") or cfg("cloud", "workers", 8))
TIMEOUT_S = int(env("CLOUD_TIMEOUT") or cfg("cloud", "timeout", 120))
# Ceiling in tokens (input + output) per process; 0 = none. Set deliberately,
# through the environment or by assigning cloud.BUDGET from the CLI.
BUDGET = int(env("CLOUD_BUDGET") or 0)
# Ceiling in USD per process; 0 = no USD guard. Needs the prices below.
BUDGET_USD = float(env("CLOUD_BUDGET_USD") or cfg("cloud", "budget_usd", 0.0) or 0.0)
PRICE_IN = float(cfg("cloud", "usd_per_mtok_in", 0.0) or 0.0)
PRICE_OUT = float(cfg("cloud", "usd_per_mtok_out", 0.0) or 0.0)
# Image detail hint ("low" | "high" | "auto"); empty = not sent. A line image
# is a few hundred pixels; a high-resolution mode only multiplies input
# tokens (in our experiments over a thousand tokens for a ~400x90 line).
MEDIA = env("CLOUD_IMAGE_DETAIL") or cfg("cloud", "image_detail", "")
# Reasoning effort for "thinking" models; empty = try the cheapest levels.
REASONING = env("CLOUD_REASONING") or cfg("cloud", "reasoning_effort", "")


class BudgetExceeded(RuntimeError):
    pass


class CloudDisabled(RuntimeError):
    pass


_DOC = f"a historical document ({years_text()})"
_LANGS = languages_text(german_scripts=True)

PROMPT = f"""This image is ONE line cut from {_DOC}. It may be in {_LANGS};
handwritten, printed, or a printed form filled in by hand.

Transcribe exactly what is written on this line — a diplomatic transcription:
keep the original spelling, abbreviations, capitalisation, punctuation and
numbers; do not expand, modernise, translate or correct anything. Do not add
text that is not visible (no words cut off at the edges, no neighbouring lines).
If nothing legible is on the line, answer with an empty string.

Answer with the transcribed text only."""

# Spending of this process: tokens are money, and the operator must see them.
usage = {"requests": 0, "in_tokens": 0, "out_tokens": 0, "errors": 0, "usd": 0.0}
_lock = threading.Lock()


def enabled() -> bool:
    """Cloud calls are possible only with a configured endpoint."""
    return bool(base_url())


def api_key() -> str | None:
    """The API key, or None (also None while the cloud is disabled)."""
    if not enabled():
        return None
    name = cfg("cloud", "api_key_env", "METRIKON_LLM_API_KEY") or "METRIKON_LLM_API_KEY"
    k = os.environ.get(name)
    if k:
        return k.strip()
    if KEY_FILE.exists():
        return KEY_FILE.read_text().strip() or None
    return None


def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    k = api_key()
    if k:
        h["Authorization"] = f"Bearer {k}"
    return h


def _require() -> None:
    if not enabled():
        raise CloudDisabled("cloud engine disabled: set [cloud] base_url in metrikon.toml")
    if BUDGET_USD > 0 and not (PRICE_IN or PRICE_OUT):
        # A guard that cannot count is no guard: refuse rather than spend blind.
        raise CloudDisabled("[cloud] budget_usd is set but usd_per_mtok_in/out are 0;"
                            " set the prices or budget_usd = 0")


def _get(path: str, timeout: int = 30) -> dict:
    _require()
    req = urllib.request.Request(base_url() + path, headers=_headers())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def list_models() -> list[str]:
    """Models the endpoint offers (GET /models)."""
    d = _get("/models")
    return [m.get("id", "") for m in d.get("data", []) if m.get("id")]


def model() -> str:
    """Vision model for line/block HTR: METRIKON_CLOUD_MODEL or [cloud] model."""
    name = env("CLOUD_MODEL") or cfg("cloud", "model", "")
    if not name:
        raise CloudDisabled("no cloud model configured: set [cloud] model")
    return name


def pro_model() -> str:
    """Stronger model for doubtful cases; falls back to model()."""
    return env("CLOUD_MODEL_PRO") or cfg("cloud", "model_pro", "") or model()


def text_model() -> str:
    """Model for text-only tasks; falls back to model()."""
    return env("CLOUD_TEXT_MODEL") or cfg("cloud", "text_model", "") or model()


def embed_model() -> str:
    name = env("CLOUD_EMBED_MODEL") or cfg("cloud", "embed_model", "")
    if not name:
        raise CloudDisabled("no embedding model configured: set [cloud] embed_model")
    return name


def _is_pro(name: str | None = None) -> bool:
    pro = env("CLOUD_MODEL_PRO") or cfg("cloud", "model_pro", "")
    return bool(pro) and (name or model()) == pro


def _slug(name: str) -> str:
    return re.sub(r"[^\w.\-]+", "_", name)


def cache_path(tag: str = "") -> Path:
    """Answer cache of the current model. The model is in the name: otherwise
    answers of an old model version would pass for answers of the new one."""
    return DATA / "htr" / f"cloud{'-' + tag if tag else ''}-{_slug(model())}.json"


def spent_usd(u: dict | None = None) -> float:
    u = usage if u is None else u
    return (u["in_tokens"] * PRICE_IN + u["out_tokens"] * PRICE_OUT) / 1e6


def over_budget() -> bool:
    tokens = usage["in_tokens"] + usage["out_tokens"]
    return bool((BUDGET and tokens >= BUDGET)
                or (BUDGET_USD and spent_usd() >= BUDGET_USD))


def _budget_text() -> str:
    parts = []
    if BUDGET:
        parts.append(f"{BUDGET} tokens")
    if BUDGET_USD:
        parts.append(f"${BUDGET_USD:.2f}")
    return " / ".join(parts) or "budget"


def _tokens_text() -> str:
    t = f"tokens {usage['in_tokens']}+{usage['out_tokens']}"
    return t + (f" (~${spent_usd():.3f})" if PRICE_IN or PRICE_OUT else "")


# ── Optional request parameters ─────────────────────────────────────────────
# OpenAI-compatible servers differ in what they accept. Whatever a server
# rejects with 400 is remembered for this process and not sent again.

_rejected_reasoning: list[str] = []
_dropped: set[str] = set()


def _reasoning_opts() -> list[str]:
    """Reasoning levels from the stingiest, without those already rejected.

    Thinking of "reasoning" models is billed as output and gives almost
    nothing for copying one line: in our experiments a first trial request
    returned 4 words and almost 2,000 output tokens. So we start from the
    cheapest level; METRIKON_CLOUD_REASONING / [cloud] reasoning_effort
    forces a level (e.g. to think more on hard normalisation).
    """
    opts = [REASONING] if REASONING else ["none", "minimal", "low"]
    return [o for o in opts if o not in _rejected_reasoning]


def _image_part(pth, detail: str | None) -> dict:
    p = Path(pth)
    mime = "image/jpeg" if p.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    url = {"url": f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode()}"}
    if detail and "detail" not in _dropped:
        url["detail"] = detail
    return {"type": "image_url", "image_url": url}


def _schema_text(schema: dict) -> str:
    return ("\n\nAnswer with JSON that matches this JSON schema:\n"
            + json.dumps(schema, ensure_ascii=False))


def _append_text(body: dict, extra: str) -> None:
    content = body["messages"][-1]["content"]
    if isinstance(content, str):
        body["messages"][-1]["content"] = content + extra
    else:
        content[-1]["text"] += extra


def _adapt(body: dict, msg: str) -> bool:
    """Drop or replace the optional parameter a 400 complains about. True = retry.

    Exactly the value that was SENT is rejected: parallel threads get the
    same refusal, and rejecting "the first not yet rejected" would also strip
    a level that works.
    """
    low = msg.lower()
    with _lock:
        if "reasoning_effort" in body and "reasoning" in low:
            sent = body.pop("reasoning_effort")
            if sent not in _rejected_reasoning:
                _rejected_reasoning.append(sent)
            nxt = _reasoning_opts()
            if nxt:
                body["reasoning_effort"] = nxt[0]
            return True
        rf = body.get("response_format")
        if rf and any(w in low for w in ("response_format", "json_schema", "json_object")):
            if rf.get("type") == "json_schema":
                _dropped.add("json_schema")
                body["response_format"] = {"type": "json_object"}
                _append_text(body, _schema_text(rf["json_schema"]["schema"]))
            else:
                _dropped.add("response_format")
                body.pop("response_format")
            return True
        content = body["messages"][-1]["content"]
        has_detail = isinstance(content, list) and any(
            "detail" in (p.get("image_url") or {}) for p in content)
        if has_detail and "detail" in low and "image" in low:
            _dropped.add("detail")
            for p in content:
                (p.get("image_url") or {}).pop("detail", None)
            return True
        if "max_tokens" in body and "max_tokens" in low:
            _dropped.add("max_tokens")
            body["max_completion_tokens"] = body.pop("max_tokens")
            return True
        if "temperature" in body and "temperature" in low:
            _dropped.add("temperature")
            body.pop("temperature")
            return True
    return False


def _count(u: dict) -> None:
    pin = int(u.get("prompt_tokens") or 0)
    pout = int(u.get("completion_tokens") or 0)
    # Some servers leave thinking out of completion_tokens but count it in
    # total_tokens; thinking is billed as output.
    tot = int(u.get("total_tokens") or 0)
    pout = max(pout, tot - pin)
    with _lock:
        usage["requests"] += 1
        usage["in_tokens"] += pin
        usage["out_tokens"] += pout
        usage["usd"] = round(spent_usd(), 4)


def _call(path: str, body: dict, retries: int = 6) -> dict | None:
    """POST with retries. None = no answer after all retries (network)."""
    attempt = adapts = 0
    while attempt < retries:
        req = urllib.request.Request(base_url() + path, data=json.dumps(body).encode(),
                                     headers=_headers())
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as exc:
            # 429 and 5xx are transient: per-minute quota, overload. Anything
            # else is an error of the request or the key; a retry won't help.
            msg = exc.read().decode(errors="replace")
            if exc.code in (400, 422) and adapts < 10 and _adapt(body, msg):
                adapts += 1
                continue
            # 403 here is not only "no permission": some providers answer a
            # burst of requests the same way and let you in a minute later.
            # A truly revoked key exhausts the retries and fails with the
            # same text.
            if exc.code in (403, 429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(min(60, 2 ** attempt * 2))
                attempt += 1
                continue
            with _lock:
                usage["errors"] += 1
            raise RuntimeError(f"cloud {exc.code}: {msg[:300]}")
        except (TimeoutError, OSError):
            if attempt < retries - 1:
                time.sleep(min(60, 2 ** attempt * 2))
                attempt += 1
                continue
            with _lock:
                usage["errors"] += 1
            return None
    return None


def _message_text(d: dict) -> str:
    choice = (d.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content
                          if isinstance(p, dict) and p.get("type", "text") == "text")
    return re.sub(r"<think>.*?</think>", "", str(content), flags=re.S).strip()


def transcribe(path: Path | None, hint: str | None = None, retries: int = 6,
               prompt: str | None = None, json_mode: bool = False,
               max_out: int | None = None, model_name: str | None = None,
               schema: dict | None = None, images: list | None = None,
               media: str | None = None, budget: bool = True) -> str | None:
    """Text of one line. None = the model did not answer (not an empty line).

    path=None: a request without an image (text stages, see generate).
    images: several images as (caption, path); the caption goes as text
    before the image so the model knows what it is looking at.
    budget=False: outside the process ceiling (the archive chat lives in a
    long process and has its own daily limit).
    """
    _require()
    parts = []
    detail = media or MEDIA
    for item in ([(None, path)] if path is not None else []) + list(images or []):
        cap, pth = item if isinstance(item, tuple) else (None, item)
        if cap:
            parts.append({"type": "text", "text": cap})
        parts.append(_image_part(pth, detail))
    text = (prompt or PROMPT) + (f"\n\nHint: {hint}." if hint else "")
    if json_mode and schema and "json_schema" in _dropped:
        text += _schema_text(schema)
    if json_mode and "json" not in text.lower():
        # JSON mode of some servers demands the word in the messages.
        text += "\n\nAnswer with JSON only."
    content = parts + [{"type": "text", "text": text}] if parts else text
    body: dict = {"model": model_name or model(),
                  "messages": [{"role": "user", "content": content}]}
    if "temperature" not in _dropped:
        body["temperature"] = 0
    cap = max_out or (16384 if json_mode else 2048)
    body["max_completion_tokens" if "max_tokens" in _dropped else "max_tokens"] = cap
    if json_mode and "response_format" not in _dropped:
        if schema and "json_schema" not in _dropped:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "answer", "schema": schema}}
        else:
            body["response_format"] = {"type": "json_object"}
    opts = _reasoning_opts()
    if opts:
        body["reasoning_effort"] = opts[0]
    with _lock:
        if budget and over_budget():
            raise BudgetExceeded(f"ceiling of {_budget_text()} reached")
    d = _call("/chat/completions", body, retries)
    if d is None:
        return None
    _count(d.get("usage") or {})
    out = _message_text(d)
    return out if json_mode else " ".join(out.split())


def transcribe_many(paths: list[Path], cache: Path, hints: dict | None = None,
                    progress=None) -> dict[str, str]:
    """In parallel, with an on-disk cache: an interrupted run catches up only the rest.

    A refusal (None) is not cached: otherwise it would stay there forever as
    a "read" empty line.
    """
    _require()
    cache.parent.mkdir(parents=True, exist_ok=True)
    res = json.loads(cache.read_text()) if cache.exists() else {}
    todo = [p for p in paths if str(p) not in res]
    done = [0]

    def save():
        tmp = cache.with_suffix(cache.suffix + ".tmp")
        tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        tmp.replace(cache)

    def one(p):
        # One line is tens of tokens; a cap of 300 cuts off generation loops
        # that on table cells ate 400+ tokens per line.
        text = transcribe(p, (hints or {}).get(str(p)), max_out=300)
        with _lock:
            if text is not None:
                res[str(p)] = text
            done[0] += 1
            if done[0] % 20 == 0 or done[0] == len(todo):
                save()
                if progress:
                    progress(f"cloud {model()}: {done[0]}/{len(todo)} lines, {_tokens_text()}")

    stopped = []

    def guarded(p):
        if stopped:
            return
        try:
            one(p)
        except BudgetExceeded as exc:
            stopped.append(str(exc))

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(guarded, todo))
    save()
    if stopped and progress:
        progress(f"stopped: {stopped[0]}; what was read is kept in the cache")
    return {str(p): res.get(str(p), "") for p in paths}


UNRECOGNISED = "unrecognised"


def bench(conn, per_group: int = 40, progress=None, only: list[str] | None = None) -> dict:
    """Small measurement: the cloud model against the text already in the database.

    Thrifty and fair at once. Thrifty: up to per_group lines per group and no
    image variants. Fair: compared on THE SAME lines, and the "current" text
    is taken from line_text, i.e. exactly what the cloud model would replace.

    Lines without a draft are preferred: an operator who corrected a draft
    leaves its traces in the reference, giving the current engine a head
    start. Blocks on unrecognised sheets come with a Tesseract draft, a head
    start for the current engine again, so if the cloud model wins there
    too, the win is real.
    """
    import hashlib
    from .htr.bench import MIN_REF_CHARS, _norm, error_rates, ground_truth
    _require()
    gt = [g for g in ground_truth(conn) if len(_norm(g["text"], True)) >= MIN_REF_CHARS]
    prod = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
        "SELECT line_id, text, engine, routed_by FROM line_text")}
    groups: dict[str, list] = {}
    for g in gt:
        if g["line_id"] not in prod:
            continue
        key = UNRECOGNISED if prod[g["line_id"]][2] == "fallback" else g["kind"]
        if key in ("kurrent", "mixed", "latin-cursive", "cyrillic-cursive", UNRECOGNISED) \
                and (not only or key in only):
            groups.setdefault(key, []).append(g)
    picked: dict[str, list] = {}
    for key, items in groups.items():
        items.sort(key=lambda g: (g["draft_engine"] is not None,
                                  hashlib.md5(g["line_id"].encode()).hexdigest()))
        picked[key] = items[:per_group]
    paths = list(dict.fromkeys(Path(g["crop"]) for v in picked.values() for g in v))
    if progress:
        progress(f"lines for the cloud model: {len(paths)} (up to {per_group} per group)")
    hyp = transcribe_many(paths, cache_path(), progress=progress)
    out = {"model": model(), "usage": dict(usage), "groups": {}}
    for key, items in picked.items():
        rows = []
        for g in items:
            h = hyp.get(g["crop"])
            if h is None or g["crop"] not in hyp:
                continue
            pc, pw = error_rates(prod[g["line_id"]][0], g["text"], soft=True)
            gc, gw = error_rates(h, g["text"], soft=True)
            rows.append({"line_id": g["line_id"], "prod_engine": prod[g["line_id"]][1],
                         "drafted": g["draft_engine"] is not None,
                         "prod_cer": pc, "prod_wer": pw, "cloud_cer": gc, "cloud_wer": gw,
                         "ref": g["text"], "prod": prod[g["line_id"]][0], "cloud": h})
        n = len(rows)
        if not n:
            continue
        avg = lambda k: round(sum(r[k] for r in rows) / n, 3)  # noqa: E731
        out["groups"][key] = {
            "n": n, "drafted": sum(r["drafted"] for r in rows),
            "prod_engines": sorted({r["prod_engine"] for r in rows}),
            "prod_cer": avg("prod_cer"), "cloud_cer": avg("cloud_cer"),
            "prod_wer": avg("prod_wer"), "cloud_wer": avg("cloud_wer"),
            # Invention shows up as a line that became much worse than the current one.
            "cloud_much_worse": sum(r["cloud_cer"] > r["prod_cer"] + 0.3 for r in rows),
            "cloud_empty": sum(not r["cloud"] for r in rows),
            "rows": rows}
    return out


# A fast model on an empty strip (a dotted rule, the gap between lines) writes
# a Latin metrical-book template: "Joannes filius Joannis et Annae nata ...".
# Left in, such lines produce phantom persons and even a whole phantom family.
HALLUCINATION = re.compile(
    r"(?i)\b(joannes|jacobi|joannis)\b.{0,30}\bfili(us|a)\b"
    r"|\bfili(us|a)\s+(legitim\w+\s+)?(joannis|jacobi)\b"
    r"|\b(annae|catharinae|mariae)\s+nat(a|ae|orum)\b"
    # ...and the short form: a line that is only "Joannes", "Joannes natus...".
    r"|^\s*joannes(\s+natus\b.*|\s+et\s+maria)?\W*$")


def clean(text: str) -> str:
    """Model answer -> line text, without what is not text.

    A run over empty lines showed three defects: a form field copied as
    dots or dashes; a generation loop (tens of thousands of dashes in a
    row); and the model's explanation instead of text ("The image provided
    is not a line of text...").
    """
    from .htr.engines import looks_like_chatter
    if HALLUCINATION.search(text):
        return ""
    if looks_like_chatter(text) or re.match(r"(?i)^(the image|this image|there is no|i cannot|i am sorry|i'm sorry|sorry,|unfortunately)", text):
        return ""
    # Long runs of one character: a field filler or a generation loop.
    text = re.sub(r"([._\-—–…])\1{5,}", r"\1\1\1", text)
    # ...and sparse ones: ". . . . . ." across a whole form line.
    text = re.sub(r"(?:\s*[._\-—–…]){6,}\s*", " ... ", text).strip()
    if re.fullmatch(r"[\s._\-—–…:|,;]*", text):
        return ""
    # A generation loop made of letters: "vvvv...", "b a n a n a n a..." for
    # thousands of characters. A real line does not repeat a few-character
    # chunk fifteen times.
    m = re.search(r"(.{1,4}?)\1{14,}", text)
    if m:
        # Cut where the loop started: real text often precedes it
        # ("1888 | 24/II | 25/II | 1 | 1 | 1 ...").
        text = text[:m.start()].rstrip(" |,;")
    return text.strip()


# Engines whose reading is never replaced by a cloud pass.
_PROTECTED_SQL = ("engine NOT LIKE 'cloud:%' AND engine <> 'human'"
                  " AND engine NOT LIKE 'curated:%'")


def run(conn, kinds: list[str], progress=None, chunk: int = 200,
        limit: int | None = None, empty: bool = False) -> dict:
    """Run line classes through the cloud model, writing into the main layer.

    The cloud text becomes the main one (line_text), and what was there
    becomes a second hypothesis (line_hypothesis) with its own engine.
    Nothing is lost: measurement showed the cloud model sometimes skips the
    handwritten fill-in of a form, and then the disagreement between the two
    readings (agreement) is a signal to check the line. Written in chunks of
    `chunk` lines: an interruption or the budget ceiling leave everything
    already read in the database, and a rerun takes only the rest.
    """
    from .htr.bench import error_rates
    from .lines import crop_line
    _require()
    label = f"cloud:{model()}"
    rows = conn.execute(
        # empty=True: exactly the lines from which the previous engine got
        # nothing; on forms that is mostly the handwritten fill-in (names, sums).
        f"SELECT line_id, text, engine FROM line_text WHERE TRIM(text) {'=' if empty else '<>'} ''"
        # Any cloud reading (block ones too) is already better than the
        # previous engine; re-reading it line by line would mean paying twice.
        f" AND kind IN ({','.join('?' * len(kinds))}) AND {_PROTECTED_SQL}"
        f" ORDER BY line_id", kinds).fetchall()[:limit]
    cache = cache_path()
    page: dict = {}                   # the sheet image cut last
    st = {"todo": len(rows), "written": 0, "empty": 0, "stopped": None}
    if progress:
        progress(f"{label}: lines to run {len(rows)}")
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        paths = {r[0]: crop_line(conn, r[0], page) for r in part}
        hyp = transcribe_many(list(paths.values()), cache)
        got = json.loads(cache.read_text()) if cache.exists() else {}
        for line_id, old, old_engine in part:
            new = clean((hyp.get(str(paths[line_id])) or "").strip())
            if str(paths[line_id]) not in got:
                continue                      # not read (ceiling or refusal)
            if not new:
                st["empty"] += 1              # an empty answer does not replace text
                continue
            # An empty old text has nothing to agree with: a second hypothesis
            # and an agreement are meaningless here, not "full disagreement".
            agree = error_rates(new, old, soft=True)[0] if old.strip() else None
            if old.strip():
                conn.execute("INSERT OR REPLACE INTO line_hypothesis"
                             " (line_id, engine, lang, text, chars) VALUES (?,?,NULL,?,?)",
                             (line_id, old_engine, old, len(old)))
            conn.execute("UPDATE line_text SET text = ?, engine = ?, chars = ?,"
                         " agreement = ?, second_engine = ? WHERE line_id = ?",
                         (new, label, len(new), None if agree is None else round(agree, 3),
                          old_engine if old.strip() else None, line_id))
            st["written"] += 1
        conn.commit()
        if progress:
            progress(f"{label}: {min(i + chunk, len(rows))}/{len(rows)} lines,"
                     f" written {st['written']}, {_tokens_text()}")
        with _lock:
            if over_budget():
                st["stopped"] = f"ceiling of {_budget_text()}"
                break
    st["usage"] = dict(usage)
    return st


_FRAGMENT = f"This image is a part of a page from {_DOC}."

CTX_PROMPT = _FRAGMENT + """
Several lines are boxed and numbered on the left.
Read the whole fragment for context (language, hand, names, abbreviations),
then transcribe ONLY line number {k}.

Diplomatic transcription: keep the original spelling, abbreviations,
capitalisation, punctuation and numbers; do not expand, modernise, translate or
correct. Do not include text from other lines.

Answer with the text of line {k} only."""


def transcribe_ctx(image: Path, k: int, retries: int = 6) -> str | None:
    """One line, but with its neighbours in the picture. Same machinery as transcribe."""
    return transcribe(image, None, retries, prompt=CTX_PROMPT.format(k=k))


def bench_context(conn, line_ids: list[str], around: int = 2, progress=None) -> dict:
    """Does page context help large models: the line +/- `around` neighbours."""
    from .htr.gt import block_image
    _require()
    cache = cache_path("ctx")
    res = json.loads(cache.read_text()) if cache.exists() else {}
    jobs = []
    for lid in line_ids:
        if lid in res:
            continue
        sheet, ordn = conn.execute("SELECT sheet_id, ordinal FROM seg_line WHERE id = ?",
                                   (lid,)).fetchone()
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM seg_line WHERE sheet_id = ? AND ordinal BETWEEN ? AND ?"
            " ORDER BY ordinal", (sheet, ordn - around, ordn + around))]
        jobs.append((lid, block_image(conn, ids), ids.index(lid) + 1))

    def one(job):
        lid, img, k = job
        text = transcribe_ctx(img, k)
        with _lock:
            if text is not None:
                res[lid] = text

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(one, jobs))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


BLOCK_PROMPT = _FRAGMENT + """
It shows {n} boxed lines numbered 1 to {n} on the left.
Read the whole fragment for context (language, hand, names, abbreviations),
then transcribe EVERY numbered line.

Diplomatic transcription: keep the original spelling, abbreviations,
capitalisation, punctuation and numbers; do not expand, modernise, translate or
correct. Each line's text must contain only what is written inside its box.
If a box has no legible text, give an empty string for it.

Answer with JSON: {{"lines": ["text of line 1", "text of line 2", ...]}} —
exactly {n} strings, in order."""


def _json_lines(raw: str | None):
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None                       # broken JSON: the same refusal
    return data.get("lines") if isinstance(data, dict) else data


def transcribe_block(image: Path, n: int, max_out: int | None = None) -> list[str] | None:
    """A block of n numbered lines in one request.

    Why: a strong model with neighbour context read Latin cursive markedly
    better than per line, but per line that cost about a thousand output
    tokens of thinking. On a block the same thinking is shared by a dozen
    lines.
    """
    lines = _json_lines(transcribe(image, None, prompt=BLOCK_PROMPT.format(n=n),
                                   json_mode=True, max_out=max_out))
    if not isinstance(lines, list):
        return None
    lines = [" ".join(str(x).split()) for x in lines]
    # A shift by one line is the worst block error: every text becomes
    # someone else's. So a wrong count is not "trimmed" but treated as a refusal.
    return lines if len(lines) == n else None


BLOCK_KIND_PROMPT = _FRAGMENT + """
It shows {n} boxed lines numbered 1 to {n} on the left.
Read the whole fragment for context (language, hand, names, abbreviations),
then for EVERY numbered line give its text and its kind.

Text: diplomatic transcription — keep the original spelling, abbreviations,
capitalisation, punctuation and numbers; do not expand, modernise, translate or
correct. Only what is written inside the box. Mark an illegible word as [?].

Kind — how the text in the box is WRITTEN, one of:
  latin-cursive     handwriting in Latin letters (Polish, Latin, German in Latin script)
  kurrent           German Kurrent handwriting
  cyrillic-cursive  handwriting in Cyrillic
  latin-print       printed or typed text in Latin letters (also printed form labels)
  fraktur           printed Fraktur
  cyrillic-print    printed or typed text in Cyrillic
  mixed             print and handwriting together in this box
  none              no text in the box / not a text line

Answer with JSON: {{"lines": [{{"text": "...", "kind": "..."}}, ...]}} —
exactly {n} items, in order."""

KINDS = {"latin-cursive", "kurrent", "cyrillic-cursive", "latin-print", "fraktur",
         "cyrillic-print", "mixed", "none"}


def transcribe_block_kinds(image: Path, n: int) -> list[dict] | None:
    """Like transcribe_block, but with the class of each line: [{'text', 'kind'}]."""
    lines = _json_lines(transcribe(image, None, prompt=BLOCK_KIND_PROMPT.format(n=n),
                                   json_mode=True))
    if not isinstance(lines, list) or len(lines) != n:
        return None
    out = []
    for x in lines:
        if not isinstance(x, dict) or x.get("kind") not in KINDS:
            return None
        out.append({"text": clean(" ".join(str(x.get("text") or "").split())),
                    "kind": x["kind"]})
    return out


def answer_open_blocks(conn, eval_only: bool = True, progress=None) -> dict:
    """Answer still-unlabelled block cards on behalf of the cloud model.

    Only for when you decide to accept the model's answer as ground truth
    (e.g. no time to review verification blocks). It is written as a normal
    card decision, but the reviewer is 'cloud:<model>', so bench and training
    can always separate it from a human one (even a strong model invents
    plausible surnames on Latin cursive). Cards locked by a human are left alone.
    """
    _require()
    reviewer = f"cloud:{model()}"
    rows = conn.execute(
        "SELECT id, payload FROM review_task t WHERE kind = 'transcribe'"
        "   AND state = 'open'"
        "   AND NOT EXISTS (SELECT 1 FROM review_decision d WHERE d.task_id = t.id)"
        " ORDER BY id").fetchall()
    st = {"todo": 0, "written": 0, "refused": 0}
    for task_id, payload in rows:
        p = json.loads(payload)
        if not p.get("block") or (eval_only and not p.get("eval_set")):
            continue
        st["todo"] += 1
        lines = p["lines"]
        try:
            out = transcribe_block_kinds(DATA / p["context"], len(lines))
        except BudgetExceeded as exc:
            st["stopped"] = str(exc)
            break
        if out is None:
            st["refused"] += 1
            if progress:
                progress(f"#{task_id}: refusal or wrong number of lines — stays in the queue")
            continue
        verdict = {"lines": [{"line_id": ln["line_id"], "text": o["text"],
                              "line_kind": o["kind"]} for ln, o in zip(lines, out)]}
        conn.execute(
            "INSERT INTO review_decision (task_id, reviewer, verdict, unsure, note, decided_at)"
            " VALUES (?, ?, ?, 0, ?, strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
            (task_id, reviewer, json.dumps(verdict, ensure_ascii=False),
             "cloud model answer, accepted without human review"))
        conn.execute("UPDATE review_task SET state = 'done' WHERE id = ?", (task_id,))
        conn.commit()
        st["written"] += 1
        if progress:
            kinds = collections.Counter(o["kind"] for o in out)
            progress(f"#{task_id}: {len(out)} lines {dict(kinds)}; {_tokens_text()}")
    st["usage"] = dict(usage)
    return st


def run_blocks(conn, kinds: list[str], progress=None, per_block: int = 12,
               chunk: int = 40, limit: int | None = None,
               redo_from: str | None = None, min_disagree: float | None = None,
               min_lines: int = 1) -> dict:
    """Like run, but in blocks: adjacent lines of a class in one request with page context.

    In our experiments on handwritten Latin from documents unseen in
    training, a fast cloud model read a block of lines with roughly a third
    lower CER than line by line, and about half that of a LoRA-tuned TrOCR;
    the same held on purely human references, so it is not mere similarity
    to model-made labels. A block is also several times cheaper: instructions
    and thinking are shared by a dozen lines.

    Writing as in run: the cloud text becomes the main one, the previous text
    goes to line_hypothesis, and their disagreement to agreement (a signal to
    check). A refusal or a shifted line count leaves the block as it is; a
    rerun takes only what is unread, because finished lines already have
    engine = label.

    `redo_from` + `min_disagree`: a second round with a stronger model.
    Re-read lines read by engine `redo_from`, only in blocks whose mean
    disagreement with the previous reading exceeds the threshold. In our
    experiments the stronger model got markedly more names right on the
    blocks where the fast one disagreed most.
    """
    from cv2 import error as cv2_error

    from .htr.bench import error_rates
    from .htr.gt import block_image
    _require()
    label = f"cloud:{model()} block"
    which = ("t.engine = ?" if redo_from else
             "t.engine NOT LIKE 'cloud:%' AND t.engine <> 'human' AND t.engine NOT LIKE 'curated:%'")
    rows = conn.execute(
        "SELECT t.line_id, t.text, t.engine, l.sheet_id, l.ordinal, t.agreement FROM line_text t"
        "  JOIN seg_line l ON l.id = t.line_id"
        f" WHERE t.kind IN ({','.join('?' * len(kinds))}) AND {which}"
        " ORDER BY l.sheet_id, l.ordinal",
        (*kinds, *([redo_from] if redo_from else []))).fetchall()
    runs: list[list] = []
    run_: list = []
    for r in rows:
        if run_ and (r[3] != run_[-1][3] or r[4] != run_[-1][4] + 1 or len(run_) >= per_block):
            runs.append(run_)
            run_ = []
        run_.append(r)
    if run_:
        runs.append(run_)
    if min_disagree is not None:
        # Cap of 1.5, as in gt.build_blocks: a derailed reading gives a
        # disagreement of 15, and without the cap one such line would drag
        # the whole block.
        def mean_dis(b):
            v = [min(r[5], 1.5) for r in b if r[5] is not None]
            return sum(v) / len(v) if v else 0.0
        runs = [b for b in runs if mean_dis(b) > min_disagree]
    # Fragments of 1-3 lines (table cells) are better left to people: without
    # page context the model is weak on them, and the request costs a block.
    runs = [b for b in runs if len(b) >= min_lines]
    runs = runs[:limit]
    st = {"todo_lines": sum(len(x) for x in runs), "blocks": len(runs), "written": 0,
          "refused": 0, "empty": 0, "stopped": None}
    if progress:
        progress(f"{label}: {st['todo_lines']} lines in {len(runs)} blocks")
    quota: list[str] = []
    for i in range(0, len(runs), chunk):
        part = runs[i:i + chunk]
        # Images are built in this thread: a database connection must not be
        # shared between threads.
        jobs = []
        for blk in part:
            try:
                jobs.append((blk, block_image(conn, [r[0] for r in blk])))
            except (AttributeError, cv2_error) as exc:
                # A broken sheet image (e.g. a truncated PNG): skip the block
                # rather than fail the whole run.
                st["refused"] += 1
                if progress:
                    progress(f"  {blk[0][0]}: image unreadable ({type(exc).__name__})")

        def one(job):
            blk, img = job
            try:
                # Output cap: on table-like sheets (payment books) a model once
                # looped up to the 16k-token limit on every block. A dozen lines
                # of text need far less. A stronger "pro" model thinks before
                # answering, and the thinking is output too.
                cap = 8192 if _is_pro() else 300 + 100 * len(blk)
                return blk, transcribe_block(img, len(blk), max_out=cap)
            except BudgetExceeded:
                return blk, None
            except RuntimeError as exc:
                # 429 after all retries: the quota is exhausted. Do not fail:
                # what was read is already in the database, and a rerun after
                # the quota resets takes only the rest.
                if "429" not in str(exc):
                    raise
                quota.append(str(exc)[:200])
                return blk, None

        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            done = list(ex.map(one, jobs))
        for blk, out in done:
            if out is None:
                st["refused"] += 1
                continue
            for (line_id, old, old_engine, _s, _o, _a), new in zip(blk, out):
                new = clean(new)
                if not new:
                    st["empty"] += 1          # an empty answer does not replace text
                    continue
                agree = error_rates(new, old, soft=True)[0] if old.strip() else None
                if old.strip():
                    conn.execute("INSERT OR REPLACE INTO line_hypothesis"
                                 " (line_id, engine, lang, text, chars) VALUES (?,?,NULL,?,?)",
                                 (line_id, old_engine, old, len(old)))
                conn.execute("UPDATE line_text SET text = ?, engine = ?, chars = ?,"
                             " agreement = ?, second_engine = ? WHERE line_id = ?",
                             (new, label, len(new), None if agree is None else round(agree, 3),
                              old_engine if old.strip() else None, line_id))
                st["written"] += 1
        conn.commit()
        if progress:
            progress(f"{label}: blocks {min(i + chunk, len(runs))}/{len(runs)},"
                     f" lines written {st['written']}, refused {st['refused']},"
                     f" {_tokens_text()}")
        if over_budget():
            st["stopped"] = f"ceiling of {_budget_text()}"
            break
        if quota:
            st["stopped"] = "cloud quota exhausted (429) — retry later"
            break
    st["usage"] = dict(usage)
    return st


def generate(prompt: str, model_name: str | None = None, json_mode: bool = False,
             max_out: int = 4096) -> str | None:
    """Text request without an image (text stages; vlm._post with a 'cloud:' model).

    model_name=None means [cloud] text_model.
    """
    return transcribe(None, None, prompt=prompt, json_mode=json_mode,
                      max_out=max_out, model_name=model_name or text_model())


def generate_structured(prompt: str, model_name: str | None = None, schema: dict | None = None,
                        max_out: int = 8192, image: Path | None = None) -> str | None:
    """A request (text and, if needed, an image) with a strict JSON schema of the answer.

    model_name=None means [cloud] text_model (or model() when an image is sent).
    """
    name = model_name or (model() if image is not None else text_model())
    return transcribe(image, None, prompt=prompt, json_mode=True, max_out=max_out,
                      model_name=name, schema=schema)


def embed(texts: list[str], model: str | None = None) -> list[list[float]]:
    """Embeddings of texts (POST /embeddings), in input order.

    model=None means [cloud] embed_model. Not subject to the process budget
    ceiling (the archive chat has its own limits), but counted in `usage`.
    """
    _require()
    if not texts:
        return []
    d = _call("/embeddings", {"model": model or embed_model(), "input": list(texts)})
    if d is None:
        raise RuntimeError("cloud embeddings: no answer (network)")
    u = d.get("usage") or {}
    _count({"prompt_tokens": u.get("prompt_tokens") or u.get("total_tokens") or 0})
    data = sorted(d.get("data") or [], key=lambda x: x.get("index", 0))
    if len(data) != len(texts):
        raise RuntimeError(f"cloud embeddings: {len(data)} vectors for {len(texts)} texts")
    return [x["embedding"] for x in data]
