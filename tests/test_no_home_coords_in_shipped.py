"""Rule 13: no shipped file may carry coordinates close to the household's own place (N54 coordinate-hint fix, 2026-12-01).

The household's place is read from the live, gitignored config through `config.get_settings()` (location.lat/lon) — it is never written
in this test, and a failure names only the file, never the value. On an install without a place set the test is skipped.
"""

import re
from pathlib import Path

import pytest

from kaare_core import config

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = [
    *sorted((ROOT / "frontend" / "src" / "locales").glob("*.json")),
    *sorted(p for p in (ROOT / "configs_default").rglob("*") if p.is_file() and p.suffix in (".yaml", ".yml", ".md", ".json")),
    *sorted(p for p in (ROOT / "docs").rglob("*.md") if p.is_file()),
    ROOT / "README.md",
]
NUMBER = re.compile(r"(?<![\d.])-?\d{1,3}\.\d{2,}(?![\d.])")
NEAR_DEG = 0.05  # ~5 km in latitude — anything this close is the household's area


def _near(values: list[float], target: float) -> bool:
    return any(abs(v - target) <= NEAR_DEG for v in values)


def _home_coords() -> tuple[float, float] | None:
    """The household's place from settings (location.lat/lon); None when unset, invalid or the template's 0,0."""
    loc = (config.get_settings() or {}).get("location") or {}
    try:
        lat, lon = float(loc.get("lat")), float(loc.get("lon"))
    except (TypeError, ValueError):
        return None
    if (lat, lon) == (0.0, 0.0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def test_no_shipped_file_carries_the_household_coordinates():
    home = _home_coords()
    if home is None:
        pytest.skip("no household place set on this install")
    lat, lon = home
    hits = []
    for path in SHIPPED:
        if not path.exists():
            continue
        values = [float(m) for m in NUMBER.findall(path.read_text(encoding="utf-8", errors="ignore"))]
        if _near(values, lat) and _near(values, lon):
            hits.append(str(path.relative_to(ROOT)))
    assert not hits, f"shipped files with coordinates near the household's place: {hits}"
