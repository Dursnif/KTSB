"""DT05-s02 (security, December release) — a node's sudo switch on the Tools page is the lock for its sudo list.

Before: `nodes.<id>.sudo_enabled` had no reader. Mechanic let a command from `sudo_commands` through even with the
switch OFF (the GUI only hides the list when the switch is off; the commands stay in ssh_nodes.yaml).
Now: switch off (or missing, or anything but a real `true`) = no sudo on that node, whatever the list holds.
The guard only gets stricter (R-SIKK-06): ordinary read commands, the read-only check and the local «no sudo» stay.
«Allow sudo locally» (`local.sudo_enabled`) never loosens anything — local sudo is always refused.

Driven through Mechanic's own `execute_tool`; ssh is never run (subprocess.run is replaced by a recorder).
"""

import asyncio
import types

import pytest

from kaare_core.agents.mechanic import tools as mt

LISTED = ["sudo reboot now", "sudo apt update"]


@pytest.fixture
def ran(monkeypatch):
    calls: list = []

    def fake_run(cmd, *a, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout="ok", stderr="", returncode=0)

    monkeypatch.setattr(mt, "is_agent_tool_enabled", lambda *a, **kw: True)
    monkeypatch.setattr(mt, "_audit", lambda *a, **kw: None)
    monkeypatch.setattr(mt.subprocess, "run", fake_run)
    return calls


def _nodes(monkeypatch, node: dict, local: dict | None = None):
    base = {"label": "Test node", "host": "192.0.2.1", "user": "u", "port": 22, "node_type": "linux"}
    data = {"local": local or {"sudo_enabled": False}, "nodes": {"n1": {**base, **node}}}
    monkeypatch.setattr(mt, "_get_ssh_nodes", lambda: data)


def _shell(node: str, cmd: str) -> str:
    return asyncio.run(mt.execute_tool("shell", {"node": node, "kommando": cmd}, lang="en"))


def _ssh_ran(calls, cmd: str) -> bool:
    return any(isinstance(c, list) and c and c[0] == "ssh" and cmd in c for c in calls)


# ── the hole: switch OFF, command on the list ────────────────────────────────────────────────────

@pytest.mark.parametrize("switch", [False, None, "true", 1, "yes"])
@pytest.mark.parametrize("cmd", LISTED)
def test_listed_sudo_refused_when_switch_not_on(monkeypatch, ran, switch, cmd):
    node = {"sudo_commands": LISTED}
    if switch is not None:
        node["sudo_enabled"] = switch
    _nodes(monkeypatch, node)
    out = _shell("n1", cmd)
    assert not _ssh_ran(ran, cmd), f"sudo ran with sudo_enabled={switch!r}: {out}"
    assert out.startswith("[Rejected")


def test_unlisted_readonly_sudo_refused_when_switch_off(monkeypatch, ran):
    _nodes(monkeypatch, {"sudo_enabled": False, "sudo_commands": LISTED})
    out = _shell("n1", "sudo journalctl -u ssh -n 20")
    assert not ran and out.startswith("[Rejected")


# ── what keeps working ───────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cmd", LISTED)
def test_listed_sudo_runs_when_switch_on(monkeypatch, ran, cmd):
    _nodes(monkeypatch, {"sudo_enabled": True, "sudo_commands": LISTED})
    _shell("n1", cmd)
    assert _ssh_ran(ran, cmd)


def test_unlisted_sudo_still_refused_when_switch_on(monkeypatch, ran):
    _nodes(monkeypatch, {"sudo_enabled": True, "sudo_commands": LISTED})
    out = _shell("n1", "sudo rm -rf /tmp/x")
    assert not ran and out.startswith("[Rejected")


@pytest.mark.parametrize("switch", [False, True])
def test_plain_read_command_unaffected_by_switch(monkeypatch, ran, switch):
    _nodes(monkeypatch, {"sudo_enabled": switch, "sudo_commands": LISTED})
    _shell("n1", "uptime")
    assert _ssh_ran(ran, "uptime")


def test_chained_listed_sudo_refused_even_when_switch_on(monkeypatch, ran):
    _nodes(monkeypatch, {"sudo_enabled": True, "sudo_commands": LISTED})
    out = _shell("n1", "sudo apt update; reboot")
    assert not ran and out.startswith("[Rejected")


# ── «Allow sudo locally» never opens local sudo ──────────────────────────────────────────────────

@pytest.mark.parametrize("local_switch", [False, True])
def test_local_sudo_always_refused(monkeypatch, ran, local_switch):
    _nodes(monkeypatch, {"sudo_enabled": True, "sudo_commands": LISTED}, local={"sudo_enabled": local_switch})
    out = _shell("local", "sudo journalctl -u kaare -n 5")
    assert not ran and out.startswith("[Rejected")
