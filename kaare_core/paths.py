"""
The KTSB root.

`ktsb_root()` = `KTSB_HOME` when set, else the folder that holds the `kaare_core` package — `/kaare` in the
house and in the Docker image (WORKDIR /kaare, COPY . .), whatever path a stranger cloned to.
"""

from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_PARENT = Path(__file__).resolve().parents[1]


def ktsb_root() -> Path:
    """The KTSB install root: `KTSB_HOME` if set, else the parent of the kaare_core package."""
    home = os.environ.get("KTSB_HOME", "").strip()
    return Path(home).resolve() if home else _PACKAGE_PARENT
