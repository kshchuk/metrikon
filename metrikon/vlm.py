"""Visual layer of classification: a local VLM served by ollama.

It is called only for sheets where the cheap layer abstained, and those are
manuscripts, Kurrent and Cyrillic read as Latin look-alikes. So the model
sees the hardest material, and that is why it must either answer or admit
that it does not know, never guess.

Three rules without which this layer does harm:

1. Strict schema. The model answers only with values from a fixed list;
   anything else is rejected as a defect, not interpreted.
2. The right to say "unknown". Without it the model invents a language for
   a faded manuscript, and the invention enters the knowledge base as a fact.
3. The model's own confidence is not confidence. It is poorly calibrated,
   so confidence is estimated separately, from agreement with the cheap layer.

The same transport (``_post``) also serves text-only stages (normalisation,
facts). A model name with the ``cloud:`` prefix is sent to the configured
OpenAI-compatible endpoint (cloud.py) instead of ollama; the answer comes back
in ollama's shape so callers do not see the difference.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request

from .config import cfg, env

OLLAMA_URL = (env("OLLAMA_URL") or cfg("vlm", "ollama_url", "http://127.0.0.1:11434")).rstrip("/")
OLLAMA = f"{OLLAMA_URL}/api/generate"
# The model is set in configuration, not in code: the choice is made by the
# benchmark, and the winner must be swapped in without editing this file.
MODEL = env("VLM_MODEL") or cfg("vlm", "model", "qwen3-vl:8b")

# Model names with this prefix go to the cloud endpoint (cloud.py), e.g.
# "cloud:your-text-model"; a bare "cloud:" means [cloud] text_model.
CLOUD_PREFIX = "cloud:"


def is_cloud(model: str | None) -> bool:
    return str(model or "").startswith(CLOUD_PREFIX)


# The first call to a large model includes loading it from disk (about 20 GB
# for a 30B MoE VLM). With a short timeout such a call would fail and count
# as "no answer" although the model was merely loading, and a comparison of
# models would be unfair in favour of the smaller one.
TIMEOUT_S = int(env("VLM_TIMEOUT") or cfg("vlm", "timeout", 600))

# Budget of visual tokens and context size.
#
# Stitched sheets are large: a two-page spread after stitching is about
# 1900x2100 px, i.e. ~3.8k visual tokens, and together with the prompt more
# than a 4096 context. ollama answered 400, classify_image returned None and
# the sheet went to "defects": a pipeline failure looked like a model failure,
# and most stitched sheets were affected.
#
# So the image is scaled down to the budget and the context is raised with a
# margin. The divisor 28 (patch 14 x merge 2, as in qwen2.5-vl) gives a more
# conservative estimate than 32 in qwen3-vl, so neither exceeds the budget.
MAX_VISUAL_TOKENS = int(env("VLM_MAX_TOKENS") or cfg("vlm", "max_visual_tokens", 2800))
TOKEN_PX = 28
NUM_CTX = int(env("VLM_NUM_CTX") or cfg("vlm", "num_ctx", 8192))


def estimate_tokens(w: int, h: int) -> int:
    return (w // TOKEN_PX) * (h // TOKEN_PX)


def encode_image(path) -> tuple[str, dict]:
    """PNG in base64, scaled down to the token budget. Also returns metadata."""
    import cv2
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(path)
    h, w = img.shape[:2]
    before = estimate_tokens(w, h)
    meta = {"orig": [w, h], "tokens_before": before}
    if before > MAX_VISUAL_TOKENS:
        scale = (MAX_VISUAL_TOKENS / before) ** 0.5 * 0.98
        img = cv2.resize(img, (max(int(w * scale), TOKEN_PX), max(int(h * scale), TOKEN_PX)),
                         interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
    meta.update(sent=[w, h], tokens_after=estimate_tokens(w, h))
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError(f"could not encode {path}")
    return base64.b64encode(buf.tobytes()).decode(), meta


# Reason of the last refusal: 'timeout' | 'schema' | 'context' | ... | None.
# So that a slow model is not mistaken for a bad one when reading results.
last_error: str | None = None


# ── Languages of the archive ────────────────────────────────────────────────
# Prompts are generic: the languages come from [archive] languages.

LANG_NAMES = {
    "pl": "Polish", "la": "Latin", "de": "German", "uk": "Ukrainian",
    "ru": "Russian", "be": "Belarusian", "cs": "Czech", "sk": "Slovak",
    "hu": "Hungarian", "ro": "Romanian", "yi": "Yiddish", "he": "Hebrew",
    "lt": "Lithuanian", "lv": "Latvian", "sl": "Slovenian", "hr": "Croatian",
    "sr": "Serbian", "bg": "Bulgarian", "mk": "Macedonian", "it": "Italian",
    "fr": "French", "es": "Spanish", "pt": "Portuguese", "nl": "Dutch",
    "en": "English", "sv": "Swedish", "da": "Danish", "no": "Norwegian",
    "fi": "Finnish", "et": "Estonian",
}
# Languages normally written in Cyrillic. In multi-ethnic regions they were
# also written in Latin letters (e.g. Ukrainian in Polish orthography), which
# gets its own label "<code>-latin".
CYRILLIC_LANGS = {"uk", "ru", "be", "bg", "sr", "mk"}


def archive_languages() -> list[str]:
    return [str(c) for c in (cfg("archive", "languages", []) or [])]


def lang_name(code: str) -> str:
    if code.endswith("-latin"):
        return f"{lang_name(code[:-6])} in Latin letters"
    return LANG_NAMES.get(code, code)


def languages_text(codes: list[str] | None = None, german_scripts: bool = False) -> str:
    """'Polish, Latin, German and Ukrainian' for prompts."""
    codes = archive_languages() if codes is None else codes
    names = []
    for c in codes:
        n = lang_name(c)
        if german_scripts and c == "de":
            n += " (including Kurrent handwriting and Fraktur print)"
        names.append(n)
    if not names:
        return "various European languages"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def years_text() -> str:
    lo, hi = cfg("archive", "year_min", None), cfg("archive", "year_max", None)
    return f"{lo}-{hi}" if lo and hi else "historical"


SCRIPTS = ["latin-print", "latin-cursive", "kurrent", "fraktur",
           "cyrillic-print", "cyrillic-cursive", "mixed", "unknown"]
_CODES = archive_languages()
LANGS = [*_CODES, *(f"{c}-latin" for c in _CODES if c in CYRILLIC_LANGS), "mixed", "unknown"]
PRODUCTIONS = ["manuscript", "typed", "printed-form", "hybrid", "unknown"]

_LATIN_RULES = "".join(
    f'- "{c}-latin" means {lang_name(c)} written in Latin letters'
    f" (e.g. in Polish or German orthography).\n" for c in _CODES if c in CYRILLIC_LANGS)
_LATIN_RULES_V2 = "".join(
    f'- "{c}-latin" ONLY if {lang_name(c)} words are spelled with Latin letters.\n'
    for c in _CODES if c in CYRILLIC_LANGS)

PROMPT = """You are cataloguing scans of a historical archive (%s).
Documents may be in %s, or a mix. Official forms are often bilingual or
trilingual.

