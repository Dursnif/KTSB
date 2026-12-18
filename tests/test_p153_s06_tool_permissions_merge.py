"""P153-s06 fix — two GUI parts write tool_permissions.yaml, and each saved the WHOLE file (BUG-log 2026-12-11, found by
the read session fe9da3): Brukere → «Tool-tillatelser per rolle» (PUT /api/admin/tool_permissions) sent back everything
its GET returned, `agent_tools` included; Innstillinger → Agenter (PUT /api/settings/agent_tools) wrote the process cache
with its `agent_tools` swapped in. A matrix opened before a change in the Agenter tab and saved after it put the old
`agent_tools` back; an agent-tool save could put back stale `roles` from the cache. Now each route writes only the keys it
owns, under the config lock, onto the file as it is (config.update_tool_permissions → config_store.update_yaml).
Tested through the app (TestClient, R-TEST-53) on a tmp config dir — never the house file.
"""

import copy
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core import config
from kaare_core.routers import router_settings as rs

START = """# a comment the user wrote — must survive a save
no_always_included:
- household
always_included:
- world
roles:
  adult:
  - ha_read
  child:
  - timer
agent_tools:
  mechanic:
    shell: false
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "tool_permissions.yaml").write_text(START, encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "_TOOL_PERMISSIONS", yaml.safe_load(START))
    app = FastAPI()
    app.include_router(rs.router)
    app.dependency_overrides[rs._require_admin] = lambda: {"sub": "admin1", "role": "admin"}
    return TestClient(app), tmp_path / "tool_permissions.yaml"


def _file(p):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def test_matrix_save_after_an_agenter_change_keeps_that_change(env):
    """The lost-update scenario: the matrix page loads, the Agenter tab saves, the matrix saves what it loaded."""
    c, p = env
    matrix = c.get(
        "/api/admin/tool_permissions"
    ).json()  # what the Users page holds — agent_tools included
    assert matrix["agent_tools"]["mechanic"]["shell"] is False
    assert (
        c.put("/api/settings/agent_tools", json={"mechanic": {"shell": True}}).json()["ok"] is True
    )
    matrix["roles"]["adult"].append("timer")
    assert c.put("/api/admin/tool_permissions", json=matrix).json()["ok"] is True
    f = _file(p)
    assert f["agent_tools"]["mechanic"]["shell"] is True, (
        "the Agenter change must survive the matrix save"
    )
    assert f["roles"]["adult"] == ["ha_read", "timer"], "the matrix change is saved"


def test_agent_tools_save_never_puts_back_stale_roles(env):
    """Another writer (another worker, the matrix in another tab) changed roles after this process loaded the file."""
    c, p = env
    other = _file(p)
    other["roles"]["child"] = ["timer", "note"]
    p.write_text(
        yaml.safe_dump(other, sort_keys=False), encoding="utf-8"
    )  # the cache in config still has the old roles
    assert (
        c.put("/api/settings/agent_tools", json={"mechanic": {"shell": True}}).json()["ok"] is True
    )
    f = _file(p)
    assert f["roles"]["child"] == ["timer", "note"], (
        "an agent-tool save must not write the cached roles back"
    )
    assert f["agent_tools"]["mechanic"]["shell"] is True


def test_matrix_save_ignores_keys_it_does_not_own(env):
    c, p = env
    body = {
        "roles": {"adult": ["ha_read"], "child": ["timer"]},
        "always_included": ["world"],
        "agent_tools": {"mechanic": {"shell": True}},
        "something_else": 1,
    }
    assert c.put("/api/admin/tool_permissions", json=body).json()["ok"] is True
    f = _file(p)
    assert f["agent_tools"]["mechanic"]["shell"] is False, "agent_tools belongs to the Agenter tab"
    assert "something_else" not in f


def test_a_save_keeps_the_users_comments_and_reloads_the_cache(env):
    c, p = env
    before = copy.deepcopy(config.get_tool_permissions())
    assert (
        c.put("/api/settings/agent_tools", json={"mechanic": {"shell": True}}).json()["ok"] is True
    )
    assert "# a comment the user wrote" in p.read_text(encoding="utf-8")
    assert config.get_tool_permissions()["agent_tools"]["mechanic"]["shell"] is True
    assert before["agent_tools"]["mechanic"]["shell"] is False, (
        "the old dict was not mutated in place"
    )


def test_an_empty_matrix_save_is_refused(env):
    c, p = env
    r = c.put(
        "/api/admin/tool_permissions", json={"agent_tools": {"mechanic": {"shell": True}}}
    ).json()
    assert r["ok"] is False
    assert _file(p) == yaml.safe_load(START)


def test_the_gui_sends_only_the_matrix_keys():
    api = (
        Path(__file__).resolve().parents[1] / "frontend" / "src" / "services" / "api.ts"
    ).read_text(encoding="utf-8")
    i = api.index("export async function apiSaveToolPermissions")
    body = api[i : api.index("\n}\n", i)]
    assert "agent_tools" not in body
    assert "always_included: data.always_included" in body and "roles: data.roles" in body
