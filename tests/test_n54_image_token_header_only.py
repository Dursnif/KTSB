"""N54 fix (P166-s01 finding 2026-12-01): a user's login token must never be in a URL. The chat put it in
`<img src="/api/image/<id>?token=…">`, so uvicorn's access log wrote working tokens to the journal (119 lines in one day)
and the browser kept them in its history. The three picture routes — /api/image, /api/card, /api/frigate_snapshot —
accept the login only in the Authorization header; the chat loads pictures by header fetch → object URL, like CardFrame."""

import inspect
import re
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from kaare_core.routers import router_media
from kaare_core.users import auth

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "frontend" / "src" / "pages" / "user" / "Home.tsx"
GOOD = "good.jwt.value"


@pytest.fixture
def client(monkeypatch):
    def fake_decode(raw):
        if raw != GOOD:
            raise auth.HTTPException(status_code=401, detail="bad token")
        return {"sub": "someone", "role": "user"}

    monkeypatch.setattr(auth, "decode_token", fake_decode)
    monkeypatch.setattr(auth, "touch_last_seen", lambda _u: None)
    app = FastAPI()

    @app.get("/pic")
    def pic(u=Depends(auth.require_image_auth)):
        return {"sub": u["sub"]}

    return TestClient(app)


def test_token_in_the_query_string_is_refused(client):
    r = client.get("/pic", params={"token": GOOD})
    assert r.status_code == 401


def test_token_in_the_header_still_works(client):
    r = client.get("/pic", headers={"Authorization": f"Bearer {GOOD}"})
    assert r.status_code == 200 and r.json() == {"sub": "someone"}


def test_no_login_at_all_is_refused(client):
    assert client.get("/pic").status_code == 401


def test_all_three_picture_routes_use_the_header_only_lock():
    routes = {r.path: r for r in router_media.router.routes if hasattr(r, "path")}
    for path in ("/api/image/{image_id}", "/api/card/{card_id}", "/api/frigate_snapshot/{event_id:path}"):
        params = inspect.signature(routes[path].endpoint).parameters
        locks = [p.default.dependency for p in params.values() if hasattr(p.default, "dependency")]
        assert auth.require_image_auth in locks, path
    assert list(inspect.signature(auth.require_image_auth).parameters) == ["authorization"]  # no query token


def test_the_chat_puts_no_token_in_a_picture_url():
    src = HOME.read_text(encoding="utf-8")
    assert not re.search(r"[?&]token=", src), "Home.tsx still builds a URL with ?token="
    assert "createObjectURL" in src  # pictures are loaded by header fetch → object URL
