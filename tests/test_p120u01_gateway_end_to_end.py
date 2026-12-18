"""P120-u01 F3 end to end: the HA tool's real call to the gateway (executor_ha._apply_full, the service token and the
context headers it sends) → the gateway app (in process, ASGI) → the one decision → HA (a recorder; HA is never called).

An admin at home gets through; a stranger does not, whatever the tool path does before it. Red until the callers send
`access.headers()` (s08's commit) — without them every call reaches the gateway as the strictest context.
"""

import asyncio

import httpx
import pytest

import kaare_ha_gateway as gw
from kaare_core import access, service_auth
from kaare_core.tools import executor_ha
from kaare_core.users import store


@pytest.fixture
def wired(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    store.init_db()
    store.create_user(username="anna", display_name="Anna", role="admin", pin="482915", must_change_pin=False)
    monkeypatch.setattr(service_auth, "_TOKEN_PATH", tmp_path / "service_token.env")
    monkeypatch.setattr(service_auth, "_cache", {"mtime": None, "token": ""})
    service_auth.ensure_service_token()
    monkeypatch.setattr(gw, "ALLOWED_ACTIONS", {"turn_on", "turn_off"})
    monkeypatch.setattr(gw, "OFFERED_ACTIONS", {"turn_on", "turn_off"})
    monkeypatch.setattr(gw, "post_ha_log", lambda *_a, **_k: None)
    calls: list[dict] = []

    def _record(payload):
        calls.append(payload)
        return {"status": "ok", "outcome": "confirmed"}

    monkeypatch.setattr(gw, "execute_ha_command", _record)
    real_client = httpx.AsyncClient

    def _to_gateway(*a, **kw):  # the tool's own client, pointed at the gateway app in process
        kw["transport"] = httpx.ASGITransport(app=gw.app)
        return real_client(*a, **kw)

    monkeypatch.setattr(executor_ha.httpx, "AsyncClient", _to_gateway)
    monkeypatch.setattr(executor_ha, "HA_GATEWAY_URL", "http://kaare-ha-gateway:8002")
    return calls


def _as(user_id: str, rid: str):
    async def run():
        tok = access.enter(access.make(rid=rid, user_id=user_id, network="local", source="user"))
        try:
            return await executor_ha._apply_full("light.kitchen", "turn_on", {})
        finally:
            access.leave(tok)

    return asyncio.run(run())


def test_an_admin_at_home_gets_through_the_tool_and_the_gateway(wired):
    done, outcome, _ = _as("anna", "rid-e2e-1")
    assert done, outcome
    assert [c["request_id"] for c in wired] == ["rid-e2e-1"]  # the turn's RID reached HA


def test_a_stranger_is_stopped_at_the_gateway(wired):
    done, outcome, _ = _as("unknown_user", "rid-e2e-2")
    assert not done and outcome == "refused"
    assert wired == []
