"""P120-u01 F3 (E5) — the HA gateway is the second wall for HA writing.

The three write routes (ha_apply / exec_intent / nl_apply) must run the same decision as the gate in execute_tool, on
the caller's context (user, role, network, RID). The context is trusted ONLY together with a valid service token;
without token → 401; without context → the strictest context (stranger, external), which may not write to HA.
Through the app's own routes (R-TEST-53); HA is never called — `execute_ha_command` is replaced by a recorder.

F0: written red before the gate exists. The context goes on the wire as the X-KTSB-* headers that
`kaare_core.access.headers()` writes and `access.from_headers()` reads (s08's module); the test sends them literally, as any
caller would, so it runs the same on the code before the gate. Role and VPN level are never taken from the wire — the gate
reads them from the user store (a forged role header changes nothing).
"""

import pytest
from fastapi.testclient import TestClient

import kaare_ha_gateway as gw
from kaare_core import service_auth
from kaare_core.users import store


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    store.init_db()
    store.create_user(username="anna", display_name="Anna", role="admin", pin="482915", must_change_pin=False)
    monkeypatch.setattr(service_auth, "_TOKEN_PATH", tmp_path / "service_token.env")
    monkeypatch.setattr(service_auth, "_cache", {"mtime": None, "token": ""})
    service_auth.ensure_service_token()
    acts = {"turn_on", "turn_off", "open", "close", "set_temperature", "get_state"}
    monkeypatch.setattr(gw, "ALLOWED_ACTIONS", acts)
    monkeypatch.setattr(gw, "OFFERED_ACTIONS", acts)
    monkeypatch.setattr(gw, "post_ha_log", lambda *_a, **_k: None)
    monkeypatch.setattr(
        gw, "parse_prompt", lambda _p: {"action": "turn_on", "entity_id": "light.kitchen", "params": {}}
    )
    calls: list[dict] = []

    def _record(payload):
        calls.append(payload)
        return {"status": "ok", "outcome": "done"}

    monkeypatch.setattr(gw, "execute_ha_command", _record)
    return TestClient(gw.app), calls


def _service():
    return {service_auth.SERVICE_HEADER: service_auth.get_service_token()}


def _ctx_headers(*, rid, user_id, network="local", source="voice", **extra):
    h = {"X-KTSB-RID": rid, "X-KTSB-User": user_id, "X-KTSB-Network": network, "X-KTSB-Node-Locked": "0",
         "X-KTSB-Source": source, "X-KTSB-Origin": "house"}
    h.update(extra)
    return h


ADMIN_HOME = {"rid": "rid-t-1", "user_id": "anna"}
STRANGER = {"rid": "rid-t-2", "user_id": "unknown_user"}

ROUTES = [
    ("/api/ha_apply", {"action": "turn_on", "entity_id": "light.kitchen"}),
    ("/api/nl_apply", {"prompt": "skru på lyset på kjøkkenet"}),
    ("/api/exec_intent", {"prompt": "skru på lyset på kjøkkenet", "slots": {"entity_id": "light.kitchen",
                                                                          "action": "turn_on"}}),
]


@pytest.mark.parametrize("path,body", ROUTES)
def test_a_forged_context_without_the_service_token_never_reaches_ha(gateway, path, body):
    """Anyone who reaches port 8002 can send «admin, local» — without the token the header counts for nothing."""
    client, calls = gateway
    r = client.post(path, json=body, headers=_ctx_headers(**ADMIN_HOME))
    assert r.status_code == 401
    r = client.post(path, json=body, headers={**_ctx_headers(**ADMIN_HOME),
                                               service_auth.SERVICE_HEADER: "wrong-token"})
    assert r.status_code == 401
    assert calls == []


@pytest.mark.parametrize("path,body", ROUTES)
def test_a_service_call_without_context_gets_the_strictest_level(gateway, path, body):
    """Token but no context = stranger/external: no HA write (E2 «missing context = strictest»)."""
    client, calls = gateway
    client.post(path, json=body, headers=_service())
    assert calls == []


@pytest.mark.parametrize("path,body", ROUTES)
def test_a_stranger_context_may_not_write_to_ha(gateway, path, body):
    client, calls = gateway
    client.post(path, json=body, headers={**_service(), **_ctx_headers(**STRANGER)})
    assert calls == []


@pytest.mark.parametrize("path,body", ROUTES)
def test_a_forged_role_header_does_not_lift_a_stranger(gateway, path, body):
    """The role is read from the user store, never from the wire."""
    client, calls = gateway
    client.post(path, json=body, headers={**_service(), **_ctx_headers(**STRANGER, **{"X-KTSB-Role": "admin"})})
    assert calls == []


@pytest.mark.parametrize("path,body", ROUTES)
def test_an_admin_at_home_still_reaches_ha(gateway, path, body):
    """Control: the wall does not stop a caller who may — the path under test is the real one."""
    client, calls = gateway
    r = client.post(path, json=body, headers={**_service(), **_ctx_headers(**ADMIN_HOME)})
    assert r.status_code == 200
    assert len(calls) == 1


@pytest.mark.parametrize("path,body", ROUTES)
def test_the_rid_from_the_context_reaches_ha(gateway, path, body):
    """One RID through the whole turn (R-KJERNE-44): the gateway uses the caller's RID, it does not mint its own."""
    client, calls = gateway
    client.post(path, json=body, headers={**_service(), **_ctx_headers(**ADMIN_HOME)})
    assert [c["request_id"] for c in calls] == [ADMIN_HOME["rid"]]


@pytest.mark.parametrize("action", ["open", "close", "set_temperature", "get_state"])
def test_gateway_only_actions_follow_the_one_table(gateway, action):
    """open/close/set_temperature/get_state are not ha_control actions the model is offered; the gate maps them
    (access.HA_WRITE) — an admin at home gets them, a stranger does not (found while wiring: «ha_control» refused
    them for every role)."""
    client, calls = gateway
    body = {"action": action, "entity_id": "cover.garage"}
    client.post("/api/ha_apply", json=body, headers={**_service(), **_ctx_headers(**STRANGER)})
    assert calls == []
    r = client.post("/api/ha_apply", json=body, headers={**_service(), **_ctx_headers(**ADMIN_HOME)})
    assert r.status_code == 200 and len(calls) == 1
