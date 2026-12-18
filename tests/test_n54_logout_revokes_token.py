"""N54 (T36 §D «JWT on logout», owner decision 2026-12-01): logging out must end the token, not only the RAM key.

Before: `end_session()` revoked the in-RAM private key, but the JWT stayed valid until it expired (up to
`token_expiry_hours`), so a copied token kept working after «Logg ut». Now every token has a `jti`; logout puts it on a
small deny list that every token check reads (one place: `decode_token`), bounded by the token's own expiry and kept in
a file next to users.db so an API restart does not forget it. Tokens issued before this change (no `jti`) are denied by
user + issue time. No live state: users.db and the deny-list file are in tmp_path."""

import asyncio
import time

import jwt
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import kaare_core.users.auth as auth
from kaare_core.routers import router_users
from kaare_core.users import store as ustore


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users" / "users.db")
    monkeypatch.setattr(auth, "touch_last_seen", lambda _u: None)
    ustore.init_db()
    auth.reload_revoked(force=True)
    yield tmp_path
    auth.reload_revoked(force=True)


def _ok(token):
    return auth.decode_token(token)["sub"]


def _denied(token):
    with pytest.raises(HTTPException) as e:
        auth.decode_token(token)
    return e.value.status_code == 401


def test_new_tokens_carry_a_jti(home):
    a, b = auth.create_token("user_a", "adult"), auth.create_token("user_a", "adult")
    ja = jwt.decode(a, options={"verify_signature": False})["jti"]
    jb = jwt.decode(b, options={"verify_signature": False})["jti"]
    assert ja and jb and ja != jb


def test_logout_ends_this_token_only(home):
    mine, other_device, someone_else = (auth.create_token("user_a", "adult"), auth.create_token("user_a", "adult"),
                                        auth.create_token("user_b", "adult"))
    asyncio.run(auth.end_session("user_a", auth.decode_token(mine)))
    assert _denied(mine)
    assert _ok(other_device) == "user_a"  # another device's login is its own session
    assert _ok(someone_else) == "user_b"


def test_the_deny_list_survives_a_restart(home):
    tok = auth.create_token("user_a", "adult")
    asyncio.run(auth.end_session("user_a", auth.decode_token(tok)))
    auth._REVOKED.clear()  # what a fresh process starts with
    auth.reload_revoked(force=True)
    assert _denied(tok)


def test_old_token_without_jti_is_denied_by_user_and_issue_time(home):
    now = int(time.time())
    old = jwt.encode({"sub": "user_a", "role": "adult", "iat": now, "exp": now + 3600}, auth._SECRET,
                     algorithm=auth.ALGORITHM)
    asyncio.run(auth.end_session("user_a", auth.decode_token(old)))
    assert _denied(old)


def test_expired_entries_are_dropped_from_the_file(home):
    now = int(time.time())
    auth.revoke_token({"sub": "user_a", "jti": "gone", "iat": now - 7200, "exp": now - 3600})
    auth.revoke_token({"sub": "user_a", "jti": "live", "iat": now, "exp": now + 3600})
    auth._REVOKED.clear()
    auth.reload_revoked(force=True)
    assert set(auth._REVOKED) == {"live"}


def test_logout_route_ends_the_token(home):
    app = FastAPI()
    app.include_router(router_users.router)
    c = TestClient(app)
    tok = auth.create_token("user_a", "adult")
    hdr = {"Authorization": f"Bearer {tok}"}
    assert c.post("/api/auth/logout", headers=hdr).status_code == 200
    assert c.post("/api/auth/logout", headers=hdr).status_code == 401
