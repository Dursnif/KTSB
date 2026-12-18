"""A brand-new install starts with an empty configs/: `scripts/migrate_configs.py` runs first (docker_entrypoint.sh, `set -e`)
and makes every config file from the templates. So nothing it imports may need a config file already.

After that every service module must import from the new install's own root: no path into another install (`/kaare`),
no network at import. In the house, a chain of imports once made the migration need models.yaml before it could make it
(config_migrations → … → kaare_core.config); every step was harmless alone, and no test ran the script from an empty folder."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _python(home: Path, *args: str) -> subprocess.CompletedProcess:
    inherited = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p) != ROOT]
    env = {**os.environ, "KTSB_HOME": str(home), "PYTHONPATH": os.pathsep.join([*inherited, str(ROOT)])}
    return subprocess.run([sys.executable, "-B", *args], cwd=home, env=env, capture_output=True, text=True, timeout=120, check=False)


def _new_install(tmp_path: Path) -> Path:
    home = tmp_path / "ktsb"
    (home / "configs").mkdir(parents=True)
    shutil.copytree(ROOT / "configs_default", home / "configs_default")
    return home


def test_the_migration_script_fills_an_empty_configs_folder(tmp_path):
    home = _new_install(tmp_path)
    r = _python(home, str(ROOT / "scripts" / "migrate_configs.py"))
    assert r.returncode == 0, r.stderr[-1500:]
    shipped = {p.relative_to(home / "configs_default") for p in (home / "configs_default").rglob("*") if p.is_file()}
    made = {p.relative_to(home / "configs") for p in (home / "configs").rglob("*") if p.is_file()}
    assert shipped - made == set()
    assert yaml.safe_load((home / "configs" / "models.yaml").read_text(encoding="utf-8"))
    again = _python(home, str(ROOT / "scripts" / "migrate_configs.py"))  # the next start finds nothing to do
    assert again.returncode == 0 and "up to date" in again.stdout
    assert _python(home, "-c", "import kaare_core.config").returncode == 0  # and KTSB can read its settings


def test_the_migration_never_imports_the_live_config(tmp_path):
    """kaare_core.config needs the files the migration makes — and in Docker it starts the migration itself at import."""
    r = _python(_new_install(tmp_path), "-c",
                "import sys, kaare_core.config_migrations; print('kaare_core.config' in sys.modules)")
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout.strip() == "False"


# The programs a start runs (systemd units / compose services that use the main venv), imported after the first migration.
SERVICES = ["kaare_core.config", "kaare_api", "kaare_ha_gateway", "kaare_argus", "kaare_nightjob", "kaare_night_runner",
            "kaare_night_sequence", "kaare_reflection", "kaare_dev_meeting", "kaare_miss_kare_nightjob", "kaare_warmup",
            "kaare_fastpath", "kaare_inner_voices"]
GUARDED_IMPORT = r"""
import importlib, os, sys
FORBIDDEN = tuple(f"/kaare/{d}" for d in ("configs", "state", "logs", "runtime", "data", "argus_inbox"))
def hook(event, args):
    if event in ("socket.connect", "socket.sendto"):
        raise ConnectionRefusedError("no network at import")
    if event in ("open", "os.mkdir", "os.listdir", "os.scandir", "sqlite3.connect") and isinstance(args[0], (str, bytes, os.PathLike)):
        p = os.path.abspath(os.fsdecode(args[0]))
        if any(p == f or p.startswith(f + "/") for f in FORBIDDEN):
            print(f"REACHED {event} {p}", flush=True)
            raise PermissionError(f"another install was reached: {p}")
sys.addaudithook(hook)
bad = 0
for m in sys.argv[1].split(","):
    try:
        importlib.import_module(m)
    except BaseException as e:
        bad += 1
        print(f"FAILED {m}: {type(e).__name__}: {e}"[:600], flush=True)
os._exit(1 if bad else 0)
"""


def test_after_the_first_migration_every_service_imports_from_the_new_root(tmp_path):
    home = _new_install(tmp_path)  # no state/, logs/ or runtime/ yet: bare metal has no entrypoint that makes them
    assert _python(home, str(ROOT / "scripts" / "migrate_configs.py")).returncode == 0
    # each service is its own process: one module must not lean on a folder another one happened to make first
    # (own copy of the fresh install each, so the parallel starts cannot make folders for each other)
    inherited = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p) != ROOT]
    procs = {}
    for m in SERVICES:
        own = shutil.copytree(home, tmp_path / f"home_{m}")
        env = {**os.environ, "KTSB_HOME": str(own), "PYTHONPATH": os.pathsep.join([*inherited, str(ROOT)])}
        procs[m] = subprocess.Popen([sys.executable, "-B", "-c", GUARDED_IMPORT, m], cwd=own, env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = {m: p.communicate(timeout=180)[0] for m, p in procs.items()}
    failed = {m: o[-1500:] for m, o in out.items() if procs[m].returncode != 0 or "REACHED" in o}
    assert failed == {}, "\n\n".join(f"### {m}\n{o[-700:]}" for m, o in failed.items())