Look at the image and answer ONLY with a JSON object, no prose:

{"script": one of %s,
 "language": one of %s,
 "production": one of %s,
 "has_handwriting": true or false,
 "legible": 0..3,
 "note": short free text, at most 12 words}

Rules:
- "kurrent" means old German handwriting with the distinctive alphabet.
%s- If the page mixes languages, answer "mixed".
- If you genuinely cannot tell, answer "unknown". Do not guess.
- legible: 0 unreadable, 1 hard, 2 mostly readable, 3 clean.
""" % (years_text(), languages_text(german_scripts=True), SCRIPTS, LANGS, PRODUCTIONS,
       _LATIN_RULES)


# Second prompt variant, with rules derived from the errors on the reviewed
# benchmark sheets. Select it with METRIKON_VLM_PROMPT=v2 or [vlm] prompt.
# The default is v3, chosen by the benchmark.
#
# Errors it addresses:
#   * a 30B VLM called several PRINTED Fraktur forms "kurrent": the model
#     confuses old German print with old German handwriting;
#   * both tested models called Cyrillic cursive "latin-cursive";
#   * for printed forms filled in by hand there was no rule which script to
#     report; now it is the script of the PRINT, as in the ground-truth labels.
PROMPT_V2 = """You are cataloguing scans of a historical archive (%s).
Documents may be in %s, or a mix.

