"""DT05 (owner decision 2026-12-18): the admin routes GET /api/memory/recent and GET /api/memory/search are removed — they
returned other people's raw conversations (R-PERSON-02/12) and nothing in the GUI or the code read them. The memory page's
own routes (stats, compress, compress status) stay and still answer.

Through the app (TestClient, R-TEST-53): the router mounted on a bare FastAPI app, the admin lock overridden, the memory
store faked — no live database is opened and no night job is started (compress is asked while one is «running»)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import kaare_core.routers.router_memory as rm


class _FakeLtm:
    def get_stats(self):
        return {"interactions": 3, "episodes": 1}

    def get_recent(self, limit=20):  # would leak raw conversations — must never be reachable over HTTP
        raise AssertionError("get_recent reached over HTTP")

    def search_interactions(self, q, limit=8):
        raise AssertionError("search_interactions reached over HTTP")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(rm, "get_ltm", lambda: _FakeLtm())
    monkeypatch.setattr(rm, "_last_episode_ts", lambda: "2026-12-18T00:00:00")
    monkeypatch.setitem(rm._NIGHTJOB_STATUS, "running", True)  # compress must not start a process here
    app = FastAPI()
    app.include_router(rm.router)
    app.dependency_overrides[rm._require_admin] = lambda: {"sub": "admin", "role": "admin"}
    return TestClient(app)


@pytest.mark.parametrize("path", ["/api/memory/recent", "/api/memory/search?q=x"])
def test_the_raw_conversation_routes_are_gone(client, path):
    assert client.get(path).status_code == 404


def test_the_memory_page_routes_still_answer(client):
    r = client.get("/api/memory/stats")
    assert r.status_code == 200 and r.json() == {"ok": True, "interactions": 3, "episodes": 1}
    r = client.post("/api/memory/compress")
    assert r.status_code == 200 and r.json() == {"status": "already_running"}
    r = client.get("/api/memory/compress/status")
    assert r.status_code == 200 and r.json()["last_episode_ts"] == "2026-12-18T00:00:00"


def test_the_functions_are_gone_from_the_module():
    assert not hasattr(rm, "api_memory_recent") and not hasattr(rm, "api_memory_search")
