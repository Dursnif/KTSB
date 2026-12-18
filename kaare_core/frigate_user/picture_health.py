"""DT05-s02: how many events wanted a picture and got none, per camera and cause — counted on reading.

A missing picture is a fact about the PIPE (Frigate dropped the event, a recording hole, a timeout), never an answer:
it is no weight, no answer row, and the question is not offered (questions._pictured). The pipe writes the cause on the
event row (`check["no_picture"]`: recording_gap · event_404 · no_snapshot · timeout · unreadable · error); this module
only counts those rows, so the dev slot / morning report can see which camera loses pictures and why. No table of its
own, no RAM counter — one read of the stored events when a report asks.
"""

from __future__ import annotations

import logging
import time

from kaare_core.frigate_user import store
from kaare_core.tools.i18n import t

log = logging.getLogger(__name__)


def no_picture_counts(since: float, until: float | None = None) -> dict[str, dict[str, int]]:
    """{camera: {cause: n}} for events in [since, until] whose wanted picture is missing; {} when none or the events
    cannot be read (logged, never raises)."""
    until = time.time() if until is None else until
    try:
        events = store.events_between(since, until)
    except Exception as e:
        log.info("[FRIGATE_PICTURE] events unreadable (%s)", type(e).__name__)
        return {}
    out: dict[str, dict[str, int]] = {}
    for ev in events:
        cause = (ev.check or {}).get("no_picture")
        if not cause:
            continue
        per_cam = out.setdefault(ev.camera or "?", {})
        per_cam[str(cause)] = per_cam.get(str(cause), 0) + 1
    return out


def _n(v) -> int:
    try:
        return max(int(v), 0)
    except (TypeError, ValueError):
        return 0


def _camera_name(camera: str, display) -> str:
    try:
        if display is None:
            # PLC0415: camera_names pulls in the plugin hub (absent in a slim install) — only the report needs it,
            # and without it the camera ID is shown
            from kaare_core import camera_names  # noqa: PLC0415

            display = camera_names.display
        return str(display(camera) or camera)
    except Exception:
        return camera


def morning_lines(counts: dict | None, lang: str, display=None) -> list[str]:
    """The morning report's block (code-built, no LLM): a heading and one line per camera, most missing first —
    «- <camera>: <n> (<cause> <n>, …)». [] when nothing is missing (no news = no line). Never raises."""
    rows = []
    for cam, causes in (counts or {}).items() if isinstance(counts, dict) else []:
        if not isinstance(causes, dict):
            continue
        per = {str(c): _n(v) for c, v in causes.items() if _n(v) > 0}
        if per:
            rows.append((sum(per.values()), str(cam), per))
    if not rows:
        return []
    out = [t("picture_report_h", lang)]
    for total, cam, per in sorted(rows, key=lambda r: (-r[0], r[1])):
        words = ", ".join(
            f"{_cause_word(c, lang)} {n}"
            for c, n in sorted(per.items(), key=lambda x: (-x[1], x[0]))
        )
        out.append(
            t("picture_report_line", lang, camera=_camera_name(cam, display), n=total, causes=words)
        )
    out.append("")
    return out


def _cause_word(cause: str, lang: str) -> str:
    key = f"picture_cause_{cause}"
    word = t(key, lang)
    return cause if not word or word == key else word
