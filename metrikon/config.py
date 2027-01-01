"""Project configuration: paths, languages, models, deployment.

Three places matter, and they are deliberately separate:

* **CODE** -- where this package lives (a git checkout or site-packages).
* **PROJECT** (alias ``ROOT``) -- one archive: ``metrikon.toml``,
  ``config/`` (routing table, gazetteer) and ``data/`` (database, page
  images, crops, exports). Create one with ``metrikon init <folder>``.
* **TOOLS** -- what several projects share and what is large: model weights
  and the separate HTR/Kraken virtualenvs.

The project is found in this order: ``METRIKON_PROJECT``, the legacy
``METRIKON_HOME``, the folder of ``METRIKON_CONFIG``, the nearest folder at or
above the current directory that holds a ``metrikon.toml``, and finally the
source checkout itself (the layout of metrikon 0.1, where the repository was
the project). Tools live in ``METRIKON_TOOLS``; without it, a source checkout
that already has ``models/`` or ``.venv-htr/`` keeps using them, otherwise a
per-user data folder is used.

Everything that differs between archives lives in one TOML file
(``metrikon.toml``); ``metrikon.example.toml`` documents every key, and values
missing from the user's file fall back to the defaults below, so a fresh
project works without any configuration at all.

Secrets never go into the TOML file: API keys and tokens are read from the
environment (see ``.env.example``).

Usage::

    from .config import cfg, ROOT, DATA
    model = cfg("cloud", "model")             # value or built-in default
    langs = cfg("archive", "languages", [])   # explicit fallback
"""
from __future__ import annotations

import copy
import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

# Where the package itself lives (a checkout or site-packages).
CODE = Path(__file__).resolve().parent.parent
CONFIG_NAME = "metrikon.toml"


def _env_path(name: str) -> Path | None:
    v = os.environ.get(name)
    return Path(v).expanduser().resolve() if v else None


