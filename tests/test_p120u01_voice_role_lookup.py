"""P120-u01 E4 — the voice bridge asks the one decision with the caller's real role and VPN access.

`access` reads both from the user store; the bridge runs in its own environment (the voice venv / the kaare-voice image),
which has no bcrypt or crypto packages. Found 2026-12-18: there the store did not import, every caller became «stranger,
local only», and a full-access user on VPN could no longer make a speaker announce. Reading a role is plain SQLite.

Voice venv only (needs `wyoming`, as test_p138_wyoming_server); run with
`PYTHONPATH=<tree>:<voice pytest env>/lib services/voice/venv/bin/python -m pytest …`.
"""

import sqlite3

import pytest

pytest.importorskip("wyoming")


def test_the_user_store_imports_in_the_bridge_environment():
    from kaare_core.users import store  # noqa: F401, PLC0415 — the import itself is the test


def test_the_bridge_reads_the_callers_real_role_and_vpn_access(tmp_path, monkeypatch):
    from kaare_core import access  # noqa: PLC0415 — after the voice-venv skip
    from kaare_core.users import store  # noqa: PLC0415 — the store's import is what is under test

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users.db")
    # The table as the API made it — not store.init_db(): on an empty database that makes the first admin, which needs
    # a hash (bcrypt) on purpose; the bridge only reads.
    with sqlite3.connect(tmp_path / "users.db") as c:  # a row as the API wrote it (the PIN hash is not read here)
        c.executescript(store._SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(users)")}
        row = {"username": "anna", "display_name": "Anna", "role": "admin", "pin_hash": "x", "vpn_access": "full_access",
               "created_at": "2026-12-18T00:00:00+00:00"}
        row = {k: v for k, v in row.items() if k in cols}
        c.execute(f"INSERT INTO users ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    assert access._role_of("anna") == ("admin", "full_access")
