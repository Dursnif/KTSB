"""DT05 (s04, live on Linux; BUG-log 18.12 ~00:30 A): the updater runs as root, so writing .env by temp file + os.replace
made it root-owned 644 and the user's own setup.sh then failed with «Permission denied». set_env_value keeps the file's
owner and mode; a new .env gets the owner of the install folder. chown is recorded (this test does not run as root)."""

import importlib.util
import os
import stat
from pathlib import Path

import pytest

UPDATER_PATH = Path(__file__).resolve().parent.parent / "services" / "updater" / "updater.py"


@pytest.fixture
def upd(tmp_path, monkeypatch):
    home = tmp_path / "ktsb"
    home.mkdir()
    monkeypatch.setenv("KTSB_HOME", str(home))
    spec = importlib.util.spec_from_file_location("ktsb_updater_env_owner", UPDATER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []
    monkeypatch.setattr(mod.os, "chown", lambda p, uid, gid: calls.append((str(p), uid, gid)))
    return mod, home, calls


def test_an_existing_env_keeps_its_owner_and_mode(upd):
    mod, home, calls = upd
    env = home / ".env"
    env.write_text("KTSB_VERSION=v1.11.1\nOTHER=1\n")
    os.chmod(env, 0o600)
    st = env.stat()
    mod.set_env_value("KTSB_VERSION", "v1.12.0")
    assert "KTSB_VERSION=v1.12.0" in env.read_text() and "OTHER=1" in env.read_text()
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert calls == [(str(env), st.st_uid, st.st_gid)]


def test_a_new_env_gets_the_install_folder_s_owner(upd):
    mod, home, calls = upd
    mod.set_env_value("KTSB_VERSION", "v1.12.0")
    st = home.stat()
    assert calls == [(str(home / ".env"), st.st_uid, st.st_gid)]