Answer ONLY with a JSON object, no prose:

{"script": one of %s,
 "language": one of %s,
 "production": one of %s,
 "has_handwriting": true or false,
 "legible": 0..3,
 "note": short free text, at most 12 words}

How to choose "script" — follow these rules strictly:
1. PRINTED vs HANDWRITTEN comes first.
   - "fraktur" is PRINTED German blackletter type: identical repeated
     letter shapes, straight even lines, typical of official forms.
   - "kurrent" is HANDWRITTEN old German script made with a pen:
     angular, pointed strokes, letters vary. NEVER call printed text kurrent.
2. If the page is a PRINTED FORM with handwritten entries, report the
   script of the PRINTED text, not of the handwriting.
3. If printed text uses two alphabets (e.g. Cyrillic and Latin headings
   side by side), answer "mixed".
4. Cyrillic handwriting stays Cyrillic even when some letters look Latin.
   Look for д, ж, ш, щ, ч, я, ю, і, ї, є, ѣ, ъ -> "cyrillic-cursive".
5. "latin-cursive" is handwriting in the Latin alphabet (Polish, German
   written in Latin letters, Latin).

How to choose "language":
%s- If the page mixes languages, answer "mixed".
- If you genuinely cannot tell, answer "unknown". Do not guess.

legible: 0 unreadable, 1 hard, 2 mostly readable, 3 clean.
""" % (years_text(), languages_text(), SCRIPTS, LANGS, PRODUCTIONS, _LATIN_RULES_V2)

# Third variant: v2 plus concrete features that tell Kurrent from Latin
# cursive. Both models called a Kurrent protocol "latin-cursive", most likely
# because the names in it are written in Latin letters and the model decided
# by the familiar names rather than by the body text.
#
# Caveat: the v2 and v3 rules were derived from errors on the same benchmark
# sheets, so their scores there are optimistic. The independent check is a
# sample from the full run through the review queue.
PROMPT_V3 = PROMPT_V2.replace(
    """legible: 0 unreadable""",
    """How to tell "kurrent" from "latin-cursive" (both are handwriting):
- kurrent letter "e" looks like a small "n" (two short vertical strokes),
  so words like "den", "der" look like a row of teeth;
- kurrent "u" usually has a small arc or hook above it;
- kurrent has the long "s" (like an f without crossbar) inside words;
- kurrent "h" has a long loop below the line; the overall look is
  angular, pointed, zigzag, with very tall up- and down-strokes;
- latin-cursive is round and loopy, letters look like modern handwriting.
IMPORTANT: in kurrent documents, personal names and place names are
often written in Latin letters. Decide by the MAIN BODY TEXT, not by the
names. A page whose body text is kurrent is "kurrent" even if the names
on it look Latin.

