"""H09 (December: v1.11.1 shape — PUT answers {"ok": true}, no audit log) — a node's AirPlay credentials (`token`) are treated as its other secrets: never sent to the browser by
GET /api/settings/nodes, only whether they are set, and a save from a page that does not send them keeps them."""

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import kaare_core.routers.router_settings as rset
from kaare_core import ha_node_triggers

TOKEN = "made-up-airplay-credentials-01"  # not a real secret
NEW_TOKEN = "made-up-airplay-credentials-02"


def _node(**extra) -> dict:
    return {"type": "airplay", "room": "Stue", "host": "10.0.0.6", "has_audio": True, "size_class": "small",
            "enabled": True, **extra}


@pytest.fixture
def house(tmp_path, monkeypatch):
    """The real routes over HTTP on a nodes file in tmp_path; nothing can reach the live voice bridge or audit log."""
    path = tmp_path / "nodes.yaml"
    path.write_text(yaml.safe_dump({"nodes": {"speaker": _node(token=TOKEN), "open": _node()}}))
    monkeypatch.setattr(rset, "_NODES_PATH", path)
    monkeypatch.setattr(rset, "get_service", lambda *a, **k: "http://127.0.0.1:9")
    monkeypatch.setattr(ha_node_triggers, "request_reload", lambda: None)
    app = FastAPI()
    app.include_router(rset.router)
    app.dependency_overrides[rset._require_admin] = lambda: {"sub": "u", "role": "admin"}
    return TestClient(app), lambda: yaml.safe_load(path.read_text())["nodes"]


def test_get_never_sends_the_credentials_only_whether_they_are_set(house):
    client, _ = house
    res = client.get("/api/settings/nodes")
    assert TOKEN not in res.text
    nodes = res.json()["nodes"]
    assert "token" not in nodes["speaker"] and nodes["speaker"]["has_token"] is True
    assert nodes["open"]["has_token"] is False


def test_a_save_without_the_field_keeps_the_credentials(house):
    client, saved = house
    res = client.put("/api/settings/nodes", json={"nodes": {"speaker": _node(), "open": _node(room="Gang")}})
    assert res.status_code == 200, res.text
    assert saved()["speaker"].get("token") == TOKEN


def test_what_get_shows_is_saved_back_without_loss_and_without_the_flag(house):
    client, saved = house
    nodes = client.get("/api/settings/nodes").json()["nodes"]
    assert client.put("/api/settings/nodes", json={"nodes": nodes}).status_code == 200
    assert saved()["speaker"]["token"] == TOKEN and "token" not in saved()["open"]
    assert not [nid for nid, cfg in saved().items() if "has_token" in cfg]


def test_credentials_that_are_sent_replace_the_old_ones(house):
    client, saved = house
    res = client.put("/api/settings/nodes", json={"nodes": {"speaker": _node(token=NEW_TOKEN), "open": _node()}})
    assert saved()["speaker"]["token"] == NEW_TOKEN
    assert TOKEN not in res.text and NEW_TOKEN not in res.text
