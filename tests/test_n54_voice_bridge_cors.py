"""N54 A3 (BUG-log 2026-11-15, T36 §D): the voice bridge (port 8011) answered browser calls from ANY website
(`allow_origins=["*"]`). It now uses the API's own CORS rule: the same `cors_origins` setting from settings.yaml, read by
the shared `kaare_core.cors` accessor (default «same-host»). The bridge needs the voice venv to import, so its wiring is
checked in the source (as test_p151_switch_off does); the rule itself is exercised here on a small app."""

import ast
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core import cors

BRIDGE = Path(__file__).resolve().parent.parent / "services" / "voice" / "voice_bridge.py"


def _tree():
    return ast.parse(BRIDGE.read_text(encoding="utf-8"))


def test_bridge_has_no_wildcard_origin():
    for node in ast.walk(_tree()):
        if isinstance(node, ast.keyword) and node.arg == "allow_origins":
            assert not (isinstance(node.value, ast.List) and any(
                isinstance(e, ast.Constant) and e.value == "*" for e in node.value.elts)), "voice bridge allows every origin"


def test_bridge_uses_the_shared_cors_setting():
    calls = [ast.unparse(n) for n in ast.walk(_tree()) if isinstance(n, ast.Call)]
    assert "cors.add_cors(app, cors.read_origins(MAIN_SETTINGS_PATH))" in calls


def test_same_host_default_refuses_another_website(tmp_path):
    (tmp_path / "settings.yaml").write_text("location: {}\n")  # no cors_origins → the shipped default
    app = FastAPI()
    cors.add_cors(app, cors.read_origins(tmp_path / "settings.yaml"))

    @app.get("/x")
    def x():
        return {"ok": True}

    c = TestClient(app, base_url="http://192.0.2.10:8011")
    own = c.get("/x", headers={"Origin": "http://192.0.2.10:5173"})
    evil = c.get("/x", headers={"Origin": "http://evil.example"})
    assert own.headers.get("access-control-allow-origin") == "http://192.0.2.10:5173"
    assert "access-control-allow-origin" not in evil.headers
