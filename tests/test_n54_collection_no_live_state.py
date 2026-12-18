"""N54 (kaare-23 2026-12-01): collecting the test files must not touch the house's state.

Four files import `kaare_api` at module top. That import runs `init_users_db()`, which connected to the LIVE
`/kaare/state/users/users.db` during collection — before any conftest fixture (the live-state guard) is active
(memory feedback_tests_can_touch_live_state). This test collects those files in a child pytest under a Python audit
hook that REFUSES (and records) every write-open / sqlite connect / mkdir under /kaare/state (reads allowed, as in
conftest's guard), so the check itself never
touches the house."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ["tests/test_p145_asgi_middleware.py", "tests/test_p144_quiet_journal.py",
         "tests/test_r6_access_security.py"]

CHILD = r'''
import os
import sys
LIVE = "/kaare/state/"
hits = []

def writes(event, args):
    if event != "open":
        return True  # a sqlite connect makes -wal/-shm sidecars; mkdir makes a folder
    mode, flags = (args[1] if len(args) > 1 else "r"), (args[2] if len(args) > 2 else 0)
    if isinstance(mode, str):
        return any(c in mode for c in "wax+")
    return bool(int(flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))  # reading is allowed, as in conftest's guard

def hook(event, args):
    if event in ("open", "sqlite3.connect", "os.mkdir") and args:
        p = str(args[0])
        if p.startswith(LIVE) and writes(event, args):
            hits.append(f"{event} {p}")
            raise PermissionError(f"N54 probe: {event} under the live state refused: {p}")

sys.addaudithook(hook)
import pytest
code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *sys.argv[1:]])
print("LIVE_HITS=" + repr(sorted(set(hits))))
print("EXIT=" + str(int(code)))
'''


def test_collecting_the_kaare_api_files_does_not_touch_live_state():
    out = subprocess.run([sys.executable, "-c", CHILD, *FILES], cwd=ROOT, capture_output=True, text=True,
                         timeout=300, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), "HOME": "/tmp"})
    lines = out.stdout.splitlines()
    hits = next((ln for ln in lines if ln.startswith("LIVE_HITS=")), "LIVE_HITS=<missing>")
    code = next((ln for ln in lines if ln.startswith("EXIT=")), "EXIT=<missing>")
    assert hits == "LIVE_HITS=[]", hits
    assert code == "EXIT=0", out.stdout[-3000:] + out.stderr[-2000:]
