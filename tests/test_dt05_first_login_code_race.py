"""P120-u01 E7 (s06 round 10): two processes that start at once must end with ONE first-login code — in the file and in
the database. The process that loses the race reads the winner's code instead of writing its own over it (O_EXCL, not
O_TRUNC). The race is made deterministic: the other process «wins» right before this one opens the file. tmp_path only."""

import os

import pytest

from kaare_core.users import store

WINNER = "135792"


@pytest.fixture
def users(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "users" / "users.db")
    real_open = os.open

    def racing_open(path, flags, *a, **k):
        if str(path).endswith(store.FIRST_LOGIN_CODE_NAME) and not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:  # the other process got there first
                fh.write(WINNER + "\n")
        return real_open(path, flags, *a, **k)

    monkeypatch.setattr(store.os, "open", racing_open)
    return tmp_path / "users"


def test_the_loser_of_the_race_uses_the_winner_s_code(users):
    assert store._first_login_code() == WINNER
    assert (users / store.FIRST_LOGIN_CODE_NAME).read_text().strip() == WINNER


def test_a_fresh_install_racing_ends_with_one_code_in_file_and_db(users):
    store.init_db()
    conn = store._get_conn()
    try:
        pin_hash = conn.execute("SELECT pin_hash FROM users WHERE username='admin'").fetchone()["pin_hash"]
    finally:
        conn.close()
    assert store.verify_pin(WINNER, pin_hash)
