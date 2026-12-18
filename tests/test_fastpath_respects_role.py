"""The fastpath switches a device straight from a text pattern, before the model and its role-filtered tools. A caller
whose role may not control devices (stranger = unknown_user: no ha_control in tool_permissions) must not get the HA
gateway call either — the role decides, whatever way the request takes (R-KJERNE-44).
The gateway call is mocked: it is recorded and then fails, so nothing ever leaves the test (no gateway, no HA)."""

import asyncio

import pytest
from starlette.requests import Request

import kaare_api
from kaare_core import config, config_migrations


class _GatewayReached(Exception):
    pass


@pytest.fixture(autouse=True)
def migrated_permissions(tmp_path, monkeypatch):
    """The role tables a user really gets (DT05-s03): the install's tool_permissions.yaml migrated to the shipped
    templates in tmp_path — in a clone of the release repo configs/ holds the tracked v1.11.1 file, which has no
    household/stranger roles yet (a real start migrates it)."""
    cfg = tmp_path / "configs"
    cfg.mkdir()
    own = config.CONFIG_DIR / "tool_permissions.yaml"
    if own.is_file():
        (cfg / "tool_permissions.yaml").write_bytes(own.read_bytes())
    config_migrations.run(cfg, config.CONFIG_DIR.parent / "configs_default")
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    config._load_tool_permissions()
    yield
    monkeypatch.undo()
    config._load_tool_permissions()


@pytest.fixture
def fastpath_hit(monkeypatch):
    posted = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            posted.append(url)
            raise _GatewayReached(url)

    monkeypatch.setattr(kaare_api.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(kaare_api, "match_fastpath", lambda prompt: {
        "route": "ha_fastpath", "action": "turn_on", "entity_id": "light.test_lamp", "source": "rule"})
    monkeypatch.setattr(kaare_api, "_get_network_context", lambda ip: "local")
    monkeypatch.setattr(kaare_api, "_client_ip_of", lambda http: "127.0.0.1")
    monkeypatch.setattr(kaare_api, "_rate_check", lambda key, limit: True)
    monkeypatch.setattr(kaare_api, "_route_log", lambda *a, **k: None)
    monkeypatch.setattr(kaare_api, "_touch_last_seen", lambda uid: None)
    return posted


def _ask(monkeypatch, user_id):
    monkeypatch.setattr(kaare_api, "_identify_caller", lambda headers, body: (user_id, True))
    http = Request({"type": "http", "method": "POST", "path": "/api/generate", "headers": [], "client": ("127.0.0.1", 1)})
    req = kaare_api.PromptRequest(prompt="slå på lampa", user_id=user_id, source="voice_bridge")
    return asyncio.run(kaare_api.generate(req, http))


def test_the_test_path_reaches_the_gateway_for_a_role_that_may(fastpath_hit, monkeypatch):
    """Control: an adult role with ha_control does reach the (mocked) gateway — the path under test is the real one."""
    monkeypatch.setattr(kaare_api._user_store, "get_user", lambda uid: {"username": uid, "role": "adult"})
    _ask(monkeypatch, "global_user")  # household: has ha_control
    assert fastpath_hit and fastpath_hit[0].endswith("/api/nl_apply")


def test_a_stranger_never_reaches_the_gateway(fastpath_hit, monkeypatch):
    stranger_tools = {t["function"]["name"] for t in config.get_tools_for_role("stranger")}
    assert "ha_control" not in stranger_tools  # the role says no device control
    _ask(monkeypatch, "unknown_user")
    assert fastpath_hit == []  # … so the fastpath must not switch the device either
