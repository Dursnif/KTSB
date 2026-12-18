"""Size limit for the ordinary logs in logs/ — settings.yaml `storage_limits.logs_mb` (GUI: Settings → Logs/Storage,
class «logs»; 0 = off). Nothing is cut for being old: when the managed logs together pass the limit, each file is cut to
its share of it (limit × its size / total, a little under — rotation.TRIM_TO), oldest whole lines first, so every log
keeps its newest RID trace. The night sequence runs `run_retention()` in a thread.

The cut is in place (the kept tail is written back from offset 0 and the file truncated), never a new file under the
old name: the gateway and the night jobs hold their log open with a logging FileHandler, which would otherwise go on
writing into a deleted file. Lines appended while the tail is copied are copied too, but a line written in the instant
between the last read and the truncate is lost (no lock across processes here).
audit.log and updater.log are not cut here.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from kaare_core.paths import ktsb_root
from kaare_core.storage import limits, rotation

log = logging.getLogger(__name__)

LOG_DIR = ktsb_root() / "logs"
MANAGED: tuple[str, ...] = (
    "route_decisions.log", "tool_calls.log", "llm_calls.log", "receipts.log", "enforcement.log", "tv_actions.log",
    "metrics_requests.log", "plex_events.log", "frigate_analysis.log", "notifications.log", "argus_delta.log",
    "kaare_tts_route.log", "kaare_ha_gateway.log", "kaare_nightjob.log", "night_sequence.log",
    "access.log",  # the one gate's decisions (P120-u01)
)
_CHUNK = 1024 * 1024


def cut_in_place(path: Path, keep_bytes: int) -> int:
    """Keep the newest whole lines of `path` within `keep_bytes` (the newest line always stays); returns bytes removed."""
    with open(path, "r+b") as f:
        size = f.seek(0, os.SEEK_END)
        if size <= keep_bytes:
            return 0
        start = size - keep_bytes
        f.seek(start)
        f.readline()  # drop the partial line: only whole lines are kept
        cut = f.tell()
        if cut >= size:  # the newest line alone is bigger than the share: it stays, nothing is cut
            return 0
        pos, out = cut, 0
        while True:  # copy forward in chunks; also picks up what was appended meanwhile
            f.seek(pos)
            chunk = f.read(_CHUNK)
            if not chunk:
                break
            f.seek(out)
            f.write(chunk)
            pos += len(chunk)
            out += len(chunk)
        f.truncate(out)
        f.flush()
        return pos - out


def run_retention() -> dict:
    """The night step: over the limit → every managed log cut to its share, oldest lines first. Never raises."""
    limit = limits.get_bytes("logs_mb")
    sizes: dict[str, int] = {}
    for name in MANAGED:
        try:
            sizes[name] = (LOG_DIR / name).stat().st_size
        except OSError:
            continue
    total = sum(sizes.values())
    report: dict = {"limit_bytes": limit, "total_before": total, "total_after": total, "cut": {}}
    if limit <= 0 or total <= limit:
        return report
    target = limit * rotation.TRIM_TO
    for name, size in sizes.items():
        share = int(target * size / total)
        try:
            removed = cut_in_place(LOG_DIR / name, share)
        except Exception as e:
            report["cut"][name] = {"error": str(e)}
            log.error("[LOG_LIMITS] %s: %s", name, e)
            continue
        if removed:
            report["cut"][name] = {"before": size, "removed": removed}
    after = 0
    for name in sizes:
        try:
            after += (LOG_DIR / name).stat().st_size
        except OSError:
            pass
    report["total_after"] = after
    return report
