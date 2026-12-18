"""DT05 (README check s07): docker-compose.dev.yml is an overlay — every service it names must exist in
docker-compose.yml. Before, it named `kaare-memory-embed` while the main file has `kaare-semantic-embed`, so the dev
overlay made an EXTRA service with the image's default command (the API) on the same state folder.
Reads the two files only; nothing is started."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _services(name: str) -> set[str]:
    return set((yaml.safe_load((ROOT / name).read_text(encoding="utf-8")) or {}).get("services") or {})


def test_the_dev_overlay_adds_no_service_of_its_own():
    extra = _services("docker-compose.dev.yml") - _services("docker-compose.yml")
    assert not extra, f"services only in the dev overlay: {sorted(extra)}"


def test_the_gpu_overlay_adds_no_service_of_its_own():
    extra = _services("docker-compose.gpu.yml") - _services("docker-compose.yml")
    assert not extra, f"services only in the GPU overlay: {sorted(extra)}"