legible: 0 unreadable""")
assert PROMPT_V3 != PROMPT_V2, "inserting the Kurrent features failed"

PROMPTS = {"v1": PROMPT, "v2": PROMPT_V2, "v3": PROMPT_V3}
PROMPT_VARIANT = env("VLM_PROMPT") or cfg("vlm", "prompt", "v3")
if PROMPT_VARIANT not in PROMPTS:
    raise ValueError(f"unknown prompt variant: {PROMPT_VARIANT}")


def _post(payload: dict, timeout: int | None = None) -> dict | None:
    global last_error
    # A "cloud:" model goes to the OpenAI-compatible endpoint, not to ollama
    # (heavy text stages can be run remotely instead of for many hours on a
    # worker). The answer has ollama's shape ({"response": ...}) so callers
    # do not see the difference.
    if is_cloud(payload.get("model")):
        from . import cloud
        name = str(payload["model"])[len(CLOUD_PREFIX):] or None
        n = (payload.get("options") or {}).get("num_predict") or 4096
        try:
            text = cloud.generate(payload["prompt"], name,
                                  json_mode=payload.get("format") == "json",
                                  max_out=max(1024, int(n) * 2))
        except Exception as exc:          # quota, budget, network, disabled
            last_error = f"cloud: {str(exc)[:80]}"
            return None
        if text is None:
            last_error = "cloud: refused"
            return None
        return {"response": text}
    req = urllib.request.Request(
        OLLAMA, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT_S) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace") if hasattr(exc, "read") else ""
        last_error = "context" if "context" in body else f"http-{exc.code}"
        return None
    except (TimeoutError, OSError) as exc:
        last_error = "timeout" if "timed out" in str(exc).lower() else "network"
        return None
    except (urllib.error.URLError, json.JSONDecodeError):
        last_error = "network"
        return None


def ensure_running(wait_s: int = 60) -> bool:
    """Start ollama if it does not answer. True = the model is available.

    ollama started from a terminal does not survive sleep, and long overnight
    runs then fail in the morning because the server is gone. launchd/cron
    give a job a stripped PATH, so the usual Homebrew and app locations are
    searched too.
    """
    import shutil
    import subprocess
    import time
    if available():
        return True
    exe = shutil.which("ollama") or next(
        (p for p in ("/opt/homebrew/bin/ollama", "/usr/local/bin/ollama",
                     "/usr/bin/ollama",
                     "/Applications/Ollama.app/Contents/Resources/ollama")
         if os.path.exists(p)), None)
    if not exe:
        return False
    # Separate session: the server must outlive the job that started it.
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(wait_s):
        time.sleep(1)
        if available():
            return True
    return False


def available() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=5) as r:
            tags = json.loads(r.read()).get("models", [])
        return any(m.get("name", "").startswith(MODEL.split(":")[0])
                   for m in tags)
    except Exception:
        return False


def classify_image(path, model: str | None = None) -> dict | None:
    """One sheet -> labels, or None. The reason of a refusal is in last_error."""
    global last_error
    last_error = None
    model = model or MODEL
    b64, meta = encode_image(path)
    res = _post({"model": model, "prompt": PROMPTS[PROMPT_VARIANT], "images": [b64],
                 "stream": False, "format": "json",
                 "options": {"temperature": 0, "num_predict": 200,
                             "num_ctx": NUM_CTX}})
    if not res:
        return None
    if res.get("error"):
        last_error = "context" if "context" in str(res["error"]) else "server"
        return None
    raw = (res.get("response") or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        last_error = "schema"
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        last_error = "schema"
        return None

    # Schema: anything outside the list is a defect, not an approximate answer.
    out = {
        "script": d.get("script") if d.get("script") in SCRIPTS else "unknown",
        "language": d.get("language") if d.get("language") in LANGS else "unknown",
        "production": (d.get("production")
                       if d.get("production") in PRODUCTIONS else "unknown"),
        "has_handwriting": bool(d.get("has_handwriting")),
        "note": str(d.get("note") or "")[:120],
        "raw": raw[:600],
        "image": meta,
        "prompt": PROMPT_VARIANT,
    }
    leg = d.get("legible")
    out["legible"] = leg if isinstance(leg, int) and 0 <= leg <= 3 else None
    return out

# ── Class of a single line ──────────────────────────────────────────────────
# HTR routing rests on the class of the SHEET, and that is its main weakness:
# many sheets have no script label, and on hybrid forms printed text and
# handwritten fill-ins lie side by side. Classifying a line is much easier
# than reading it, and line labels from the review queue let us measure it.

LINE_KINDS = ["latin-print", "latin-cursive", "cyrillic-print", "cyrillic-cursive",
              "kurrent", "fraktur", "mixed", "none"]

LINE_PROMPT = """You are looking at ONE cropped line from a scanned historical
document (%s): %s; printed forms filled in by hand, registers, court papers,
certificates, receipts.

Do NOT transcribe. Decide only HOW this line is written.

Answer with JSON only:
{"line_kind": one of ["latin-print","latin-cursive","cyrillic-print",
 "cyrillic-cursive","kurrent","fraktur","mixed","none"],
 "confidence": 0-3}

