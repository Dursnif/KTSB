"""DT05 (README check s07): setup.sh and setup.ps1 pick COMPOSE_PROFILES by ONE rule — `full` (speech and search models
loaded at start) only when Docker can give the model a GPU of its own: NVIDIA on Windows (setup.ps1:210–215); NVIDIA,
AMD (ROCm) or an Intel Arc card on Linux. An Intel iGPU (a small machine) gets `medium`, as it does on Windows.

Runs the profile block of setup.sh itself in bash with the detected GPU set; nothing else of setup.sh runs."""

import subprocess
from pathlib import Path

import pytest

SETUP = (Path(__file__).resolve().parent.parent / "setup.sh").read_text(encoding="utf-8")
BLOCK = SETUP[SETUP.index("# Build COMPOSE_PROFILES value"):SETUP.index("# Update COMPOSE_PROFILES in .env")]


def _profiles(gpu_type: str, intel_type: str = "") -> str:
    script = f'GPU_TYPE="{gpu_type}"; INTEL_GPU_TYPE="{intel_type}"; OLLAMA_CHOICE="n"\n{BLOCK}\necho "$PROFILES"'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.strip()


@pytest.mark.parametrize(("gpu", "intel", "want"), [
    ("none", "", "medium"),
    ("nvidia", "", "full"),
    ("amd", "", "full"),
    ("intel", "intel-arc", "full"),
    ("intel", "intel-igpu", "medium"),
    ("nvidia", "intel-igpu", "full"),  # a discrete NVIDIA card next to the iGPU decides
])
def test_full_only_with_a_gpu_of_its_own(gpu, intel, want):
    assert _profiles(gpu, intel) == want
