"""P120-u01 E7 (main session's addition, DT05): an UPDATED install whose built-in admin still has the untouched public
first-start PIN 1234 (must change, no expiry — it was never used: the first login forces a new PIN) gets the one-time code
too at the next start; 1234 stops working and the code is logged once. An admin who chose a PIN notices nothing, and a
temporary PIN an admin gave (it carries an expiry) is not touched. users.db in tmp_path."""

import logging
import sqlite3

import pytest

from kaare_core.users import store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users" / "users.db")
    store.init_db()  # a fresh DB (E7: admin gets a code) …
    conn = sqlite3.connect(store.DB_PATH)
    conn.execute("UPDATE users SET pin_hash=? WHERE username='admin'", (store.hash_pin("1234"),))
    conn.commit()
    conn.close()  # … made into an install from before E7: the untouched admin/1234
    store.forget_first_login_code()
    return tmp_path


def _hash(name):
    conn = sqlite3.connect(store.DB_PATH)
    try:
        return conn.execute("SELECT pin_hash FROM users WHERE username=?", (name,)).fetchone()[0]
    finally:
        conn.close()


def test_untouched_1234_is_replaced_by_a_code_at_the_next_start(db, caplog):
    assert store.verify_pin("1234", _hash("admin"))
    with caplog.at_level(logging.WARNING):
        store.init_db()  # the next start after the update
    code = (db / "users" / "first_login_code").read_text().strip()
    assert not store.verify_pin("1234", _hash("admin"))
    assert store.verify_pin(code, _hash("admin")) and len(code) == 6
    assert sum(code in r.getMessage() for r in caplog.records) == 1  # logged once
    store.init_db()  # a third start changes nothing
    assert store.verify_pin(code, _hash("admin"))


def test_an_admin_who_chose_a_pin_notices_nothing(db):
    store.update_pin("admin", "582913")
    before = _hash("admin")
    store.init_db()
    assert _hash("admin") == before and not (db / "users" / "first_login_code").exists()


def test_a_temporary_pin_with_an_expiry_is_not_touched(db):
    conn = sqlite3.connect(store.DB_PATH)
    conn.execute("UPDATE users SET pin_expires_at='2099-01-01T00:00:00+00:00' WHERE username='admin'")
    conn.commit()
    conn.close()
    before = _hash("admin")
    store.init_db()
    assert _hash("admin") == before
