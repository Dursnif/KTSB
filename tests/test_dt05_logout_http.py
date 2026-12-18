"""N54 / DT05 (behaviour through the app, R-TEST-53): after «Log out» the same token must be refused. In v1.11.1 logout
only dropped the in-RAM key and the copied token kept working (200) until it expired; with the fix it gives 401.

Uses only what both versions have: `create_token`, POST /api/auth/logout and GET /api/ping on the users router, mounted on a
bare FastAPI app. users.db is in tmp_path; no live state."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import kaare_core.users.auth as auth
from kaare_core.routers import router_users
from kaare_core.users import store as ustore


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(ustore, "DB_PATH", tmp_path / "users" / "users.db")
    monkeypatch.setattr(auth, "touch_last_seen", lambda _u: None)
    ustore.init_db()
    if hasattr(auth, "reload_revoked"):  # the deny list (fix) — read from the tmp users folder
        auth.reload_revoked(force=True)
    app = FastAPI()
    app.include_router(router_users.router)
    yield TestClient(app)
    if hasattr(auth, "reload_revoked"):
        auth.reload_revoked(force=True)


def test_the_same_token_is_refused_after_logout(client):
    tok = auth.create_token("user_a", "adult")
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/ping", headers=h).status_code == 200
    assert client.post("/api/auth/logout", headers=h).status_code == 200
    assert client.get("/api/ping", headers=h).status_code == 401


def test_another_login_of_the_same_user_keeps_working(client):
    mine, other = auth.create_token("user_a", "adult"), auth.create_token("user_a", "adult")
    assert client.post("/api/auth/logout", headers={"Authorization": f"Bearer {mine}"}).status_code == 200
    assert client.get("/api/ping", headers={"Authorization": f"Bearer {other}"}).status_code == 200
