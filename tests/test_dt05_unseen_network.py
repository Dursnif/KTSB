"""P120-u01 E6 (DT05): where KTSB cannot see where a connection comes from (Docker Desktop: every client arrives as the
Docker network's gateway), it must not call everyone «home». The GUI choice `network.unseen_sources` decides: «not home»
(the default for a new install) or «home» (what an existing install gets on upgrade, so nobody who works today is locked
out). GUI-set home/VPN networks are checked before Docker's own range; other containers stay local; the login limit no
longer lets one stranger lock the whole house out.

Settings files and state are in tmp_path; the gateway is set per test; nothing reads the house."""

import collections
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from kaare_core import config, config_migrations
from kaare_core.routers import router_settings, router_users
from kaare_core.users import auth

GATEWAY = "172.24.0.1"
TEMPLATES = Path(__file__).resolve().parent.parent / "configs_default"


@pytest.fixture
def net(tmp_path, monkeypatch):
    """A configs/ with settings.yaml (template network block) in tmp_path, a container with gateway GATEWAY."""
    cfg = tmp_path / "configs"
    cfg.mkdir()
    tpl = yaml.safe_load((TEMPLATES / "settings.yaml").read_text(encoding="utf-8"))
    settings = cfg / "settings.yaml"

    def write(**network):
        data = {"network": {**tpl["network"], **network}}
        settings.write_text(yaml.safe_dump(data), encoding="utf-8")

    write()
    monkeypatch.setattr(config, "CONFIG_DIR", cfg)
    monkeypatch.setattr(config, "_net_cache", {"mtime": None, "net": None})
    monkeypatch.setattr(auth, "_in_container", lambda: True, raising=False)
    monkeypatch.setattr(auth, "_gateway_cache", {"ip": GATEWAY}, raising=False)
    monkeypatch.setattr(auth, "_UNSEEN_STATE", tmp_path / "state" / "network_unseen.json", raising=False)
    monkeypatch.setattr(auth, "_unseen_seen_mem", {"seen": False}, raising=False)
    return write, settings


def _ctx(ip):
    config._net_cache["mtime"] = None  # the test rewrites the file within the same mtime tick
    return auth.get_network_context(ip)


def test_the_gateway_is_not_home_by_default(net):
    assert _ctx(GATEWAY) == "external"


def test_the_gateway_is_home_when_the_household_chose_so(net):
    write, _ = net
    write(unseen_sources="home")
    assert _ctx(GATEWAY) == "local"


def test_other_containers_stay_local(net):
    assert _ctx("172.24.0.5") == "local"


def test_gui_networks_come_before_docker_s_range(net):
    write, _ = net
    write(vpn_subnet="172.27.0.0/24", local_subnets=["172.20.0.0/16"])
    assert _ctx("172.27.0.9") == "vpn"
    assert _ctx("172.20.3.4") == "local"


def test_an_unseen_connection_is_remembered_for_the_gui(net, tmp_path):
    assert auth.unseen_sources_seen() is False
    _ctx("172.24.0.5")
    assert auth.unseen_sources_seen() is False  # a container is not «unseen»
    _ctx(GATEWAY)
    assert auth.unseen_sources_seen() is True
    assert (tmp_path / "state" / "network_unseen.json").is_file()  # survives a restart


def test_outside_a_container_nothing_is_unseen(net, monkeypatch):
    monkeypatch.setattr(auth, "_in_container", lambda: False)
    assert _ctx(GATEWAY) == "local"  # bare metal: 172.16/12 is Docker's range on this host, as before
    assert auth.unseen_sources_seen() is False


# ── upgrade: an existing install keeps working ────────────────────────────────────────────────────────────────────


def test_upgrade_sets_home_and_a_new_install_gets_not_home(tmp_path):
    defaults = TEMPLATES
    old = tmp_path / "old"
    old.mkdir()
    (old / "settings.yaml").write_text(yaml.safe_dump({"network": {"local_subnets": ["192.168.0.0/16"]}}),
                                       encoding="utf-8")
    config_migrations.run(old, defaults)
    assert yaml.safe_load((old / "settings.yaml").read_text(encoding="utf-8"))["network"]["unseen_sources"] == "home"
    new = tmp_path / "new"
    config_migrations.run(new, defaults)
    assert yaml.safe_load((new / "settings.yaml").read_text(encoding="utf-8"))["network"]["unseen_sources"] == "not_home"


def test_an_existing_local_only_user_still_gets_in_after_the_upgrade(net, tmp_path):
    # kaare_api /api/generate refuses a local_only user only when the context is not «local» (kaare_api.py ~:962)
    _write, settings = net
    data = yaml.safe_load(settings.read_text(encoding="utf-8"))
    data["network"].pop("unseen_sources", None)
    settings.write_text(yaml.safe_dump(data), encoding="utf-8")  # what an existing install has before the upgrade
    config_migrations.run(settings.parent, TEMPLATES)
    assert _ctx(GATEWAY) == "local"


# ── login limit ─────────────────────────────────────────────────────────────────────────────────────────────────────


def test_one_stranger_cannot_lock_the_house_out(net, monkeypatch):
    monkeypatch.setattr(router_users, "_login_failures", {})
    for i in range(40):  # many usernames from the one address everyone shares
        router_users._record_login_fail(GATEWAY, f"guess{i}")
    router_users._check_login_rate(GATEWAY, "anna")  # must not raise: anna's own counter is clean


def test_a_seen_address_is_still_limited(net, monkeypatch):
    monkeypatch.setattr(router_users, "_login_failures", collections.defaultdict(collections.deque))
    for i in range(router_users._LOGIN_FAIL_MAX_IP):
        router_users._record_login_fail("203.0.113.7", f"guess{i}")
    with pytest.raises(HTTPException):
        router_users._check_login_rate("203.0.113.7", "anna")


# ── the GUI route ──────────────────────────────────────────────────────────────────────────────────────────────────


def test_the_setting_through_the_app(net, monkeypatch):
    app = FastAPI()
    app.include_router(router_settings.router)
    app.dependency_overrides[router_settings._require_admin] = lambda: {"sub": "admin", "role": "admin"}
    monkeypatch.setattr(router_settings, "_SETTINGS_PATH", config.CONFIG_DIR / "settings.yaml")
    c = TestClient(app)
    got = c.get("/api/settings/network").json()
    assert got["unseen_sources"] == "not_home" and got["unseen_seen"] is False
    _ctx(GATEWAY)
    assert c.get("/api/settings/network").json()["unseen_seen"] is True
    assert c.put("/api/settings/network", json={"unseen_sources": "home"}).json()["unseen_sources"] == "home"
    assert c.put("/api/settings/network", json={"unseen_sources": "always"}).status_code == 400
    assert c.put("/api/settings/network", json={"unseen_ack": True}).json()["unseen_ack"] is True


def test_an_explicit_gui_network_wins_over_the_unseen_rule(net):
    # E6b (s06 round 9): the admin's explicit networks are checked BEFORE the Docker gateway
    write, _ = net
    write(local_subnets=["172.24.0.0/16"])
    assert _ctx(GATEWAY) == "local"
    write(vpn_subnet="172.24.0.0/24")
    assert _ctx(GATEWAY) == "vpn"
