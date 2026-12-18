"""DT05 (BUG-log 2026-12-17 ~23:30, seen live by DT05-s04): a KTSB folder that was moved or copied keeps the absolute
KTSB_HOME_HOST in .env, so its updater mounts the OLD folder as KTSB_HOME — and the update button stayed on: an update
would have run compose in the old folder. The socket folder is mounted relatively (./state/updater) and is always the
install's own, so the updater compares a marker there with the one under KTSB_HOME/state/updater. Different → updates
off with «run setup again». The compose project name is read from the updater's own container, not fixed to "kaare".

The updater is loaded from the file per test (it computes its paths from KTSB_HOME at import); no Docker is called."""

import importlib.util
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kaare_core.routers import router_update

UPDATER_PATH = Path(__file__).resolve().parent.parent / "services" / "updater" / "updater.py"


def _load(monkeypatch, home: Path):
    monkeypatch.setenv("KTSB_HOME", str(home))
    spec = importlib.util.spec_from_file_location("ktsb_updater_moved_test", UPDATER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install(root: Path) -> Path:
    (root / "state" / "updater").mkdir(parents=True)
    (root / "docker-compose.yml").write_text("name: kaare\n")
    return root


@pytest.fixture
def docker_sock(tmp_path):
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    return sock


def test_the_install_s_own_folder_can_be_updated(tmp_path, monkeypatch, docker_sock):
    home = _install(tmp_path / "ktsb")
    upd = _load(monkeypatch, home)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", home / "state" / "updater" / "updater.sock")  # same folder, as in compose
    assert upd.install_problem() == ""
    assert upd.install_problem() == ""  # the marker it wrote is stable


def test_a_moved_copy_whose_updater_mounts_the_old_folder_is_refused(tmp_path, monkeypatch, docker_sock):
    old = _install(tmp_path / "ktsb-old")
    new = _install(tmp_path / "ktsb-new")
    upd = _load(monkeypatch, old)  # .env still says the old folder
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", new / "state" / "updater" / "updater.sock")  # ./state/updater = the new one
    assert upd.install_problem() == "moved_install"
    assert "setup" in upd._PROBLEMS["moved_install"]


def test_a_copy_that_also_copied_the_old_marker_is_still_refused(tmp_path, monkeypatch, docker_sock):
    old = _install(tmp_path / "ktsb-old")
    upd = _load(monkeypatch, old)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", old / "state" / "updater" / "updater.sock")
    assert upd.install_problem() == ""  # the old install checks fine (and leaves no probe behind)
    (old / "state" / "updater" / "install_id").write_text("old-fixed-content")  # a fixed marker would be copied …
    new = tmp_path / "ktsb-new"
    shutil.copytree(old, new)  # a full copy carries every file along, the fixed marker too …
    (new / "state" / "updater" / "probe").write_text("new")  # … but the two folders are different from here on
    monkeypatch.setattr(upd, "SOCK_PATH", new / "state" / "updater" / "updater.sock")
    # … so equal content proves nothing: only a name made at check time, written on the socket side, does
    assert upd.install_problem() == "moved_install"


def test_the_project_name_comes_from_the_updater_s_own_container(tmp_path, monkeypatch):
    upd = _load(monkeypatch, _install(tmp_path / "ktsb"))
    seen = []

    def fake_run(cmd, timeout=0, env=None):
        seen.append(cmd)
        return "ktsb-docker-v1111\n"

    monkeypatch.setattr(upd, "run", fake_run)
    assert upd.compose_project() == "ktsb-docker-v1111"
    assert any("com.docker.compose.project" in " ".join(c) for c in seen)


def test_the_project_name_falls_back_when_docker_cannot_say(tmp_path, monkeypatch):
    upd = _load(monkeypatch, _install(tmp_path / "ktsb"))

    def refuse(cmd, timeout=0, env=None):
        raise upd.UpdateError("no docker")

    monkeypatch.setattr(upd, "run", refuse)
    assert upd.compose_project() == "kaare"


def test_a_moved_install_whose_old_folder_is_gone_is_refused_and_left_empty(tmp_path, monkeypatch, docker_sock):
    new = _install(tmp_path / "ktsb-new")
    old = tmp_path / "ktsb-old"
    old.mkdir()  # the old folder was deleted; compose's short bind syntax makes an empty one again
    upd = _load(monkeypatch, old)  # .env names it
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", new / "state" / "updater" / "updater.sock")
    assert upd.install_problem() == "moved_install"
    assert upd._log_file_allowed() is False  # no updater.log is made there
    assert list(old.iterdir()) == []  # nothing written into the old/empty folder
    assert list((new / "state" / "updater").iterdir()) == []  # and no probe left on the socket side


def test_the_log_file_is_allowed_in_the_install_s_own_folder(tmp_path, monkeypatch, docker_sock):
    home = _install(tmp_path / "ktsb")
    upd = _load(monkeypatch, home)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", home / "state" / "updater" / "updater.sock")
    assert upd._log_file_allowed() is True


def test_the_check_leaves_no_probe_files_behind(tmp_path, monkeypatch, docker_sock):
    home = _install(tmp_path / "ktsb")
    upd = _load(monkeypatch, home)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", home / "state" / "updater" / "updater.sock")
    for _ in range(3):
        assert upd.install_problem() == ""
    assert list((home / "state" / "updater").iterdir()) == []


def test_no_compose_in_the_install_s_own_folder_writes_no_log_file_either(tmp_path, monkeypatch, docker_sock):
    home = tmp_path / "ktsb"
    (home / "state" / "updater").mkdir(parents=True)  # the install's own folder, but no docker-compose.yml
    upd = _load(monkeypatch, home)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", home / "state" / "updater" / "updater.sock")
    assert upd.install_problem() == "no_compose"
    assert upd._log_file_allowed() is False
    assert not (home / "logs").exists()


# ── H1 (s06 round 3): update and rollback are refused before ANYTHING is written under the old KTSB_HOME ──────────────

TOKEN = "moved-test-token"


def _moved(tmp_path, monkeypatch, docker_sock):
    old = _install(tmp_path / "ktsb-old")
    (old / "configs").mkdir()
    (old / "configs" / "service_token.env").write_text(f"KAARE_SERVICE_TOKEN={TOKEN}\n")
    (old / "state" / "updater" / "previous").mkdir()
    (old / "state" / "updater" / "previous" / "docker-compose.yml").write_text("name: kaare\n")  # can roll back
    new = _install(tmp_path / "ktsb-new")
    upd = _load(monkeypatch, old)
    monkeypatch.setattr(upd, "DOCKER_SOCK", docker_sock)
    monkeypatch.setattr(upd, "SOCK_PATH", new / "state" / "updater" / "updater.sock")
    started = []
    monkeypatch.setattr(upd, "_start_job", lambda fn, *a: started.append(fn.__name__) or True)
    return upd, old, started


def _files(root: Path) -> dict:
    return {str(p.relative_to(root)): p.stat().st_mtime_ns for p in root.rglob("*")}


@pytest.mark.parametrize("req", [{"cmd": "rollback"}, {"cmd": "update", "version": "v1.12.0"}])
def test_a_moved_copy_cannot_update_or_roll_back_the_old_folder(tmp_path, monkeypatch, docker_sock, req):
    upd, old, started = _moved(tmp_path, monkeypatch, docker_sock)
    before = _files(old)
    resp = upd.handle({**req, "token": TOKEN})
    assert resp == {"ok": False, "error": "moved_install"}
    assert started == []  # no job started
    assert _files(old) == before  # nothing written under the old KTSB_HOME


def test_the_api_rollback_route_refuses_with_the_problem_code(monkeypatch):
    sent = []

    async def fake_ask(cmd, **kw):
        sent.append(cmd)
        return {"ok": True, "problem": "moved_install"} if cmd == "status" else {"ok": True, "started": "rollback"}

    monkeypatch.setattr(router_update, "_ask_updater", fake_ask)
    monkeypatch.setattr(router_update, "audit_log", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(router_update.router)
    app.dependency_overrides[router_update._require_admin] = lambda: {"sub": "admin", "role": "admin"}
    r = TestClient(app).post("/api/update/rollback")
    assert r.status_code == 409 and r.json()["detail"] == "moved_install"
    assert "rollback" not in sent
