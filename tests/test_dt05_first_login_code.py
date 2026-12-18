"""P120-u01 E7 (DT05): a fresh install's first admin login uses a one-time code, not the public «1234 from the home
network». One code path: the users store makes the code at first start (or takes the one setup wrote) and keeps it in
state/users/first_login_code (mode 600) until the first PIN change. The code is secret, so it works from any network;
an existing install whose admin still has 1234 keeps today's rule (only from the home network). setup.sh writes the
same file before the first start.

Users DB in tmp_path, login through the app (TestClient on the users router), the client address set per request."""

import itertools
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import kaare_core.client_ip as cip
import kaare_core.users.auth as auth
from kaare_core.routers import router_users
from kaare_core.users import store

NET = {"local_subnets": ["192.168.0.0/24"], "vpn_subnet": "10.0.0.0/24", "trusted_proxies": [], "api_docs": False}
ROOT = Path(__file__).resolve().parent.parent


def _weak(code: str) -> bool:
    d = [int(c) for c in code]
    pairs = list(itertools.pairwise(d))
    return len(set(d)) == 1 or all(b - a == 1 for a, b in pairs) or all(a - b == 1 for a, b in pairs)


def _pin_ok(pin: str) -> bool:
    c = store._get_conn()
    try:
        row = c.execute("SELECT pin_hash FROM users WHERE username='admin'").fetchone()
    finally:
        c.close()
    return bool(row) and store.verify_pin(pin, row["pin_hash"])


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users" / "users.db")
    monkeypatch.setattr(cip, "get_network_settings", lambda: NET)
    monkeypatch.setattr(auth, "get_network_settings", lambda: NET)
    router_users._login_failures.clear()
    yield tmp_path / "users"
    router_users._login_failures.clear()


def _app():
    app = FastAPI()
    app.include_router(router_users.router)
    return app


def _login(peer, pin):
    return TestClient(_app(), client=(peer, 50000)).post("/api/auth/login", json={"username": "admin", "pin": pin})


def test_a_fresh_install_gets_a_one_time_code_not_1234(fresh):
    store.init_db()
    code_file = fresh / "first_login_code"
    assert code_file.is_file()
    assert stat.S_IMODE(os.stat(code_file).st_mode) == 0o600
    code = code_file.read_text(encoding="utf-8").strip()
    assert len(code) == 6 and code.isdigit() and not _weak(code)
    assert _pin_ok(code) and not _pin_ok("1234")


def test_the_code_setup_wrote_is_the_one_used(fresh):
    fresh.mkdir(parents=True)
    (fresh / "first_login_code").write_text("482915\n", encoding="utf-8")
    store.init_db()
    assert _pin_ok("482915")


def test_the_one_time_code_works_from_outside_and_must_be_changed(fresh):
    store.init_db()
    code = (fresh / "first_login_code").read_text(encoding="utf-8").strip()
    r = _login("8.8.8.8", code)
    assert r.status_code == 200, r.text
    assert r.json()["must_change_pin"] is True


def test_the_file_is_gone_after_the_first_pin_change(fresh):
    store.init_db()
    assert (fresh / "first_login_code").is_file()
    assert store.update_pin("admin", "975310")
    assert not (fresh / "first_login_code").exists()


def test_an_existing_install_with_1234_keeps_the_home_only_rule(fresh):
    store.init_db()
    c = store._get_conn()
    try:  # what an install from before E7 looks like: the first admin still has the public 1234
        c.execute("UPDATE users SET pin_hash=? WHERE username='admin'", (store.hash_pin("1234"),))
        c.commit()
    finally:
        c.close()
    assert _login("8.8.8.8", "1234").status_code == 403
    assert _login("192.168.0.77", "1234").status_code == 200


def _setup_block() -> str:
    src = (ROOT / "setup.sh").read_text(encoding="utf-8")
    return src[src.index("# >>> first-login-code"):src.index("# <<< first-login-code")]


def _run_setup_block(home: Path) -> subprocess.CompletedProcess:
    script = f'set -euo pipefail\nSCRIPT_DIR="{home}"\n{_setup_block()}'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)


def test_setup_writes_a_code_for_a_fresh_install(tmp_path):
    out = _run_setup_block(tmp_path)
    f = tmp_path / "state" / "users" / "first_login_code"
    code = f.read_text(encoding="utf-8").strip()
    assert len(code) == 6 and code.isdigit() and not _weak(code)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert code in out.stdout and "admin" in out.stdout


def test_setup_does_nothing_for_an_existing_install(tmp_path):
    (tmp_path / "state" / "users").mkdir(parents=True)
    (tmp_path / "state" / "users" / "users.db").write_bytes(b"")
    _run_setup_block(tmp_path)
    assert not (tmp_path / "state" / "users" / "first_login_code").exists()


def test_setup_keeps_a_code_it_already_wrote(tmp_path):
    _run_setup_block(tmp_path)
    f = tmp_path / "state" / "users" / "first_login_code"
    first = f.read_text(encoding="utf-8")
    _run_setup_block(tmp_path)
    assert f.read_text(encoding="utf-8") == first


def test_setup_ps1_follows_the_same_rule():
    # setup.ps1 cannot run on this machine (no PowerShell): read it — same file, same «never simple» list, same users.db
    # check as setup.sh, and the same words in the box.
    ps1 = (ROOT / "setup.ps1").read_text(encoding="utf-8")
    block = ps1[ps1.index("# >>> first-login-code"):ps1.index("# <<< first-login-code")]
    sh = _setup_block()
    assert "first_login_code" in block and "users.db" in block and "RandomNumberGenerator" in block
    for code in ("000000", "999999", "012345", "456789", "987654", "543210"):
        assert code in block and code in sh
    assert "First login: user admin, one-time code" in block and "You choose your own PIN right after." in block


@pytest.mark.parametrize("lang", ["nb", "en", "de"])
def test_the_login_page_says_where_the_first_code_is(lang):
    hint = json.loads((ROOT / "frontend" / "src" / "locales" / f"{lang}.json").read_text(encoding="utf-8"))["login"][
        "first_login_hint"]
    assert "admin" in hint and "first_login_code" in hint
    assert 't("login.first_login_hint")' in (ROOT / "frontend" / "src" / "pages" / "Login.tsx").read_text(encoding="utf-8")
