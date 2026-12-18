"""DT05 (main session, before the final run): an upgrade must not take device control away from the shared voice nodes.
A v1.11.1 household that CHANGED its tool permissions in the GUI keeps its own tool_permissions.yaml (the migration
replaces only untouched files). That file may lack the system roles household/stranger. The migration's key fill adds
missing roles from the template (`roles` is not a user collection), and the one gate reads the roles through the same
accessor as the tools (`config.get_tools_for_role`, R-KODE-05). So global_user (household, a shared node) may still
switch a light through the fastpath after the upgrade — in v1.11.1 the fastpath checked no role at all.

The v1.11.1 file comes from this repository's own git history (tag v1.11.1) when it is there, else a minimal
v1.11.1-shaped file; everything runs in tmp_path."""

import subprocess
from pathlib import Path

import pytest
import yaml

from kaare_core import access, config, config_migrations

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "configs_default"


def _v1111_permissions() -> str:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "show", "v1.11.1:configs/tool_permissions.yaml"],
                              capture_output=True, text=True, check=True, timeout=20).stdout
    except Exception:
        return yaml.safe_dump({"always_included": ["world"], "roles": {
            "child": ["timer"], "teen": ["timer", "ha_control"], "adult": ["ha_control", "ha_read", "timer"],
            "admin": ["all"]}})


@pytest.fixture
def upgraded(tmp_path, monkeypatch):
    data = yaml.safe_load(_v1111_permissions())
    data["roles"]["child"] = [t for t in data["roles"]["child"] if t != "timer"]  # the household changed something
    for system_role in ("household", "stranger"):
        data["roles"].pop(system_role, None)  # … in a file without the system roles
    cfg = tmp_path / "configs"
    cfg.mkdir()
    (cfg / "tool_permissions.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    config_migrations.run(cfg, TEMPLATES)  # the first start of the new version
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    config._load_tool_permissions()
    yield cfg
    monkeypatch.undo()
    config._load_tool_permissions()


def test_the_changed_file_keeps_the_household_s_change_and_gets_the_system_roles(upgraded):
    data = yaml.safe_load((upgraded / "tool_permissions.yaml").read_text(encoding="utf-8"))
    assert "timer" not in data["roles"]["child"]  # the user's own change survives
    assert "ha_control" in data["roles"]["household"] and "stranger" in data["roles"]


def test_a_shared_voice_node_may_still_switch_a_light(upgraded):
    ctx = access.make(rid="rid-test", user_id="global_user", network="local", source="voice_bridge")
    assert ctx.role == "household"
    decision = access.decide(access.FASTPATH, {"action": "turn_on", "entity_id": "light.kitchen"}, ctx=ctx)
    assert decision, getattr(decision, "text", "")


def test_a_stranger_still_may_not(upgraded):
    ctx = access.make(rid="rid-test", user_id="unknown_user", network="local", source="voice_bridge")
    assert not access.decide(access.FASTPATH, {"action": "turn_on", "entity_id": "light.kitchen"}, ctx=ctx)
