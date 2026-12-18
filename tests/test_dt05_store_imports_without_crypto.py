"""P120-u01 (DT05): the voice bridge reads a caller's role and VPN access from the user store. Its environment (the voice
venv / the kaare-voice image) has no bcrypt and no crypto packages (nacl, argon2, mnemonic), and gets none. The store
imports them only where it hashes or encrypts, so importing it and reading a user is plain SQLite there.
(`init_db()` belongs to the API: on an empty database it makes the first admin, which needs a hash.)

Voice venv only — run with `PYTHONPATH=<tree>:<a pytest env built for the voice venv>/lib
/kaare/services/voice/venv/bin/python -m pytest --noconftest <this file>`; in the main venv the packages exist, so the
test is skipped there."""

import importlib.util
import sqlite3

import pytest

if importlib.util.find_spec("bcrypt") is not None:
    pytest.skip("bcrypt is installed — this test is for the voice environment", allow_module_level=True)


def test_the_store_imports_and_reads_a_user_without_crypto_packages(tmp_path, monkeypatch):
    from kaare_core.users import store  # noqa: PLC0415 — the import itself is under test

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    with sqlite3.connect(tmp_path / "users.db") as c:  # the table as the API made it
        c.executescript(store._SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        row = {"username": "anna", "display_name": "Anna", "role": "admin", "pin_hash": "x", "vpn_access": "full_access",
               "created_at": "2026-12-18T00:00:00+00:00"}
        row = {k: v for k, v in row.items() if k in cols}
        c.execute(f"INSERT INTO users ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    user = store.get_user("anna")
    assert user["role"] == "admin" and user["vpn_access"] == "full_access"
