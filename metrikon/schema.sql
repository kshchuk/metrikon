-- Archive database. The single source of truth.
-- Principle: raw facts are immutable, everything derived is rebuilt, human decisions survive everything.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------- Layer 1: what physically exists ----------

-- Document = one PDF from the archive.
CREATE TABLE IF NOT EXISTS document (
    id           TEXT PRIMARY KEY,       -- 'receipts/1908'
    folder       TEXT NOT NULL,          -- 'Receipts'
    filename     TEXT NOT NULL,          -- original name from the zip (decoded)
    zip_member   TEXT NOT NULL,          -- raw name inside the zip (for reproducibility)
    year_hint    INTEGER,                -- year from the file name, if any. A hint, not a fact.
    is_manuscript_hint INTEGER DEFAULT 0,-- a manuscript marker in the name (cfg ingest.manuscript_markers)
    n_pdf_pages  INTEGER NOT NULL,
    sha256       TEXT NOT NULL,          -- content hash: the identity of a document (re-adding is a no-op)
    bytes        INTEGER NOT NULL,
    source       TEXT,                   -- where it was added from: zip, folder, file or URL
    kind         TEXT NOT NULL DEFAULT 'pdf',  -- pdf | images
    added_at     TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_document_sha ON document(sha256);

-- Year of a document, decided by the identity stage (docyear.py) or a person.
CREATE TABLE IF NOT EXISTS document_year (
    document_id TEXT PRIMARY KEY REFERENCES document(id) ON DELETE CASCADE,
    year        INTEGER NOT NULL,
    precision   TEXT NOT NULL,           -- year | decade
    source      TEXT NOT NULL,
    note        TEXT,
    decided_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- One scanner pass = one PDF page.
-- Several passes may cover one physical sheet (large documents).
CREATE TABLE IF NOT EXISTS scan_pass (
    id           TEXT PRIMARY KEY,       -- 'receipts/1908/000'
    document_id  TEXT NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    pdf_page     INTEGER NOT NULL,
    width        INTEGER NOT NULL,
    height       INTEGER NOT NULL,
    dpi          INTEGER NOT NULL,
    image_path   TEXT NOT NULL,          -- relative to data/
    -- source diagnostics: how many MRC layers there were and whether it is a lossy composite
    n_mrc_layers INTEGER,
    quality      TEXT NOT NULL DEFAULT 'pdf',  -- e.g. 'mrc-150' (mixed raster) or 'pdf-600'
    legacy_text  TEXT,                   -- embedded OCR layer of the PDF. A weak signal, not the truth.
    UNIQUE (document_id, pdf_page)
);

-- Logical sheet: what a person would call "one piece of paper".
-- Usually 1:1 with scan_pass, but 1:n for large sheets.
CREATE TABLE IF NOT EXISTS sheet (
    id           TEXT PRIMARY KEY,
    document_id  TEXT NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    ordinal      INTEGER NOT NULL,       -- order of the sheet within the document
    image_path   TEXT,                   -- stitched image, if there are several passes
    stitch_state TEXT NOT NULL DEFAULT 'single'
                 CHECK (stitch_state IN ('single','proposed','confirmed','rejected','manual','manual-stacked')),
    UNIQUE (document_id, ordinal)
);

CREATE TABLE IF NOT EXISTS sheet_pass (
    sheet_id     TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    scan_pass_id TEXT NOT NULL REFERENCES scan_pass(id) ON DELETE CASCADE,
    homography   TEXT,                   -- JSON 3x3, position of the pass within the sheet
    n_inliers    INTEGER,                -- how many matches supported the homography
    PRIMARY KEY (sheet_id, scan_pass_id)
);

-- Image processing variants. The HTR benchmark picks the one that works best.
CREATE TABLE IF NOT EXISTS page_variant (
    id           INTEGER PRIMARY KEY,
    sheet_id     TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    variant      TEXT NOT NULL,          -- orig|deskew|clahe|demrc|sr2x|sr4x|bin
    image_path   TEXT NOT NULL,
    params       TEXT,                   -- JSON
    UNIQUE (sheet_id, variant)
);

-- ---------- Layer 2: what the machine assumes ----------

CREATE TABLE IF NOT EXISTS classification (
    sheet_id     TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    script       TEXT,   -- latin-print|latin-cursive|kurrent|fraktur|cyrillic-print|cyrillic-cursive|mixed
    language     TEXT,   -- pl|de|uk|ru|uk-latin|mixed
    production   TEXT,   -- manuscript|typed|printed-form|hybrid
    doc_type     TEXT,
    legibility   INTEGER CHECK (legibility BETWEEN 0 AND 3),
    layout       TEXT,   -- column|table|form-grid|mixed
    confidence   REAL,
    source       TEXT NOT NULL DEFAULT 'model',  -- model|human
    raw          TEXT    -- full model answer, JSON
);

-- ---------- Layer 3: what a human decided. The most valuable part of the database. ----------
-- Survives any pipeline re-run. Never overwritten by automation.

CREATE TABLE IF NOT EXISTS review_task (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,          -- classification|stitch|template|htr-line|entity|identity|number
    target       TEXT NOT NULL,          -- what it points at (sheet_id, line_id, person_id...)
    payload      TEXT NOT NULL,          -- JSON: everything needed to render the card
    leverage     REAL NOT NULL DEFAULT 0,-- how many facts it affects; queue ordering
    state        TEXT NOT NULL DEFAULT 'open'
                 CHECK (state IN ('open','locked','done','skipped')),
    locked_by    TEXT,
    locked_until TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (kind, target)
);
CREATE INDEX IF NOT EXISTS idx_review_open ON review_task(state, leverage DESC);

CREATE TABLE IF NOT EXISTS review_decision (
    id           INTEGER PRIMARY KEY,
    task_id      INTEGER NOT NULL REFERENCES review_task(id) ON DELETE CASCADE,
    reviewer     TEXT NOT NULL,          -- who. In a family archive this is evidence in itself.
    verdict      TEXT NOT NULL,          -- JSON: the decision
    unsure       INTEGER NOT NULL DEFAULT 0,  -- "I don't know" is a full-fledged answer
    note         TEXT,                   -- oral memory of relatives. Not derivable from the documents.
    decided_at   TEXT NOT NULL DEFAULT (datetime('now')),
    -- Global id for two-way sync between a worker copy and the hub (sync.py):
    -- row ids differ between copies, the uid does not. Same as db.migrate().
    uid          TEXT
);
CREATE INDEX IF NOT EXISTS idx_decision_task ON review_decision(task_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_decision_uid ON review_decision(uid);
CREATE TRIGGER IF NOT EXISTS trg_decision_uid
    AFTER INSERT ON review_decision WHEN NEW.uid IS NULL
    BEGIN UPDATE review_decision SET uid = lower(hex(randomblob(16))) WHERE id = NEW.id; END;

CREATE TABLE IF NOT EXISTS reviewer (
    email        TEXT PRIMARY KEY,
    display_name TEXT,
    role         TEXT NOT NULL DEFAULT 'reviewer',  -- reviewer|owner
    added_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Results of the multi-pass scan analysis (stage 1b).
CREATE TABLE IF NOT EXISTS stitch_pair (
    id           INTEGER PRIMARY KEY,
    document_id  TEXT NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    pass_a       TEXT NOT NULL REFERENCES scan_pass(id) ON DELETE CASCADE,
    pass_b       TEXT NOT NULL REFERENCES scan_pass(id) ON DELETE CASCADE,
    verdict      TEXT NOT NULL,   -- overlap|duplicate|uncertain|same-template|distinct|degenerate
    n_matches    INTEGER, n_inliers INTEGER, inlier_ratio REAL,
    overlap_frac REAL, agreement REAL, scale REAL, shear REAL,
    homography   TEXT, reason TEXT,
    UNIQUE (pass_a, pass_b)
);
CREATE INDEX IF NOT EXISTS idx_stitch_verdict ON stitch_pair(verdict);

-- Observations about a sheet that concern later stages rather than its class:
-- rotation (segmentation needs upright lines), several documents on one scan
-- (segmentation has to cut them into separate documents). The first records
-- come from operator comments; they then serve as the reference for automatic
-- detection.
CREATE TABLE IF NOT EXISTS sheet_flag (
    sheet_id   TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,          -- rotate_cw | multi_document
    value      TEXT,                   -- 90/180/270 | number of documents
    source     TEXT NOT NULL,          -- human | auto
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (sheet_id, kind)
);

-- Stage 4. Orientation: in which rotation the sheet reads correctly.
-- Segmentation and recognition only work on upright text.
CREATE TABLE IF NOT EXISTS sheet_orientation (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    rotate_cw  INTEGER NOT NULL CHECK (rotate_cw IN (0, 90, 180, 270)),
    source     TEXT NOT NULL,          -- auto | human
    confident  INTEGER NOT NULL,       -- 0 → card for the operator
    metrics    TEXT,                   -- JSON: baseline length and ink above/below them per rotation
    image_path TEXT NOT NULL,          -- upright image (for 0° the sheet itself)
    decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Lines and regions found by segmentation, in coordinates of the upright image.
CREATE TABLE IF NOT EXISTS seg_region (
    id        TEXT PRIMARY KEY,
    sheet_id  TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    type      TEXT,
    boundary  TEXT NOT NULL            -- JSON [[x,y],...]
);
CREATE TABLE IF NOT EXISTS seg_line (
    id        TEXT PRIMARY KEY,        -- {sheet_id}/l{ordinal:03d}
    sheet_id  TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    region_id TEXT,
    ordinal   INTEGER NOT NULL,        -- reading order according to Kraken
    baseline  TEXT NOT NULL,           -- JSON
    boundary  TEXT NOT NULL,           -- JSON
    engine    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_seg_line_sheet ON seg_line(sheet_id, ordinal);

-- Queue of heavy compute jobs. Lives on the hub together with the data; it is
-- executed by a worker (`metrikon worker`) that connects over SSH on its own.
-- On a single machine the hub and the worker are the same host.
-- See metrikon/remote.py.
CREATE TABLE IF NOT EXISTS compute_job (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'queued'
                CHECK (state IN ('queued', 'running', 'done', 'failed')),
    note        TEXT,
    worker      TEXT,
    log         TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    started_at  TEXT,
    finished_at TEXT,
    -- The log only arrives at the end, so without this a run looks mute:
    -- "running" and nothing more. The worker pushes its last line here.
    progress    TEXT,
    progress_at TEXT,
    -- Higher = earlier. The queue is mostly FIFO, and that is right: the order
    -- reflects intent. But sometimes something urgent appears (free disk space,
    -- check something just fixed) and it should not wait behind ten jobs.
    priority    INTEGER NOT NULL DEFAULT 0
);

-- When the worker last checked in. The worker calls `job claim` every time,
-- even when the queue is empty, and that is exactly what serves as the
-- heartbeat. Without it a dead worker and a slow one look the same (a job can
-- hang for hours while the worker machine is asleep).
CREATE TABLE IF NOT EXISTS worker_seen (
    worker  TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);

-- Personal invitations. The token is shown once at creation; the database
-- stores only its SHA-256, so a leaked database grants no access. The name from
-- the invitation signs the person's decisions, so signing with someone else's
-- name is impossible.
CREATE TABLE IF NOT EXISTS invite (
    id           INTEGER PRIMARY KEY,
    token_hash   TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    role         TEXT NOT NULL DEFAULT 'reviewer' CHECK (role IN ('reviewer', 'owner')),
    created_by   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    last_seen_at TEXT,
    revoked_at   TEXT
);

-- Machine text layer: what an engine read in a line. Human decisions never go
-- here; they have a separate layer, as everywhere in this project.
-- routed_by says what the engine choice rests on: "kind" means the line class
-- from the operator, "sheet" means the sheet class, "fallback" means a sheet
-- without a script label. The last two are approximations, not measurements.
CREATE TABLE IF NOT EXISTS line_text (
    line_id    TEXT PRIMARY KEY REFERENCES seg_line(id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    engine     TEXT NOT NULL,
    lang       TEXT,
    kind       TEXT,
    routed_by  TEXT NOT NULL CHECK (routed_by IN ('kind', 'sheet', 'fallback')),
    chars      INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    -- Agreement of two engines on the line: 0 = identical reading, 1 = nothing
    -- in common. NULL = no second pass has run on this line yet (db.migrate()).
    agreement     REAL,
    second_engine TEXT
);
CREATE INDEX IF NOT EXISTS idx_line_text_engine ON line_text(engine);
CREATE INDEX IF NOT EXISTS idx_line_text_routed ON line_text(routed_by);

-- A second hypothesis for the same line. In our experiments engines correctly
-- read DIFFERENT words (on Polish cursive the best one alone got about 30% of
-- lines verbatim, together they covered about 47%), and agreement between them
-- predicts correctness: where two engines agree, the error against the ground
-- truth was 0.08-0.30; where they disagree, 0.42-0.56.
-- So a second hypothesis provides both material for an arbiter and a free
-- confidence estimate.
CREATE TABLE IF NOT EXISTS line_hypothesis (
    line_id    TEXT NOT NULL REFERENCES seg_line(id) ON DELETE CASCADE,
    engine     TEXT NOT NULL,
    lang       TEXT,
    text       TEXT NOT NULL,
    chars      INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (line_id, engine)
);
CREATE INDEX IF NOT EXISTS idx_hyp_engine ON line_hypothesis(engine);

-- Stage 8: structured facts from the text that was read.
--
-- Hard rule: every field must point to the line it was taken from. A field
-- without that anchor is rejected and never reaches the database. This is what
-- separates a knowledge base from plausible fiction: on HTR with a CER around
-- 0.33 a model will happily "read" a surname that is not on the paper, and
-- without the check it would enter the family tree as a fact.
--
-- The bbox is not stored separately: it is derived from seg_line.boundary via
-- line_id, so storing it again would create a second source of truth.
CREATE TABLE IF NOT EXISTS fact (
    id         INTEGER PRIMARY KEY,
    sheet_id   TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    doc_type   TEXT NOT NULL,        -- which schema was used for extraction
    field      TEXT NOT NULL,        -- field of the schema
    value      TEXT NOT NULL,
    line_id    TEXT REFERENCES seg_line(id) ON DELETE SET NULL,
    -- How much the value is really present in that line: 1.0 means verbatim,
    -- lower means a partial match. Below GROUND_MIN the row is not stored at all.
    grounded   REAL NOT NULL,
    -- Fingerprint of the line text at the time of the check. A fact is anchored
    -- not just to a line but to HOW it was read at that moment: a re-run with a
    -- better model changes the text, and the anchor silently goes stale. After
    -- re-reading the handwriting with a better model, a noticeable share of
    -- facts no longer passed the threshold although they looked valid in the
    -- database.
    text_hash  TEXT,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (sheet_id, field, value, line_id)
);
CREATE INDEX IF NOT EXISTS idx_fact_sheet ON fact(sheet_id);
CREATE INDEX IF NOT EXISTS idx_fact_field ON fact(field, value);

-- Sheets that extraction has already tried: so a re-run does not start from
-- scratch, and so it is visible where the model produced nothing (rather than
-- plain silence).
CREATE TABLE IF NOT EXISTS fact_run (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    doc_type   TEXT NOT NULL,
    n_fields   INTEGER NOT NULL DEFAULT 0,   -- how many fields were accepted
    n_rejected INTEGER NOT NULL DEFAULT 0,   -- how many were rejected for lack of an anchor
    note       TEXT,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Values the model proposed but the check rejected: not present in the line
-- (grounded < GROUND_MIN) or not looking like their field. They are handed to
-- humans in groups, one card per sheet (facts.build_check_cards).
CREATE TABLE IF NOT EXISTS fact_rejected (
    id         INTEGER PRIMARY KEY,
    sheet_id   TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    doc_type   TEXT NOT NULL,
    field      TEXT NOT NULL,
    value      TEXT NOT NULL,
    line_id    TEXT REFERENCES seg_line(id) ON DELETE CASCADE,
    reason     TEXT NOT NULL,        -- ground | type
    grounded   REAL,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (sheet_id, field, value, line_id)
);

-- Stage 9, step 1 (metrikon/persons.py): a mention of a person in a document.
-- A person is a cluster of mentions (next step); here it is only "as written
-- on the sheet".
CREATE TABLE IF NOT EXISTS person_mention (
    id         INTEGER PRIMARY KEY,
    sheet_id   TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    doc_type   TEXT,
    local_id   INTEGER NOT NULL,      -- person number in the model answer (for relations)
    name       TEXT NOT NULL,         -- as written, in the grammatical case of the text
    role       TEXT NOT NULL,
    sex        TEXT,
    line_id    TEXT REFERENCES seg_line(id) ON DELETE SET NULL,
    grounded   REAL NOT NULL,
    text_hash  TEXT,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_pm_sheet ON person_mention(sheet_id);
CREATE TABLE IF NOT EXISTS mention_attr (
    id         INTEGER PRIMARY KEY,
    mention_id INTEGER NOT NULL REFERENCES person_mention(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,         -- birth_date, house_no, place, ...
    value      TEXT NOT NULL,
    line_id    TEXT REFERENCES seg_line(id) ON DELETE SET NULL,
    grounded   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ma_mention ON mention_attr(mention_id);
CREATE TABLE IF NOT EXISTS mention_rel (
    id         INTEGER PRIMARY KEY,
    mention_id INTEGER NOT NULL REFERENCES person_mention(id) ON DELETE CASCADE,
    rel        TEXT NOT NULL,         -- this mention IS <rel> OF target
    target_id  INTEGER NOT NULL REFERENCES person_mention(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mr_mention ON mention_rel(mention_id);
-- Normalised name of a mention (identity.normalize): nominative case,
-- canonical spelling.
CREATE TABLE IF NOT EXISTS mention_name (
    mention_id INTEGER PRIMARY KEY REFERENCES person_mention(id) ON DELETE CASCADE,
    given      TEXT NOT NULL,
    surname    TEXT NOT NULL,
    maiden     TEXT NOT NULL DEFAULT '',
    nickname   TEXT NOT NULL DEFAULT '',
    sex        TEXT,
    model      TEXT NOT NULL
);
-- Persons are clusters of mentions (identity.cluster). Recomputed every time;
-- human decisions live in identity_override and take precedence over automation.
CREATE TABLE IF NOT EXISTS person (
    id          INTEGER PRIMARY KEY,
    given       TEXT, surname TEXT, sex TEXT,
    father_given TEXT,
    n_mentions  INTEGER NOT NULL,
    first_year  INTEGER, last_year INTEGER, birth_year INTEGER
);
CREATE TABLE IF NOT EXISTS person_link (
    mention_id INTEGER PRIMARY KEY REFERENCES person_mention(id) ON DELETE CASCADE,
    person_id  INTEGER NOT NULL REFERENCES person(id) ON DELETE CASCADE,
    how        TEXT NOT NULL             -- splink | parent | spouse | human
);
CREATE TABLE IF NOT EXISTS identity_override (
    mention_a  INTEGER NOT NULL REFERENCES person_mention(id) ON DELETE CASCADE,
    mention_b  INTEGER NOT NULL REFERENCES person_mention(id) ON DELETE CASCADE,
    same       INTEGER NOT NULL,         -- 1 = same person, 0 = different
    reviewer   TEXT, decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (mention_a, mention_b)
);
-- Canonical spelling of a surname (surname-group cards, a human decision):
-- 'Nowack', 'Nowag' → 'Nowak'. A variant not listed here stays as it is.
CREATE TABLE IF NOT EXISTS surname_canon (
    variant    TEXT PRIMARY KEY,
    canonical  TEXT NOT NULL,
    reviewer   TEXT,
    decided_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS person_run (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    doc_type   TEXT,
    n_persons  INTEGER NOT NULL DEFAULT 0,
    n_rejected INTEGER NOT NULL DEFAULT 0,
    note       TEXT,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Small switches that a person should change from the UI rather than by
-- editing code. So far there is one: pausing the compute queue.
CREATE TABLE IF NOT EXISTS setting (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    changed_by TEXT,
    changed_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Stage 7: text layers on top of the diplomatic one (line_text, which is never
-- rewritten).
--
-- The normalised layer is per line: same language, modern spelling, obvious
-- reading errors fixed. Every line is checked mechanically (layers.check_norm):
-- at most MAX_EDIT characters changed, the same numbers and word count. What
-- does not pass gets status='rejected', an empty norm and the cause in reason.
-- gate says why the line was sent to the model at all: print / agree / no-second.
CREATE TABLE IF NOT EXISTS line_norm (
    line_id    TEXT PRIMARY KEY REFERENCES seg_line(id) ON DELETE CASCADE,
    norm       TEXT,
    status     TEXT NOT NULL CHECK (status IN ('ok', 'same', 'rejected')),
    reason     TEXT,
    gate       TEXT NOT NULL,
    edit       REAL,
    src_hash   TEXT NOT NULL,     -- fingerprint of the diplomatic text (like fact.text_hash)
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_line_norm_status ON line_norm(status);

-- Translation into the target language (archive.target_language), per sheet,
-- made from the normalised layer; unreliable lines are marked "[…]" in it.
-- A reading aid, NOT a source of facts.
CREATE TABLE IF NOT EXISTS sheet_translation (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    text       TEXT,
    status     TEXT NOT NULL CHECK (status IN ('ok', 'rejected')),
    reason     TEXT,
    share      REAL,              -- share of the sheet's characters coming from reliable lines
    src_hash   TEXT NOT NULL,
    model      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Labels from a model rather than a human: for fine-tuning, NOT for measurement
-- (e.g. drafts from a strong cloud model on Latin-script lines that the owner
-- decided to trust without correction). A separate table rather than
-- review_decision, so such lines never end up in the bench or in the held-out
-- set: measuring a model on another model's labels measures similarity, not
-- correctness.
CREATE TABLE IF NOT EXISTS pseudo_label (
    line_id    TEXT PRIMARY KEY REFERENCES seg_line(id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    source     TEXT NOT NULL,     -- which model and in which mode
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ---------- Tables owned by later stages ----------
-- Each stage also creates its own tables (and adds newer columns) when it
-- runs; they are declared here as well so that a fresh database can run the
-- stages in any order without 'no such table' errors.

CREATE TABLE IF NOT EXISTS human_pair (
    pass_a   TEXT NOT NULL, pass_b TEXT NOT NULL,
    verdict  TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    note     TEXT,
    applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (pass_a, pass_b));

CREATE TABLE IF NOT EXISTS sheet_template_desc (
    sheet_id TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    has_grid INTEGER NOT NULL,
    vec      BLOB NOT NULL);

CREATE TABLE IF NOT EXISTS template_pair (
    sheet_a TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    sheet_b TEXT NOT NULL REFERENCES sheet(id) ON DELETE CASCADE,
    cos       REAL NOT NULL,
    verdict   TEXT NOT NULL,
    n_inliers INTEGER, agreement REAL, overlap_frac REAL,
    PRIMARY KEY (sheet_a, sheet_b));

CREATE TABLE IF NOT EXISTS sheet_template (
    sheet_id    TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    template_id TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS sheet_class (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    script     TEXT, script_conf REAL,
    language   TEXT, language_conf REAL,
    production TEXT, production_conf REAL,
    doc_type   TEXT, doc_type_conf REAL,
    source     TEXT NOT NULL DEFAULT 'cheap',
    needs_vlm  INTEGER NOT NULL DEFAULT 0,
    raw        TEXT);

CREATE TABLE IF NOT EXISTS sheet_class_vlm (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    script     TEXT, language TEXT, production TEXT,
    has_handwriting INTEGER, legible INTEGER,
    note       TEXT, model TEXT NOT NULL, raw TEXT,
    seconds    REAL, prompt TEXT,
    rotate_cw  INTEGER);

CREATE TABLE IF NOT EXISTS sheet_class_final (
    sheet_id   TEXT PRIMARY KEY REFERENCES sheet(id) ON DELETE CASCADE,
    script     TEXT, language TEXT, production TEXT, doc_type TEXT,
    confidence REAL NOT NULL,
    origin     TEXT NOT NULL,
    conflict   TEXT,
    hand_script TEXT,
    note       TEXT);

CREATE TABLE IF NOT EXISTS duplicate_pass (
    pass_id    TEXT PRIMARY KEY REFERENCES scan_pass(id) ON DELETE CASCADE,
    of_pass    TEXT NOT NULL REFERENCES scan_pass(id) ON DELETE CASCADE,
    agreement  REAL, reason TEXT,
    applied_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
