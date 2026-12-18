"""DT05-s02 (security, December release) — a node's sudo list matches WHOLE commands, never a prefix.

Before: `kommando.startswith(s)` — with «sudo apt update» on the list, «sudo apt update -o APT::Update::Pre-Invoke::=<cmd>»
passed and ran any command as root on the node; so did «sudo apt updatefoo» and extra units after a listed
«systemctl restart». Now: the command, whitespace-normalised, must equal one listed entry (also normalised). The guard
only gets stricter (R-SIKK-06): the switch, the read-only check and chaining are unchanged.

Driven through Mechanic's own `execute_tool`; ssh is never run (subprocess.run is replaced by a recorder).
"""

import asyncio
import types

import pytest

from kaare_core.agents.mechanic import tools as mt

# The house's own lists (configs/ssh_nodes.yaml, 2026-12-11) — every one must keep working.
HOUSE = {
    "node-a": ["sudo apt update", "sudo apt upgrade -y", "sudo reboot now", "sudo systemctl restart jing.service",
              "sudo systemctl restart jang.service"],
    "node-b": ["sudo apt update", "sudo apt upgrade -y", "sudo reboot now", "sudo pihole -up", "sudo pihole -g"],
    "node-c": ["sudo apt update", "sudo apt upgrade -y", "sudo reboot now"],
}


@pytest.fixture
def ran(monkeypatch):
    calls: list = []

    def fake_run(cmd, *a, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout="ok", stderr="", returncode=0)

    monkeypatch.setattr(mt, "is_agent_tool_enabled", lambda *a, **kw: True)
    monkeypatch.setattr(mt, "_audit", lambda *a, **kw: None)
    monkeypatch.setattr(mt.subprocess, "run", fake_run)
    nodes = {n: {"label": n, "host": "192.0.2.1", "user": "u", "port": 22, "node_type": "linux",
                 "sudo_enabled": True, "sudo_commands": cmds} for n, cmds in HOUSE.items()}
    nodes["ha-node"] = {"label": "ha", "host": "192.0.2.2", "user": "root", "port": 2222, "node_type": "ha_os",
                       "sudo_enabled": False, "sudo_commands": []}
    monkeypatch.setattr(mt, "_get_ssh_nodes", lambda: {"local": {"sudo_enabled": False}, "nodes": nodes})
    return calls


def _shell(node: str, cmd: str) -> str:
    return asyncio.run(mt.execute_tool("shell", {"node": node, "kommando": cmd}, lang="en"))


def _ssh_ran(calls) -> bool:
    return any(isinstance(c, list) and c and c[0] == "ssh" for c in calls)


@pytest.mark.parametrize("node, cmd", [(n, c) for n, cmds in HOUSE.items() for c in cmds])
def test_every_house_command_still_runs(ran, node, cmd):
    _shell(node, cmd)
    assert _ssh_ran(ran) and cmd in ran[-1]


@pytest.mark.parametrize("cmd", ["sudo  apt   update", " sudo apt update ", "sudo\tapt update"])
def test_whitespace_variants_of_a_listed_command_run(ran, cmd):
    _shell("node-a", cmd)
    assert _ssh_ran(ran)


@pytest.mark.parametrize("node, cmd", [
    ("node-a", "sudo apt update -o APT::Update::Pre-Invoke::=id"),
    ("node-a", "sudo apt updatefoo"),
    ("node-a", "sudo apt upgrade -y -o Dpkg::Pre-Invoke::=id"),
    ("node-a", "sudo systemctl restart jing.service other.service"),
    ("node-a", "sudo reboot now --force"),
    ("node-b", "sudo pihole -up --check-only"),
    ("node-b", "sudo pihole -g -x"),
    ("node-c", "sudo apt"),
])
def test_listed_prefix_with_more_is_refused(ran, node, cmd):
    out = _shell(node, cmd)
    assert not ran, f"{cmd!r} ran: {out}"
    assert out.startswith("[Rejected")


def test_listed_on_another_node_is_refused(ran):
    out = _shell("node-c", "sudo pihole -g")  # listed on node-b only
    assert not ran and out.startswith("[Rejected")


def test_switch_off_node_refuses_everything_sudo(ran):
    out = _shell("ha-node", "sudo apt update")
    assert not ran and out.startswith("[Rejected")
