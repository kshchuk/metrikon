"""Authentication modes: personal invitations, trusted proxy header, dev user.

Runs on a throw-away database with fictitious people and a generated image;
never touches the working one. Works under pytest and as a plain script.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

_TMP = Path(tempfile.mkdtemp(prefix="metrikon-test-invite-"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["METRIKON_DB"] = str(_TMP / "default.db")
os.environ["METRIKON_DATA"] = str(_TMP / "data")
os.environ.setdefault("METRIKON_CONFIG", str(_TMP / "metrikon.toml"))   # no user config
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from metrikon import db  # noqa: E402
from metrikon.review import app as review  # noqa: E402

IMPOSTOR = {review.NAME_HEADER: quote("Impostor")}


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    """One sheet with an image and one open card; returns (conn, image path)."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "archive.db")
    monkeypatch.delenv("METRIKON_DEV_USER", raising=False)
    conn = db.init()
    doc = f"example-{uuid.uuid4().hex[:8]}"
    img = f"sheets/{doc}__000.png"
    (review.DATA / "sheets").mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(review.DATA / img), np.full((300, 200, 3), 230, np.uint8))
    conn.execute("INSERT INTO document (id, folder, filename, zip_member, n_pdf_pages,"
                 " sha256, bytes) VALUES (?, 'Example parish', 'births.pdf', 'births.pdf',"
                 " 1, ?, 1)", (doc, "0" * 64))
    conn.execute("INSERT INTO sheet (id, document_id, ordinal, image_path) VALUES (?,?,0,?)",
                 (f"{doc}/000", doc, img))
    conn.execute("INSERT INTO review_task (kind, target, payload, leverage)"
                 " VALUES ('stitch', ?, ?, 1.0)",
                 (f"{doc}/000|{doc}/001", json.dumps({"question": "One sheet?", "images": [img]})))
    conn.commit()
    return conn, img


def test_invite_mode(archive, monkeypatch):
    monkeypatch.setattr(review, "AUTH_MODE", "invite")
    c, img = archive
    cookie = review.COOKIE

    anon = TestClient(review.app)
    assert anon.get("/api/me").status_code == 401
    assert anon.get("/api/progress").status_code == 401
    r = anon.get("/?t=nonsense", follow_redirects=False)
    assert cookie not in r.headers.get("set-cookie", ""), "a made-up token sets no cookie"
    assert anon.get("/api/thumb/" + img).status_code == 401

    _, owner_tok = review.create_invite(c, "Archive Owner", "owner", "test")
    own = TestClient(review.app)
    r = own.get("/?t=" + owner_tok, follow_redirects=False)
    assert (r.status_code, cookie in r.headers.get("set-cookie", "")) == (303, True)
    own.cookies.set(cookie, owner_tok)
    me = own.get("/api/me", headers=IMPOSTOR).json()
    assert (me["email"], me["role"], me["mode"]) == ("Archive Owner", "owner", "invite"), \
        "the name comes from the invitation, not from the header"

    r = own.post("/api/invites", json={"name": "Anna Kowalska", "role": "reviewer"})
    assert r.status_code == 200
    rev_tok, rev_id = r.json()["token"], r.json()["id"]
    assert c.execute("SELECT COUNT(*) FROM invite WHERE token_hash = ?",
                     (rev_tok,)).fetchone()[0] == 0, "no plain-text token in the database"
    assert c.execute("SELECT COUNT(*) FROM invite WHERE token_hash = ?",
                     (review.token_hash(rev_tok),)).fetchone()[0] == 1
    assert "token" not in str(own.get("/api/invites").json()), "the list carries no tokens"

    rv = TestClient(review.app)
    rv.cookies.set(cookie, rev_tok)
    assert rv.get("/api/me").json()["email"] == "Anna Kowalska"
    assert rv.get("/api/invites").status_code == 403, "a reviewer does not see Access"
    assert rv.post("/api/invites", json={"name": "x"}).status_code == 403
    assert rv.get("/api/compute").status_code == 403
    assert rv.get("/api/thumb/" + img).status_code == 200

    # Decisions are signed with the name from the invitation.
    t = rv.get("/api/next", headers=IMPOSTOR).json()["task"]
    rv.post("/api/decide", headers=IMPOSTOR, json={"task_id": t["id"], "verdict": "different"})
    assert c.execute("SELECT reviewer FROM review_decision ORDER BY id DESC LIMIT 1"
                     ).fetchone()[0] == "Anna Kowalska"

    assert own.post(f"/api/invites/{rev_id}/revoke").status_code == 200
    assert rv.get("/api/me").status_code == 401, "revoked access stops at once"
    assert rv.get("/api/thumb/" + img).status_code == 401, "also for images"
    owner_id = c.execute("SELECT id FROM invite WHERE role='owner'").fetchone()[0]
    assert own.post(f"/api/invites/{owner_id}/revoke").status_code == 409, \
        "the last owner cannot be revoked"


def test_header_mode(archive, monkeypatch):
    """Identity from the authenticating proxy; the self-chosen name is ignored."""
    monkeypatch.setattr(review, "AUTH_MODE", "header")
    _, img = archive
    cl = TestClient(review.app)
    who = {review.AUTH_HEADER: "archivist@example.org"}

    assert cl.get("/api/me", headers=IMPOSTOR).status_code == 401
    assert cl.get("/api/thumb/" + img).status_code == 401
    me = cl.get("/api/me", headers={**who, **IMPOSTOR}).json()
    assert (me["email"], me["mode"], me["can_ask"]) == ("archivist@example.org", "header", True)
    assert cl.get("/api/thumb/" + img, headers=who).status_code == 200
    assert cl.get("/api/invites", headers=who).status_code == 403


def test_dev_and_lan_token_modes(archive, monkeypatch):
    _, img = archive
    cl = TestClient(review.app)

    monkeypatch.setattr(review, "AUTH_MODE", "dev")
    assert cl.get("/api/me").status_code == 401, "dev mode needs a dev user"
    monkeypatch.setenv("METRIKON_DEV_USER", "developer")
    assert cl.get("/api/me", headers=IMPOSTOR).json()["email"] == "developer"

    monkeypatch.setattr(review, "AUTH_MODE", "lan")
    monkeypatch.setattr(review, "LAN_TOKEN", "shared-test-token")
    assert cl.get("/api/me").status_code == 401
    assert cl.get("/api/thumb/" + img).status_code == 401
    r = cl.get("/?t=shared-test-token", follow_redirects=False)
    assert (r.status_code, review.COOKIE in r.headers.get("set-cookie", "")) == (303, True)
    cl.cookies.set(review.COOKIE, "shared-test-token")
    me = cl.get("/api/me", headers={review.NAME_HEADER: quote("Jan Nowak")}).json()
    assert (me["email"], me["can_ask"]) == ("Jan Nowak", True)
    assert cl.get("/api/thumb/" + img).status_code == 200


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
