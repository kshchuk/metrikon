"""Web review queue. Several people, access from any device.

Authentication mode comes from ``METRIKON_AUTH_MODE`` (the CLI sets it) or,
failing that, from ``[web] auth_mode``. It is chosen explicitly at start-up,
because it decides what can be trusted at all:

  header  — an authenticating reverse proxy (Cloudflare Access, oauth2-proxy,
            Authelia, ...) puts the user's identity into the header named by
            ``[web] auth_header``. The app itself lets nobody in and never
            sees passwords. The header may be trusted ONLY when the app cannot
            be reached bypassing the proxy, so listen on 127.0.0.1 and expose
            the app only through the proxy.
  invite  — personal invitation links. The token lands in a cookie, the
            database keeps only its SHA-256, and decisions are signed with the
            name from the invitation.
  lan     — listen on the local network; the proxy header is NOT trusted at
            all. A shared token (``METRIKON_LAN_TOKEN``) is optional: without
            it anyone on the network gets in, and reviewers give their own name.
  dev     — loopback, one fixed user (``METRIKON_DEV_USER``).

Human decisions always win over automation: they are only ever appended to
``review_decision``, never overwritten, and every apply step takes the latest
decision on a card.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import secrets
import sqlite3
import time
from urllib.parse import unquote
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Cookie, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse)

import cv2

from ..config import cfg, env
from ..db import DATA, connect

LOCK_MINUTES = 10
UI = Path(__file__).parent / "ui.html"

AUTH_MODE = env("AUTH_MODE") or cfg("web", "auth_mode")
LAN_TOKEN = env("LAN_TOKEN", "") or ""
# Name of the identity header set by the authenticating proxy (header mode).
AUTH_HEADER = cfg("web", "auth_header")
# Reviewer's self-chosen name in lan mode (percent-encoded by the front end).
NAME_HEADER = "X-Metrikon-Reviewer"
COOKIE = "metrikon_token"
ARCHIVE_NAME = cfg("archive", "name")

app = FastAPI(title=f"{ARCHIVE_NAME} — review queue")


def db() -> sqlite3.Connection:
    return connect()


def write_retry(fn, attempts: int = 4, base: float = 0.4):
    """Retry a write while a background stage holds the single WAL writer slot.

    The worst thing that can happen to this interface is a lost operator
    decision. The person has already made it; losing it because templates
    happened to be clustering at that moment is unacceptable. So writes are
    retried, and if that fails we return 503, which the front end shows and
    retries itself, instead of a silent error.
    """
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            last = exc
            time.sleep(base * (2 ** i))
    raise HTTPException(503, "the database is busy with a background stage, try again") from last


# State a card returns to when its lock is removed. Not simply 'open': a card
# the operator came back to in order to correct a decision has already been
# reviewed, and once released it must stay reviewed instead of going back to
# the queue for someone else. The latest decision on the card decides.
RESTORE_STATE = """CASE (SELECT unsure FROM review_decision x
                          WHERE x.task_id = review_task.id
                          ORDER BY x.decided_at DESC, x.uid DESC LIMIT 1)
                    WHEN 0 THEN 'done' WHEN 1 THEN 'skipped' ELSE 'open' END"""


def task_json(conn: sqlite3.Connection, row: sqlite3.Row, email: str,
              resumed: bool = False) -> dict:
    """A card for the front end. If this reviewer has already answered it,
    their latest answer is attached so that it can be corrected."""
    out = {"id": row["id"], "kind": row["kind"], "target": row["target"],
           "leverage": row["leverage"], "payload": json.loads(row["payload"])}
    if resumed:
        out["resumed"] = True
    prev = conn.execute(
        "SELECT id, verdict, unsure, note, decided_at FROM review_decision"
        " WHERE task_id=? AND reviewer=? ORDER BY id DESC LIMIT 1",
        (row["id"], email)).fetchone()
    if prev is not None:
        try:
            verdict = json.loads(prev["verdict"])
        except (TypeError, json.JSONDecodeError):
            verdict = None
        out["previous"] = {"decision_id": prev["id"], "verdict": verdict,
                           "unsure": bool(prev["unsure"]), "note": prev["note"],
                           "decided_at": prev["decided_at"]}
    return out


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite_for(token: str | None) -> sqlite3.Row | None:
    """A valid invitation for the cookie token. A revoked one is invalid at once."""
    if not token:
        return None
    conn = db()
    row = conn.execute("SELECT * FROM invite WHERE token_hash = ? AND revoked_at IS NULL",
                       (token_hash(token),)).fetchone()
    if row is not None:
        try:  # last visit at most once per 5 min; a failure must not break access
            conn.execute("UPDATE invite SET last_seen_at = datetime('now','localtime')"
                         " WHERE id = ? AND (last_seen_at IS NULL OR"
                         " last_seen_at < datetime('now','localtime','-5 minutes'))",
                         (row["id"],))
            conn.commit()
        except sqlite3.OperationalError:
            pass
    return row


def cookie_ok(token: str | None, proxy_user: str | None = None) -> bool:
    """Access to images: the same rules as for the data."""
    if AUTH_MODE == "header":
        return bool((proxy_user or "").strip())
    if AUTH_MODE == "invite":
        return invite_for(token) is not None
    if AUTH_MODE == "lan":
        return not LAN_TOKEN or token == LAN_TOKEN
    return True


def has_token(token: str | None, proxy_user: str | None = None) -> bool:
    """The person is individually identified: a personal invitation, the shared
    network token, or an identity from the authenticating proxy. The archive
    chat (which costs money per question) is only for them; the open
    local-network mode without a token does not get it."""
    if AUTH_MODE == "header":
        return bool((proxy_user or "").strip())
    if AUTH_MODE == "invite":
        return invite_for(token) is not None
    if AUTH_MODE == "lan":
        return bool(LAN_TOKEN) and token == LAN_TOKEN
    return bool(env("DEV_USER"))     # local development


def require_owner(token: str | None) -> sqlite3.Row:
    inv = invite_for(token) if AUTH_MODE == "invite" else None
    if inv is None or inv["role"] != "owner":
        raise HTTPException(403, "archive owner only")
    return inv


def whoami(proxy_user: str | None, token: str | None = None,
           name: str | None = None) -> str:
    if AUTH_MODE == "header":
        # Trusted only because the app is reachable solely through the proxy.
        who = (proxy_user or "").strip()[:120]
        if not who:
            raise HTTPException(401, f"Missing {AUTH_HEADER}: open the site through"
                                     " the authenticating proxy")
        return who
    if AUTH_MODE == "invite":
        # The name comes from the invitation; the reviewer-name header is ignored.
        inv = invite_for(token)
        if inv is None:
            raise HTTPException(401, "A personal link is required")
        return inv["name"]
    if AUTH_MODE == "lan":
        # Here the proxy header is just text from the client and must not be
        # trusted: anyone on the local network can set it.
        if LAN_TOKEN and token != LAN_TOKEN:
            raise HTTPException(401, "A link with the token is required")
        # HTTP headers are latin-1 by specification, so non-Latin names would
        # arrive mangled. The front end sends them percent-encoded.
        who = unquote(name or "").strip()[:60]
        return who or "anonymous"
    dev = env("DEV_USER")
    if not dev:
        raise HTTPException(401, "No --dev-user given")
    return dev


@app.get("/", response_class=HTMLResponse)
def index(request: Request, t: str | None = None):
    if AUTH_MODE == "invite" and t:
        # Invitation link: token → cookie, and strip it from the address bar so
        # it does not stay in the browser history or travel with a screenshot.
        r = RedirectResponse("/", status_code=303)
        if invite_for(t) is not None:
            secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            r.set_cookie(COOKIE, t, httponly=True, samesite="lax", secure=secure,
                         max_age=60 * 60 * 24 * 180)
        return r
    if AUTH_MODE == "lan" and t and LAN_TOKEN and t == LAN_TOKEN:
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, t, httponly=True, samesite="lax",
                     max_age=60 * 60 * 24 * 90)
        return r
    # The page itself carries no data: the front end checks access through
    # /api/me, and everything behind it is protected.
    #
    # The page is a single-page app: an open tab never reloads by itself, and
    # after a UI update a reviewer would keep seeing old cards rendered by old
    # code. So the version is baked in, and the front end compares it with
    # /api/version and reloads on its own.
    page = (UI.read_text(encoding="utf-8")
            .replace("__UI_VERSION__", ui_version())
            .replace("__ARCHIVE_NAME__", html.escape(str(ARCHIVE_NAME))))
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def ui_version() -> str:
    return str(int(UI.stat().st_mtime))


@app.get("/api/version")
def api_version():
    return JSONResponse({"ui": ui_version()}, headers={"Cache-Control": "no-store"})


@app.get("/api/me")
def api_me(proxy_user: str | None = Header(None, alias=AUTH_HEADER),
           metrikon_token: str | None = Cookie(None),
           name: str | None = Header(None, alias=NAME_HEADER)):
    email = whoami(proxy_user, metrikon_token, name)
    conn = db()
    conn.execute("INSERT OR IGNORE INTO reviewer (email) VALUES (?)", (email,))
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM review_task").fetchone()[0]
    done = conn.execute("SELECT COUNT(*) FROM review_task WHERE state='done'").fetchone()[0]
    mine = conn.execute(
        "SELECT COUNT(*) FROM review_decision WHERE reviewer=?", (email,)
    ).fetchone()[0]
    locked = conn.execute(
        "SELECT COUNT(*) FROM review_task WHERE state='locked'").fetchone()[0]
    role = None
    if AUTH_MODE == "invite":
        role = invite_for(metrikon_token)["role"]
    return {"email": email, "total": total, "done": done, "mine": mine,
            "locked": locked, "mode": AUTH_MODE, "role": role,
            "archive": ARCHIVE_NAME,
            "can_ask": has_token(metrikon_token, proxy_user)}


@app.get("/api/invites")
def api_invites(metrikon_token: str | None = Cookie(None)):
    require_owner(metrikon_token)
    rows = db().execute(
        "SELECT id, name, role, created_by, created_at, last_seen_at, revoked_at"
        " FROM invite ORDER BY revoked_at IS NOT NULL, id DESC").fetchall()
    return {"invites": [dict(r) for r in rows]}


@app.get("/api/compute")
def api_compute(metrikon_token: str | None = Cookie(None)):
    """State of heavy compute: the job queue, worker heartbeats, the human queue.

    Owner only: the log field may contain paths and host names.
    """
    require_owner(metrikon_token)
    conn = db()
    jobs = conn.execute(
        "SELECT id, kind, state, note, worker, created_at, started_at, finished_at,"
        "       progress, progress_at, priority,"
        # A log can be tens of thousands of characters — the list gets only the tail.
        "       substr(COALESCE(log, ''), -400) AS log_tail"
        "  FROM compute_job ORDER BY id DESC LIMIT 20").fetchall()
    workers = conn.execute(
        "SELECT worker, seen_at,"
        "       CAST((julianday('now','localtime') - julianday(seen_at)) * 86400 AS INTEGER)"
        "         AS seen_ago_s"
        "  FROM worker_seen ORDER BY seen_at DESC").fetchall()
    queue = conn.execute(
        "SELECT kind, COUNT(*) AS n FROM review_task WHERE state = 'open'"
        " GROUP BY kind ORDER BY n DESC").fetchall()
    from ..remote import paused
    from ..resources import job_resources
    jobs = [dict(r) for r in jobs]
    for j in jobs:
        j["resources"] = job_resources(j["kind"])
    return {"jobs": jobs,
            "workers": [dict(r) for r in workers],
            "queue": [dict(r) for r in queue],
            "paused": paused(conn),
            "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


@app.post("/api/compute/pause")
async def api_compute_pause(request: Request,
                            metrikon_token: str | None = Cookie(None)):
    """Pause the compute queue. It stops only HANDING OUT new jobs — whatever is
    already running finishes. Otherwise a fine-tuning run of many hours could
    be cut off with a single click, and it cannot be resumed."""
    owner = require_owner(metrikon_token)
    body = await request.json()
    on = "1" if body.get("paused") else "0"
    # Cancelling the current job is a separate switch: pause only prevents
    # taking new work, while this asks the worker to stop what it is computing.
    # The worker learns about it within twenty seconds, when it pushes its
    # next progress line.
    abort = "1" if body.get("abort") else "0"
    conn = db()

    def save():
        conn.execute(
            "INSERT INTO setting (key, value, changed_by, changed_at)"
            " VALUES ('compute_paused', ?, ?, datetime('now','localtime'))"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            " changed_by=excluded.changed_by, changed_at=excluded.changed_at",
            (on, owner["name"]))
        conn.execute(
            "INSERT INTO setting (key, value, changed_by, changed_at)"
            " VALUES ('compute_abort', ?, ?, datetime('now','localtime'))"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
            " changed_by=excluded.changed_by, changed_at=excluded.changed_at",
            (abort, owner["name"]))
        conn.commit()

    write_retry(save)
    return {"paused": on == "1"}


def create_invite(conn: sqlite3.Connection, name: str, role: str,
                  created_by: str | None) -> tuple[int, str]:
    name = " ".join((name or "").split())[:60]
    if not name:
        raise ValueError("empty name")
    if role not in ("reviewer", "owner"):
        raise ValueError("unknown role")
    token = secrets.token_urlsafe(24)
    cur = conn.execute("INSERT INTO invite (token_hash, name, role, created_by)"
                       " VALUES (?,?,?,?)", (token_hash(token), name, role, created_by))
    conn.commit()
    return cur.lastrowid, token


@app.post("/api/invites")
async def api_invite_create(request: Request, metrikon_token: str | None = Cookie(None)):
    owner = require_owner(metrikon_token)
    body = await request.json()
    conn = db()
    try:
        inv_id, token = write_retry(lambda: create_invite(
            conn, body.get("name"), body.get("role") or "reviewer", owner["name"]))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # The token is returned only here and only once: the database does not have it.
    return {"id": inv_id, "token": token}


@app.post("/api/invites/{inv_id}/revoke")
def api_invite_revoke(inv_id: int, metrikon_token: str | None = Cookie(None)):
    require_owner(metrikon_token)
    conn = db()
    row = conn.execute("SELECT role FROM invite WHERE id=? AND revoked_at IS NULL",
                       (inv_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no valid invitation")
    owners = conn.execute("SELECT COUNT(*) FROM invite WHERE role='owner'"
                          " AND revoked_at IS NULL").fetchone()[0]
    if row["role"] == "owner" and owners <= 1:
        raise HTTPException(409, "this is the last owner — create another one first")

    def rev():
        conn.execute("UPDATE invite SET revoked_at = datetime('now','localtime') WHERE id=?",
                     (inv_id,))
        conn.commit()

    write_retry(rev)
    return {"ok": True}


@app.get("/api/next")
def api_next(proxy_user: str | None = Header(None, alias=AUTH_HEADER),
             metrikon_token: str | None = Cookie(None),
             name: str | None = Header(None, alias=NAME_HEADER)):
    """Hand out the hardest open card and lock it for the reviewer."""
    email = whoami(proxy_user, metrikon_token, name)
    conn = db()
    now = datetime.now(timezone.utc)

    def expire():
        conn.execute(
            f"UPDATE review_task SET state={RESTORE_STATE}, locked_by=NULL,"
            " locked_until=NULL WHERE state='locked' AND locked_until < ?",
            (now.isoformat(),))
        conn.commit()

    write_retry(expire)

    # If something is already locked for this reviewer, return THAT card
    # instead of claiming a new one. Otherwise switching to another tab and
    # back orphans a card for the whole lock period, and the queue "runs dry"
    # with dozens of cards still unreviewed.
    row = conn.execute(
        "SELECT * FROM review_task WHERE state='locked' AND locked_by=?"
        " ORDER BY leverage DESC, id ASC LIMIT 1", (email,)
    ).fetchone()
    if row is not None:
        return {"task": task_json(conn, row, email, resumed=True)}

    # Untouched cards first, then the ones set aside as "don't know" — but only
    # those THIS reviewer has not answered yet. Otherwise a set-aside card
    # reached nobody, although the whole point of "don't know" is that someone
    # else sees it.
    row = conn.execute(
        "SELECT * FROM review_task"
        " WHERE state IN ('open','skipped')"
        "   AND id NOT IN (SELECT task_id FROM review_decision WHERE reviewer=?)"
        " ORDER BY CASE state WHEN 'open' THEN 0 ELSE 1 END,"
        "          leverage DESC, id ASC LIMIT 1", (email,)
    ).fetchone()
    if row is None:
        # Empty can mean two different things that must not be confused:
        # either everything is reviewed, or the rest is taken by other people.
        busy = conn.execute(
            "SELECT COUNT(*) n, MIN(locked_until) soonest FROM review_task"
            " WHERE state='locked'").fetchone()
        mine_skipped = conn.execute(
            "SELECT COUNT(*) n FROM review_task t WHERE t.state='skipped'"
            " AND t.id IN (SELECT task_id FROM review_decision WHERE reviewer=?)",
            (email,)).fetchone()["n"]
        return {"task": None, "busy": busy["n"] or 0,
                "soonest": busy["soonest"], "mine_skipped": mine_skipped}
    until = (now + timedelta(minutes=LOCK_MINUTES)).isoformat()
    prev_state = row["state"]

    def claim():
        conn.execute(
            "UPDATE review_task SET state='locked', locked_by=?, locked_until=?"
            " WHERE id=? AND state=?", (email, until, row["id"], prev_state))
        conn.commit()

    write_retry(claim)
    return {"task": task_json(conn, row, email)}


@app.post("/api/decide")
async def api_decide(
    request: Request,
    proxy_user: str | None = Header(None, alias=AUTH_HEADER),
    metrikon_token: str | None = Cookie(None),
    name: str | None = Header(None, alias=NAME_HEADER),
):
    email = whoami(proxy_user, metrikon_token, name)
    body = await request.json()
    task_id = body.get("task_id")
    if task_id is None:
        raise HTTPException(400, "missing task_id")

    conn = db()
    row = conn.execute("SELECT * FROM review_task WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such card")

    unsure = 1 if body.get("unsure") else 0

    def save():
        conn.execute(
            "INSERT INTO review_decision (task_id, reviewer, verdict, unsure,"
            " note, decided_at) VALUES (?,?,?,?,?,strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
            (task_id, email, json.dumps(body.get("verdict"), ensure_ascii=False),
             unsure, (body.get("note") or "").strip() or None),
        )
        # "Don't know" does not close the card — it may reach someone who knows.
        conn.execute(
            "UPDATE review_task SET state=?, locked_by=NULL, locked_until=NULL"
            " WHERE id=?", ("skipped" if unsure else "done", task_id),
        )
        conn.commit()

    write_retry(save, attempts=6)
    if row["kind"] == "orientation" and not unsure:
        from ..segment import apply_orientation_decisions
        write_retry(lambda: apply_orientation_decisions(conn, flags_only=True))
    if row["kind"] == "surname-group" and not unsure:
        from ..identity import apply_surname_decisions
        write_retry(lambda: apply_surname_decisions(conn, task_id))
    if row["kind"] == "surname-check" and not unsure:
        from ..identity import apply_surname_check_decisions
        write_retry(lambda: apply_surname_check_decisions(conn, task_id))
    if row["kind"] == "dead-alive" and not unsure:
        from ..identity import apply_dead_alive_decisions
        write_retry(lambda: apply_dead_alive_decisions(conn, task_id))
    if row["kind"] == "doc-year" and not unsure:
        from ..docyear import apply_decisions as apply_doc_year
        write_retry(lambda: apply_doc_year(conn, task_id))
    if row["kind"] == "which-person" and not unsure:
        from ..identity import apply_which_person
        write_retry(lambda: apply_which_person(conn, task_id))
    if row["kind"] == "same-person" and not unsure:
        from ..identity import apply_merge_decisions
        write_retry(lambda: apply_merge_decisions(conn, task_id))
    if row["kind"] == "norm-check" and not unsure:
        from ..layers import apply_norm_decisions
        write_retry(lambda: apply_norm_decisions(conn, task_id))
    if row["kind"] == "fact-check" and not unsure:
        from ..facts import apply_check_decisions
        write_retry(lambda: apply_check_decisions(conn, task_id))
    if row["kind"] == "transcribe" and not unsure:
        # The human's text immediately becomes the primary one (htr/human.py).
        from ..htr.human import apply as apply_human
        write_retry(lambda: apply_human(conn, task_id))
    return {"ok": True}


@app.post("/api/release")
def api_release(proxy_user: str | None = Header(None, alias=AUTH_HEADER),
                metrikon_token: str | None = Cookie(None),
                name: str | None = Header(None, alias=NAME_HEADER)):
    """Release everything locked for this reviewer."""
    email = whoami(proxy_user, metrikon_token, name)
    conn = db()

    def rel():
        conn.execute(
            f"UPDATE review_task SET state={RESTORE_STATE}, locked_by=NULL,"
            " locked_until=NULL WHERE state='locked' AND locked_by=?", (email,))
        conn.commit()

    write_retry(rel)
    return {"ok": True}


@app.post("/api/back")
async def api_back(
    request: Request,
    proxy_user: str | None = Header(None, alias=AUTH_HEADER),
    metrikon_token: str | None = Cookie(None),
    name: str | None = Header(None, alias=NAME_HEADER),
):
    """Go back to a card this reviewer answered earlier.

    A wrong decision is not deleted: a new one is simply appended, and every
    apply step takes the latest decision on the card. The history stays
    complete and correcting stays simple.

    `before` is the decision id to step back from (so that one can go back
    several cards). Without it — to the latest decision.
    """
    email = whoami(proxy_user, metrikon_token, name)
    try:
        body = await request.json()
    except Exception:
        body = {}
    before = body.get("before") if isinstance(body, dict) else None
    conn = db()
    # Only the reviewer's latest decision on each card, otherwise stepping back
    # would visit the same card as many times as it was corrected.
    row = conn.execute(
        "SELECT t.* FROM review_decision d JOIN review_task t ON t.id = d.task_id"
        " WHERE d.reviewer = ?"
        "   AND d.id = (SELECT MAX(x.id) FROM review_decision x"
        "                WHERE x.task_id = d.task_id AND x.reviewer = d.reviewer)"
        "   AND (? IS NULL OR d.id < ?)"
        " ORDER BY d.id DESC LIMIT 1", (email, before, before)).fetchone()
    if row is None:
        return {"task": None, "nothing": True}

    now = datetime.now(timezone.utc)
    if (row["state"] == "locked" and row["locked_by"] != email
            and (row["locked_until"] or "") > now.isoformat()):
        raise HTTPException(409, f"{row['locked_by']} is looking at this card right now")

    until = (now + timedelta(minutes=LOCK_MINUTES)).isoformat()

    def reopen():
        # Release the current card so the reviewer does not hold two.
        conn.execute(
            f"UPDATE review_task SET state={RESTORE_STATE}, locked_by=NULL,"
            " locked_until=NULL WHERE state='locked' AND locked_by=? AND id<>?",
            (email, row["id"]))
        conn.execute(
            "UPDATE review_task SET state='locked', locked_by=?, locked_until=?"
            " WHERE id=?", (email, until, row["id"]))
        conn.commit()

    write_retry(reopen)
    return {"task": task_json(conn, row, email, resumed=True)}


CLASS_FILTERS = ("script", "hand_script", "language", "production", "doc_type")


@app.get("/api/classes")
def api_classes(request: Request, origin: str = "", q: str = "", limit: int = 800,
                proxy_user: str | None = Header(None, alias=AUTH_HEADER),
                metrikon_token: str | None = Cookie(None),
                name: str | None = Header(None, alias=NAME_HEADER)):
    """Labelled sheets with filters. Most labels are set automatically and never
    shown by the queue; the operator must be able to browse and correct them."""
    from .tasks import (HAND_CHOICES, LANG_CHOICES, PROD_CHOICES,
                        SCRIPT_CHOICES, TYPE_CHOICES)
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    where, args = [], []
    for col in CLASS_FILTERS:
        val = request.query_params.get(col)
        if not val:
            continue
        if col == "hand_script" and val == "none":
            where.append("f.hand_script IS NULL")
        else:
            where.append(f"f.{col} = ?")
            args.append(val)
    if origin == "human":
        where.append("f.origin = 'human'")
    elif origin == "auto":
        where.append("f.origin <> 'human'")
    if q.strip():
        where.append("(d.filename LIKE ? OR d.folder LIKE ?)")
        args += [f"%{q.strip()}%"] * 2
    w = (" WHERE " + " AND ".join(where)) if where else ""
    base = ("  FROM sheet_class_final f JOIN sheet s ON s.id = f.sheet_id"
            "  JOIN document d ON d.id = s.document_id")
    rows = conn.execute(
        "SELECT f.sheet_id, f.script, f.hand_script, f.language, f.production,"
        "       f.doc_type, f.confidence, f.origin, s.image_path, d.filename,"
        "       d.folder, d.year_hint" + base + w +
        " ORDER BY d.folder, d.filename, s.ordinal LIMIT ?", (*args, limit)).fetchall()
    total = conn.execute("SELECT COUNT(*)" + base + w, args).fetchone()[0]
    # Counts over the whole archive, so the filter shows how much of each there is.
    counts = {col: {(r[0] if r[0] is not None else "none"): r[1] for r in conn.execute(
        f"SELECT f.{col}, COUNT(*) FROM sheet_class_final f GROUP BY 1")}
        for col in CLASS_FILTERS}
    counts["origin"] = {r[0]: r[1] for r in conn.execute(
        "SELECT CASE origin WHEN 'human' THEN 'human' ELSE 'auto' END, COUNT(*)"
        " FROM sheet_class_final GROUP BY 1")}
    return {"total": total, "counts": counts,
            "labels": {"script": dict(SCRIPT_CHOICES), "hand_script": dict(HAND_CHOICES),
                       "language": dict(LANG_CHOICES), "production": dict(PROD_CHOICES),
                       "doc_type": dict(TYPE_CHOICES)},
            "sheets": [dict(r) for r in rows]}


@app.get("/api/class/{sheet_id:path}")
def api_class_get(sheet_id: str,
                  proxy_user: str | None = Header(None, alias=AUTH_HEADER),
                  metrikon_token: str | None = Cookie(None),
                  name: str | None = Header(None, alias=NAME_HEADER)):
    from .tasks import CLASS_SELECT, class_payload
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    row = conn.execute(CLASS_SELECT + " WHERE f.sheet_id = ?", (sheet_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "sheet is not labelled")
    history = [dict(r) for r in conn.execute(
        "SELECT d.reviewer, d.verdict, d.note, d.unsure, d.decided_at"
        "  FROM review_decision d JOIN review_task t ON t.id = d.task_id"
        " WHERE t.kind = 'classify' AND t.target = ? ORDER BY d.id DESC", (sheet_id,))]
    for h in history:
        try:
            h["verdict"] = json.loads(h["verdict"])
        except (TypeError, json.JSONDecodeError):
            pass
    return {"sheet_id": sheet_id, "origin": row["origin"],
            "payload": class_payload(row), "history": history}


@app.post("/api/class/{sheet_id:path}")
async def api_class_save(
    sheet_id: str, request: Request,
    proxy_user: str | None = Header(None, alias=AUTH_HEADER),
    metrikon_token: str | None = Cookie(None),
    name: str | None = Header(None, alias=NAME_HEADER),
):
    """Confirm or correct the class of a sheet outside the queue.

    The decision is written exactly as from the queue (a classify card plus a
    decision) and applied immediately, so the operator sees the result at once.
    """
    from ..apply import apply_class_decisions
    from .tasks import (CLASS_SELECT, HAND_CHOICES, LANG_CHOICES, PROD_CHOICES,
                        SCRIPT_CHOICES, TYPE_CHOICES, class_payload)
    email = whoami(proxy_user, metrikon_token, name)
    body = await request.json()
    verdict = body.get("verdict") or {}
    allowed = {"script": SCRIPT_CHOICES, "hand_script": HAND_CHOICES,
               "language": LANG_CHOICES, "production": PROD_CHOICES,
               "doc_type": TYPE_CHOICES}
    for col, choices in allowed.items():
        if verdict.get(col) not in {v for v, _ in choices}:
            raise HTTPException(400, f"invalid value for field {col}")
    conn = db()
    row = conn.execute(CLASS_SELECT + " WHERE f.sheet_id = ?", (sheet_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "sheet is not labelled")

    def save():
        conn.execute(
            "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage, state)"
            " VALUES ('classify', ?, ?, 0, 'done')",
            (sheet_id, json.dumps(class_payload(row), ensure_ascii=False)))
        task_id = conn.execute(
            "SELECT id FROM review_task WHERE kind='classify' AND target=?",
            (sheet_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO review_decision (task_id, reviewer, verdict, unsure, note,"
            " decided_at) VALUES (?,?,?,0,?,strftime('%Y-%m-%d %H:%M:%f','now','localtime'))",
            (task_id, email, json.dumps({c: verdict[c] for c in allowed},
                                        ensure_ascii=False),
             (body.get("note") or "").strip() or None))
        conn.execute("UPDATE review_task SET state='done', locked_by=NULL,"
                     " locked_until=NULL WHERE id=?", (task_id,))
        apply_class_decisions(conn, sheet_id)
        conn.commit()

    write_retry(save, attempts=6)
    return {"ok": True}


@app.get("/api/transcriptions")
def api_transcriptions(line_kind: str = "", state: str = "", q: str = "", limit: int = 200,
                       proxy_user: str | None = Header(None, alias=AUTH_HEADER),
                       metrikon_token: str | None = Cookie(None),
                       name: str | None = Header(None, alias=NAME_HEADER)):
    """Already transcribed lines with filters. The line class (line_kind) decides
    which HTR engine reads the line, so a mistake here spoils routing — the
    operator notices it while transcribing but cannot always fix it at once."""
    from ..htr.gt import LINE_KIND_LABELS
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    where = ["t.kind = 'transcribe'", "t.state IN ('done','skipped')"]
    args: list = []
    if state in ("done", "skipped"):
        where.append("t.state = ?")
        args.append(state)
    if line_kind:
        where.append("COALESCE(json_extract(d.verdict, '$.line_kind'),"
                     " json_extract(t.payload, '$.line_kind')) = ?")
        args.append(line_kind)
    if q.strip():
        where.append("(json_extract(t.payload, '$.document') LIKE ?"
                     " OR json_extract(t.payload, '$.folder') LIKE ?)")
        args += [f"%{q.strip()}%"] * 2
    w = " WHERE " + " AND ".join(where)
    base = ("  FROM review_task t"
            "  JOIN review_decision d ON d.id = ("
            "      SELECT x.id FROM review_decision x WHERE x.task_id = t.id"
            "      ORDER BY x.decided_at DESC, x.id DESC LIMIT 1)")
    rows = conn.execute(
        "SELECT t.target AS line_id, t.payload,"
        "       d.reviewer, d.verdict, d.unsure, d.decided_at" + base + w +
        " ORDER BY d.decided_at DESC LIMIT ?", (*args, limit)).fetchall()
    total = conn.execute("SELECT COUNT(*)" + base + w, args).fetchone()[0]
    counts = {(r[0] or "none"): r[1] for r in conn.execute(
        "SELECT COALESCE(json_extract(d.verdict, '$.line_kind'),"
        "                 json_extract(t.payload, '$.line_kind')), COUNT(*)" + base +
        " WHERE t.kind='transcribe' AND t.state IN ('done','skipped') GROUP BY 1")}
    items = []
    for r in rows:
        payload = json.loads(r["payload"])
        try:
            verdict = json.loads(r["verdict"])
        except (TypeError, json.JSONDecodeError):
            verdict = None
        verdict = verdict if isinstance(verdict, dict) else {}
        items.append({
            "line_id": r["line_id"], "image": payload["images"][0],
            "document": payload.get("document"), "folder": payload.get("folder"),
            "line_kind": verdict.get("line_kind") or payload.get("line_kind"),
            "text": verdict.get("text"), "reviewer": r["reviewer"],
            "unsure": bool(r["unsure"]), "decided_at": r["decided_at"],
        })
    return {"total": total, "counts": counts, "line_kinds": LINE_KIND_LABELS, "items": items}


@app.get("/api/transcription/{line_id:path}")
def api_transcription_get(line_id: str,
                          proxy_user: str | None = Header(None, alias=AUTH_HEADER),
                          metrikon_token: str | None = Cookie(None),
                          name: str | None = Header(None, alias=NAME_HEADER)):
    """One already reviewed transcription card with its history — for correcting
    outside the queue. The correction is saved through /api/decide, exactly as
    from the queue: a new decision is appended, the previous one is kept."""
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    row = conn.execute(
        "SELECT * FROM review_task WHERE kind='transcribe' AND target=?", (line_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such line")
    history = [dict(r) for r in conn.execute(
        "SELECT reviewer, verdict, unsure, note, decided_at FROM review_decision"
        " WHERE task_id=? ORDER BY id DESC", (row["id"],))]
    if not history:
        raise HTTPException(404, "the line has not been reviewed yet")
    for h in history:
        try:
            h["verdict"] = json.loads(h["verdict"])
        except (TypeError, json.JSONDecodeError):
            pass
    latest = history[0]
    task = {"id": row["id"], "kind": row["kind"], "target": row["target"],
            "leverage": row["leverage"], "payload": json.loads(row["payload"]),
            "previous": {"verdict": latest["verdict"], "unsure": bool(latest["unsure"]),
                         "note": latest["note"], "decided_at": latest["decided_at"]}}
    return {"task": task, "history": history}


IMAGE_DIRS = ("pages", "sheets", "matches", "guide", "seg", "lines")


@app.get("/api/image/{path:path}")
def api_image(path: str, metrikon_token: str | None = Cookie(None),
              proxy_user: str | None = Header(None, alias=AUTH_HEADER)):
    """Serve a page image. Only from the image store, only .png / .jpg."""
    if not cookie_ok(metrikon_token, proxy_user):
        raise HTTPException(401, "a token is required")
    target = (DATA / path).resolve()
    allowed = [(DATA / d).resolve() for d in IMAGE_DIRS]
    inside = any(str(target).startswith(str(root) + os.sep) for root in allowed)
    if not inside or target.suffix not in (".png", ".jpg"):
        raise HTTPException(403, "outside the image store")
    if not target.exists():
        raise HTTPException(404, "no such file")
    return FileResponse(target, media_type="image/png" if target.suffix == ".png" else "image/jpeg")


@app.get("/api/thumb/{path:path}")
def api_thumb(path: str, w: int = 420, metrikon_token: str | None = Cookie(None),
              proxy_user: str | None = Header(None, alias=AUTH_HEADER)):
    """Thumbnail with an on-disk cache.

    Full-size stitched sheets weigh several MB each, so a gallery of a hundred
    tiles would pull hundreds of MB — unusable from a phone. We serve a
    420 px JPEG instead.
    """
    if not cookie_ok(metrikon_token, proxy_user):
        raise HTTPException(401, "a token is required")
    src = (DATA / path).resolve()
    allowed = [(DATA / d).resolve() for d in IMAGE_DIRS]
    if not any(str(src).startswith(str(r) + os.sep) for r in allowed):
        raise HTTPException(403, "outside the image store")
    if not src.exists():
        raise HTTPException(404, "no such file")

    w = max(120, min(w, 1200))
    cache = DATA / "thumbs" / f"{w}" / (path.replace("/", "__") + ".jpg")
    # The original may have changed under the same path (a redrawn block
    # context) — then the thumbnail is stale.
    if not cache.exists() or cache.stat().st_mtime < src.stat().st_mtime:
        img = cv2.imread(str(src), cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(415, "not an image")
        scale = w / img.shape[1]
        if scale < 1.0:
            img = cv2.resize(img, None, fx=scale, fy=scale,
                             interpolation=cv2.INTER_AREA)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(cache), img, [cv2.IMWRITE_JPEG_QUALITY, 78])
    return FileResponse(cache, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=604800"})


@app.post("/api/pair")
async def api_pair(
    request: Request,
    proxy_user: str | None = Header(None, alias=AUTH_HEADER),
    metrikon_token: str | None = Cookie(None),
    name: str | None = Header(None, alias=NAME_HEADER),
):
    """The operator manually joins sheets that detection missed."""
    from ..apply import pair_sheets

    email = whoami(proxy_user, metrikon_token, name)
    body = await request.json()
    ids = body.get("sheet_ids") or []
    if not isinstance(ids, list) or len(ids) < 2:
        raise HTTPException(400, "at least two sheets are required")
    conn = db()
    res = write_retry(lambda: pair_sheets(conn, ids, email,
                                          (body.get("note") or "").strip() or None))
    if not res.get("ok"):
        raise HTTPException(422, res.get("error", "failed"))
    return res


@app.get("/api/progress")
def api_progress(metrikon_token: str | None = Cookie(None),
                 proxy_user: str | None = Header(None, alias=AUTH_HEADER)):
    if not cookie_ok(metrikon_token, proxy_user):
        raise HTTPException(401, "a link is required")
    conn = db()
    rows = conn.execute(
        "SELECT kind, state, COUNT(*) n FROM review_task GROUP BY kind, state"
    ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        out.setdefault(r["kind"], {})[r["state"]] = r["n"]
    return JSONResponse(out)


@app.get("/api/sheets")
def api_sheets(state: str = "confirmed", limit: int = 500,
               proxy_user: str | None = Header(None, alias=AUTH_HEADER),
               metrikon_token: str | None = Cookie(None),
               name: str | None = Header(None, alias=NAME_HEADER)):
    """List of sheets for browsing. The operator must see what came out even
    when the pipeline asks nothing — not only work through the queue."""
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    # State groups: the operator thinks not in table states but in terms of
    # whose decision it is — the machine's or their own.
    groups = {
        "stitched": ("confirmed", "manual", "manual-stacked"),
        "auto": ("confirmed",),
        "manual": ("manual", "manual-stacked"),
        "single": ("single",),
        "proposed": ("proposed",),
    }
    if state == "all":
        where, args = "", ()
    else:
        wanted = groups.get(state, (state,))
        where = f"WHERE s.stitch_state IN ({','.join('?' * len(wanted))})"
        args = wanted
    rows = conn.execute(
        "SELECT s.id, s.image_path, s.stitch_state, s.ordinal,"
        "       d.filename, d.folder, d.year_hint,"
        "       (SELECT COUNT(*) FROM sheet_pass p WHERE p.sheet_id = s.id) AS n_passes"
        f"  FROM sheet s JOIN document d ON d.id = s.document_id {where}"
        " ORDER BY d.folder, d.filename, s.ordinal LIMIT ?", (*args, limit)
    ).fetchall()
    raw = {r["stitch_state"]: r["n"] for r in conn.execute(
        "SELECT stitch_state, COUNT(*) n FROM sheet GROUP BY stitch_state")}
    counts = dict(raw)
    counts["auto"] = raw.get("confirmed", 0)
    counts["manual"] = raw.get("manual", 0) + raw.get("manual-stacked", 0)
    counts["stitched"] = counts["auto"] + counts["manual"]
    counts["all"] = sum(raw.values())
    return {"counts": counts, "sheets": [dict(r) for r in rows]}


@app.post("/api/sheet/{sheet_id:path}/flag")
async def api_sheet_flag(
    sheet_id: str, request: Request,
    proxy_user: str | None = Header(None, alias=AUTH_HEADER),
    metrikon_token: str | None = Cookie(None),
    name: str | None = Header(None, alias=NAME_HEADER),
):
    """The operator spotted a broken stitch while browsing — open a review card
    instead of losing the observation."""
    email = whoami(proxy_user, metrikon_token, name)
    body = await request.json()
    conn = db()
    row = conn.execute(
        "SELECT s.id, s.image_path, d.filename, d.folder FROM sheet s"
        " JOIN document d ON d.id = s.document_id WHERE s.id = ?", (sheet_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "no such sheet")

    payload = {
        "question": "An operator flagged this stitch as broken. What should be done with it?",
        "document": row["filename"], "folder": row["folder"],
        "images": [row["image_path"]],
        "metrics": {"flagged by": email.split("@")[0]},
        "hint": (body.get("note") or "").strip() or "no comment",
        "options": [
            {"value": "redo", "label": "Split it back into separate passes"},
            {"value": "keep", "label": "Actually fine, keep it"},
        ],
    }
    conn.execute(
        "INSERT OR IGNORE INTO review_task (kind, target, payload, leverage)"
        " VALUES ('stitch-bad', ?, ?, ?)",
        (sheet_id, json.dumps(payload, ensure_ascii=False), 200.0),
    )
    conn.execute(
        "UPDATE sheet SET stitch_state='proposed' WHERE id=? AND stitch_state='confirmed'",
        (sheet_id,),
    )
    conn.commit()
    return {"ok": True}


# ---- Archive: search and browsing (metrikon/search.py) ----

@app.get("/api/search")
def api_search(q: str = "", proxy_user: str | None = Header(None, alias=AUTH_HEADER),
               metrikon_token: str | None = Cookie(None),
               name: str | None = Header(None, alias=NAME_HEADER)):
    from .. import search
    whoami(proxy_user, metrikon_token, name)
    conn = db()
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'archive_fts'").fetchone():
        raise HTTPException(503, "the search index has not been built yet (metrikon search-index)")
    return search.search(conn, q[:200])


@app.get("/api/doc/{sheet_id:path}")
def api_doc(sheet_id: str, proxy_user: str | None = Header(None, alias=AUTH_HEADER),
            metrikon_token: str | None = Cookie(None),
            name: str | None = Header(None, alias=NAME_HEADER)):
    from .. import search
    whoami(proxy_user, metrikon_token, name)
    d = search.document(db(), sheet_id)
    if not d:
        raise HTTPException(404, "no such sheet")
    return d


@app.get("/api/person/{person_id}")
def api_person(person_id: int, proxy_user: str | None = Header(None, alias=AUTH_HEADER),
               metrikon_token: str | None = Cookie(None),
               name: str | None = Header(None, alias=NAME_HEADER)):
    from .. import search
    whoami(proxy_user, metrikon_token, name)
    d = search.person(db(), person_id)
    if not d:
        raise HTTPException(404, "no such person")
    return d


# ---- Questions to the archive: an answer with citations (metrikon/rag.py) ----

class AskBody(BaseModel):
    q: str


def _quota_exhausted(exc: Exception) -> bool:
    """rag.ask signals its daily question cap with a RuntimeError whose message
    names the limit; every other RuntimeError is an upstream failure."""
    msg = str(exc).lower()
    return any(w in msg for w in ("limit", "exhausted", "quota"))


@app.post("/api/ask")
def api_ask(body: AskBody,
            proxy_user: str | None = Header(None, alias=AUTH_HEADER),
            metrikon_token: str | None = Cookie(None),
            name: str | None = Header(None, alias=NAME_HEADER)):
    # A synchronous function: FastAPI runs it in a thread pool, so waiting
    # several seconds for the model does not stall the rest of the site.
    from .. import rag
    who = whoami(proxy_user, metrikon_token, name)
    if not has_token(metrikon_token, proxy_user):
        raise HTTPException(403, "The archive chat is only available via a personal link")
    conn = db()
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'rag_chunk'").fetchone():
        raise HTTPException(503, "the chat index has not been built yet (metrikon search-index)")
    try:
        return rag.ask(conn, body.q, who=who)
    except RuntimeError as exc:
        raise HTTPException(429 if _quota_exhausted(exc) else 502, str(exc))