def find_project(start: Path | None = None) -> Path:
    """The project folder (see the module docstring for the order)."""
    for name in ("METRIKON_PROJECT", "METRIKON_HOME"):
        p = _env_path(name)
        if p:
            return p
    cfg_file = _env_path("METRIKON_CONFIG")
    if cfg_file:
        return cfg_file.parent
    here = (start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        if (d / CONFIG_NAME).is_file():
            return d
    # metrikon 0.1 layout: the source checkout was the project.
    if (CODE / "pyproject.toml").is_file():
        return CODE
    return here


def _user_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "metrikon"


def find_tools() -> Path:
    """Shared, large things: model weights and the HTR/Kraken virtualenvs."""
    p = _env_path("METRIKON_TOOLS")
    if p:
        return p
    if any((CODE / n).exists() for n in ("models", ".venv-htr", ".venv-kraken")):
        return CODE
    return _user_data_dir()


PROJECT = find_project()
# Kept under its old name: most modules resolve project files against ROOT.
ROOT = PROJECT
TOOLS = find_tools()
# All generated data (database, page images, crops, caches, exports).
DATA = _env_path("METRIKON_DATA") or (PROJECT / "data")
CONFIG_PATH = _env_path("METRIKON_CONFIG") or (PROJECT / CONFIG_NAME)
# [paths] keys that point into TOOLS rather than into the project.
TOOL_KEYS = frozenset({"models", "venv_htr", "venv_kraken"})


DEFAULTS: dict[str, dict[str, Any]] = {
    "archive": {
        # Shown in the web UI, GEDCOM header and exports.
        "name": "Example archive",
        # ISO 639-1 codes of the languages that occur in the documents.
        "languages": ["pl", "la", "de", "uk"],
        # Language of normalised text, translations and the web UI answers.
        "target_language": "en",
        # Surnames of the family (or families) the archive is about. Used as a
        # prior by identity resolution and to pick what goes into the tree.
        # Empty = no preference, every person is treated equally.
        "focus_surnames": [],
        # Year range of the archive; dates outside it are treated as misreads.
        "year_min": 1700,
        "year_max": 1950,
    },
    "paths": {
        "models": "models",
        "venv_htr": ".venv-htr",
        "venv_kraken": ".venv-kraken",
        "router": "config/router.toml",
        "places": "config/places.csv",
        "knowledge": "docs/knowledge.md",
        # Plots of the family, checked by people (`metrikon land`).
        "land": "config/land.toml",
        # Hand-checked script/language of sample sheets (tests/bench_vlm.py).
        "vlm_truth": "config/vlm-truth.toml",
    },
    "ingest": {
        # Encoding of file names inside zip archives without the UTF-8 flag.
        # Windows tools write CP866 (Cyrillic DOS) or CP437/CP852.
        "zip_encoding": "cp866",
        "render_dpi": 0,  # 0 = native resolution of the embedded images
        # Keep a copy of every added PDF under data/originals/, so the project
        # does not depend on the source zip or folder staying where it was
        # (Gramps media, re-rendering).
        "keep_originals": True,
        # Case-insensitive substrings of a PDF file name that mark a
        # manuscript (sets document.is_manuscript_hint). Empty = never.
        "manuscript_markers": ["manuscript", "рукопис", "rękopis", "rekopis",
                               "handschrift"],
    },
    "fingerprint": {
        # Weak language guess from the year alone, used when the PDF's OCR
        # layer has too few words: documents older than prior_before_year get
        # prior_label (e.g. German/Polish before 1919 in parts of former
        # Austria-Hungary). 0 or "" disables it.
        "prior_before_year": 1919,
        "prior_label": "de-or-pl",
    },
    "vlm": {
        # Local vision-language model served by ollama.
        "ollama_url": "http://127.0.0.1:11434",
        "model": "qwen3-vl:8b",
        "timeout": 600,
        # Images are scaled down to this many visual tokens (28 px patches).
        "max_visual_tokens": 2800,
        "num_ctx": 8192,           # ollama context size
        "prompt": "v3",            # sheet classification prompt: v1 | v2 | v3
    },
    "classify": {
        # Document type from where a scan lives (stage 2, cheap layer).
        # Exact folder name of the ingested tree -> document type.
        "folder_types": {},
        # Case-insensitive substring of the file (then folder) name ->
        # document type; the first match wins.
        "filename_types": {
            "metryk": "metrical-extract", "метрик": "metrical-extract",
            "certificate": "certificate", "swiadectwo": "certificate",
            "świadectwo": "certificate", "свідоцтво": "certificate",
            "urkunde": "certificate",
            "receipt": "receipt", "kwit": "receipt", "квитанц": "receipt",
            "quittung": "receipt",
            "contract": "contract", "kontrakt": "contract", "контракт": "contract",
            "vertrag": "contract", "umowa": "contract",
            "letter": "letter", "лист": "letter", "brief": "letter",
            "ksiazeczka": "tax-book", "książeczka": "tax-book", "книжечк": "tax-book",
            "книжочк": "tax-book",
            "wypis": "land-register", "grundbuch": "land-register",
            "wezwanie": "summons", "summons": "summons", "vorladung": "summons",
            "zawiadomienie": "notice", "notice": "notice", "повідомлення": "notice",
            "uchwala": "decree", "uchwała": "decree", "decree": "decree",
            "постанов": "decree",
            "court": "court", "insurance": "insurance", "страхування": "insurance",
            "military": "military", "військов": "military",
            "inherit": "inheritance", "спадщин": "inheritance",
            "схема": "map-sketch", "sketch": "map-sketch",
            "prayer": "prayer", "молитва": "prayer", "modlitwa": "prayer",
            "song": "song", "пісн": "song",
            "photo": "photo", "фото": "photo",
        },
    },
    "cloud": {
        # Optional remote LLM/VLM for hard lines (Kurrent, mixed scripts),
        # normalisation, translation, fact extraction and the archive chat.
        # Provider-neutral: any OpenAI-compatible endpoint (chat/completions,
        # embeddings). Empty base_url disables every cloud call.
        "base_url": "",            # e.g. "https://llm.example.org/v1"
        # Name of the environment variable that holds the API key.
        "api_key_env": "METRIKON_LLM_API_KEY",
        "model": "",               # fast vision model for line/block HTR
        "model_pro": "",           # stronger model for doubtful cases
        "text_model": "",          # text-only tasks (normalise, translate, facts)
        "embed_model": "",         # embeddings for the archive chat
        "workers": 8,
        # Price per million tokens, used only for the budget guard.
        "usd_per_mtok_in": 0.0,
        "usd_per_mtok_out": 0.0,
        # Hard stop in USD per run; 0 = no budget guard (calls still need base_url).
        "budget_usd": 0.0,
        "timeout": 120,
        # Image detail hint sent with images ("low" | "high" | "auto");
        # empty = not sent. Line crops rarely need a high-resolution mode.
        "image_detail": "",
        # reasoning_effort for thinking models; empty = try "none", then
        # "minimal", then "low", then omit (whatever the server accepts).
        "reasoning_effort": "",
    },
    "remote": {
        # Hub = always-on host with the database and the web UI.
        # Worker = machine with a GPU / Apple silicon that runs heavy jobs and
        # reaches the hub over SSH. Both are optional: on a single machine
        # every command simply runs locally.
        "hub": "",                 # e.g. "archivist@hub.example.org"
        "hub_dir": "",             # e.g. "/srv/metrikon"
        "worker_name": "",         # defaults to the host name
        # Worker RAM in GB, shown next to queued jobs' memory needs.
        # 0 = this machine's RAM when no hub is set, otherwise unknown.
        "worker_ram_gb": 0,
        # Python of the hub's checkout, relative to hub_dir (or absolute).
        "hub_python": ".venv/bin/python",
        # Worker mirrors code (metrikon/, config/, ...) from the hub every 5 min
        # with rsync --delete and restarts itself. Only for pure executors,
        # never for a development checkout.
        "pull_code": False,
        # Extra job kinds: {name = {args = [...], tables = [...], dirs = [...]}}.
        "jobs": {},
    },
    "web": {
        "host": "127.0.0.1",
        "port": 8848,
        # header | invite | lan | dev  (see docs/DEPLOY.md)
        "auth_mode": "invite",
        "auth_header": "Cf-Access-Authenticated-User-Email",
        "public_url": "",
    },
    "gt": {
        # Ground-truth cards (htr/gt.py): per-group override of the engine
        # that drafts transcription cards, e.g.
        # { latin-cursive = "trocr-pl-metrical", hybrid = "tesseract" }.
        "draft_engines": {},
    },
    "gramps": {
        "url": "",                 # e.g. "https://tree.example.org"
        "tree": "",
        # Gramps Web container that receives media (gramps_media.push).
        "container": "gramps-web-grampsweb-1",
        # Ingested zip archives (glob, relative to the repo root) from which
        # original PDFs are attached to Gramps sources.
        "source_zips": "*.zip",
    },
    "identity": {
        # Language (ISO 639-1) person names are normalised to before matching.
        # Built-in given-name tables are Ukrainian; other languages work, the
        # fuzzy comparison just gets less help.
        "name_language": "uk",
        # Extra given-name variants -> canonical form (lower case), merged
        # over the built-in table, e.g. { "jasiek" = "jan" }.
        "given_synonyms": {},
        # Receipts/tax books that name the payer by given name only: given
        # name -> surname of the household, e.g. { "Jan" = "Nowak" }.
        # Empty = no such rule.
        "receipt_payers": {},
        # Document folders holding receipts (besides doc types receipt/tax-book).
        "receipt_folders": [],
    },
    "gedcom": {
        # Persons without any family link go into the tree only with at least
        # this many mentions (0 = never; linked persons always go in).
        "unlinked_min_mentions": 0,
        # Residence assumed for focus-surname persons whose documents name no place.
        "home_place": "",
        # Home person of the tree: "Given Surname [birth year]"; empty = the
        # most-mentioned person among focus_surnames.
        "home_person": "",
        # Add "open in the archive" links to [web] public_url in notes.
        "link_review": False,
    },
    "htr": {
        # Lines per batch for Hugging Face engines (env METRIKON_HTR_BATCH wins).
        "batch": 8,
        # Extra LoRA adapters registered as engines, by engine name:
        #   [htr.adapters.my-kurrent]
        #   repo = "owner/adapter-repo"   # or: path = "models/ft/my-kurrent"
        #   base = "trocr-kurrent"        # base engine; read from the adapter if omitted
        # Adapters trained with `metrikon finetune --out <name>` are found
        # under <models>/ft/<name>/ automatically and need no entry here.
        "adapters": {},
    },
    "places": {
        # Look up missing coordinates of gazetteer places (config/places.csv)
        # in OpenStreetMap Nominatim, one request per second, cached in place_geo.
        "geocode": True,
    },
    "land": {
        # What a morg or a fathom is worth: austrian | polish | prussian | russian.
        "units": "austrian",
        # Background maps of the page: [{title, url, attribution, max_zoom}].
        # Empty = the built-in topographic map. The page loads them from their
        # servers, which therefore see the region you look at.
        "tiles": [],
        # Gramps Web tag of the places written by add_land.sh.
        "gramps_tag": "land",
    },
    "rag": {
        # Chat model for the archive chat; empty = [cloud] text_model.
        "model": "",
        # Questions per day across all users (cost cap).
        "daily_questions": 100,
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@lru_cache(maxsize=1)
def settings() -> dict[str, dict[str, Any]]:
    """Defaults overlaid with the user's TOML file (if any)."""
    user: dict = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            user = tomllib.load(f)
    return _merge(DEFAULTS, user)


_MISSING = object()


def cfg(section: str, key: str, default: Any = _MISSING) -> Any:
    """One configuration value; ``default`` wins over the built-in default."""
    sec = settings().get(section, {})
    if key in sec:
        return sec[key]
    if default is not _MISSING:
        return default
    raise KeyError(f"unknown config key [{section}] {key}")


def path(key: str) -> Path:
    """A ``[paths]`` entry: absolute as is, relative against TOOLS for the
    shared keys (models, virtualenvs) and against the project otherwise."""
    p = Path(cfg("paths", key)).expanduser()
    if p.is_absolute():
        return p
    return (TOOLS if key in TOOL_KEYS else PROJECT) / p


def export_env() -> None:
    """Pin the resolved project and tools for child processes (Kraken,
    the HTR worker in its own virtualenv, the remote worker), which would
    otherwise resolve them again from their own working directory."""
    os.environ.setdefault("METRIKON_PROJECT", str(PROJECT))
    os.environ.setdefault("METRIKON_TOOLS", str(TOOLS))


def env(name: str, default: str | None = None) -> str | None:
    """Environment override: ``METRIKON_<NAME>``."""
    return os.environ.get(f"METRIKON_{name}", default)
