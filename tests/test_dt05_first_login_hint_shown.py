"""P120-u01 E7 (s06 round 9): the login page explains the one-time code ONLY while the first admin still has to choose a
PIN — never otherwise (thread 9: no text that is not true). A public route says just that (`pending`), nothing more; the
hint tells where to look in plain words: the window/terminal KTSB was started in (or `docker compose logs kaare-api`).
users.db in tmp_path; the route through the app."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core.routers import router_users
from kaare_core.users import store

FE = Path(__file__).resolve().parent.parent / "frontend" / "src"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users" / "users.db")
    store.init_db()
    app = FastAPI()
    app.include_router(router_users.router)
    return TestClient(app)


def test_pending_while_the_first_admin_has_not_chosen_a_pin(client):
    assert client.get("/api/auth/first_login").json() == {"pending": True}
    store.update_pin("admin", "582913")
    assert client.get("/api/auth/first_login").json() == {"pending": False}


def test_the_login_page_shows_the_hint_only_while_pending():
    src = (FE / "pages" / "Login.tsx").read_text(encoding="utf-8")
    assert "firstLoginPending && " in src and "login.first_login_hint" in src


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_hint_says_where_to_look(lang):
    hint = json.loads((FE / "locales" / f"{lang}.json").read_text(encoding="utf-8"))["login"]["first_login_hint"]
    assert "docker compose logs kaare-api" in hint
    assert "KTSB-logg" not in hint and "KTSB's log" not in hint and "KTSB-Protokoll" not in hint