Meaning:
- latin-print    typeset or typewritten Latin alphabet
- latin-cursive  handwritten Latin alphabet (e.g. Polish or Latin cursive)
- cyrillic-print typeset or typewritten Cyrillic
- cyrillic-cursive handwritten Cyrillic
- kurrent        German handwriting, Kurrent/Suetterlin; spiky, hard to read
- fraktur        typeset German blackletter
- mixed          printed and handwritten text together on this one line
- none           no text: a ruled line, a stamp, a smudge, an empty strip

Look at the shapes, not the meaning. Blackletter is PRINT, not handwriting.
""" % (years_text(), languages_text())


# ── Reading a line ──────────────────────────────────────────────────────────
# The model is installed on the worker for classification anyway, so testing
# it as a transcription engine costs only the run itself. There is reason for
# doubt too: churro is Qwen2.5-VL-3B FINE-TUNED for diplomatic transcription,
# while this model is ten times larger but general-purpose. General VLMs tend
# to modernise spelling, exactly what an archive must not do, so the prompt
# pushes for literalness rather than readability.
#
# Where it may still win: 'mixed' lines (print and hand on one line), which
# no narrow engine handles by definition.

TRANSCRIBE_PROMPT = """You are looking at ONE cropped line from a scanned historical
document (%s): %s; printed forms filled in by hand, registers, court papers,
certificates, receipts, land contracts.

Transcribe this ONE line diplomatically: exactly what is on the paper.

Rules:
- Output ONLY the text of the line. No explanation, no quotes, no comments.
- Do NOT modernize or normalize spelling. Keep historical forms as written:
  "ſ" stays "ſ", "egzekucyi" does not become "egzekucji", "ѣ" stays "ѣ".
- Keep the original alphabet. Do not transliterate.
- Do not translate. Do not guess what the document "should" say.
- Names of people and places matter most and are the hardest: if a word is a
  name you do not recognise, copy the letter shapes you see. Never replace it
  with a name you do know.
- If part of the line is illegible, write [?] for that part only.
- If there is no text at all, answer with an empty line.
- This is ONE line. Never output more than one line of text.
""" % (years_text(), languages_text())


def transcribe_line(path, model: str | None = None) -> str | None:
    """One line crop -> text, or None (the reason is in last_error)."""
    global last_error
    last_error = None
    b64, meta = encode_image(path)
    res = _post({"model": model or MODEL, "prompt": TRANSCRIBE_PROMPT,
                 "images": [b64], "stream": False,
                 # No format=json here: it would force the model to build a
                 # wrapper around the text, and we need the text itself.
                 "options": {"temperature": 0, "num_predict": 160,
                             "num_ctx": NUM_CTX}})
    if not res or res.get("error"):
        last_error = "server"
        return None
    text = (res.get("response") or "").strip()
    # Thinking aloud and wrappers are not a transcription. Take the first
    # non-empty line: models tend to append explanations after the answer.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    text = text.strip("`").strip()
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return lines[0] if lines else ""


def classify_line(path, model: str | None = None) -> dict | None:
    """One line crop -> {'line_kind', 'confidence'} or None."""
    global last_error
    last_error = None
    b64, meta = encode_image(path)
    res = _post({"model": model or MODEL, "prompt": LINE_PROMPT, "images": [b64],
                 "stream": False, "format": "json",
                 "options": {"temperature": 0, "num_predict": 60,
                             "num_ctx": NUM_CTX}})
    if not res or res.get("error"):
        last_error = "server"
        return None
    m = re.search(r"\{.*\}", (res.get("response") or ""), re.S)
    if not m:
        last_error = "schema"
        return None
    try:
        d = json.loads(m.group(0))
    except json.JSONDecodeError:
        last_error = "schema"
        return None
    k = d.get("line_kind")
    conf = d.get("confidence")
    return {"line_kind": k if k in LINE_KINDS else "unknown",
            "confidence": conf if isinstance(conf, int) and 0 <= conf <= 3 else None,
            "model": model or MODEL}
