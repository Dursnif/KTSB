"""N54 (T36 §D «SearXNG secret», owner decision 2026-12-01): a Docker install with an empty `SEARXNG_SECRET` ran
SearXNG with the placeholder from `docker/searxng/settings.yml` — the same known string on every stranger's machine.
Now the searxng service starts through `docker/searxng/ktsb_secret.sh`: a value the user set always wins and is never
touched; when it is empty, a random secret is made once, kept under `state/searxng/`, and reused on every later start.
The script is run here with `sh` against a tmp folder; the real SearXNG entrypoint is swapped for a stub that prints
the secret it was given."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "docker" / "searxng" / "ktsb_secret.sh"


@pytest.fixture
def run(tmp_path):
    stub = tmp_path / "entry.sh"
    stub.write_text('#!/bin/sh\necho "SECRET=$SEARXNG_SECRET ARGS=$*"\n')
    stub.chmod(0o755)
    secret_dir = tmp_path / "state_searxng"

    def _run(secret: str | None, *args: str) -> str:
        env = {"PATH": "/usr/bin:/bin", "KTSB_SEARXNG_ENTRYPOINT": str(stub), "KTSB_SEARXNG_SECRET_DIR": str(secret_dir)}
        if secret is not None:
            env["SEARXNG_SECRET"] = secret
        out = subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=10, check=True)
        return out.stdout.strip().splitlines()[-1]

    _run.dir = secret_dir
    return _run


def test_empty_secret_is_made_once_and_reused(run):
    first = run("")
    m = re.fullmatch(r"SECRET=([0-9a-f]{64}) ARGS=", first)
    assert m, first
    assert run("") == first and run(None) == first  # the same secret on every later start
    secret_file = run.dir / "secret"
    assert secret_file.read_text().strip() == m.group(1)
    assert oct(secret_file.stat().st_mode & 0o777) == "0o600"


def test_a_set_secret_always_wins_and_is_never_written(run):
    assert run("my-own-value", "--x") == "SECRET=my-own-value ARGS=--x"
    assert not (run.dir / "secret").exists()
    run("")  # a stored one exists now …
    assert run("my-own-value") == "SECRET=my-own-value ARGS="  # … and the user's value still wins


def test_compose_starts_searxng_through_the_script():
    svc = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]["searxng"]
    assert svc["entrypoint"] == ["/bin/sh", "/etc/searxng/ktsb_secret.sh"]
    assert "./state/searxng:/var/lib/ktsb-searxng" in svc["volumes"]
    assert svc["environment"]["SEARXNG_SECRET"] == "${SEARXNG_SECRET:-}"
