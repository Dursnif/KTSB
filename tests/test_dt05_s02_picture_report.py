"""DT05-s02 — the morning report says how many camera events got no picture last night, per camera and cause.

`picture_health.no_picture_counts()` (DT05-s02 no_picture) had no reader (built ≠ wired). Now, as P177 did with the Shadow
block: the dev slot's report step reads the last 24 h, and `build_report` adds a short code-built block — only when the
count is > 0 (no news = no line). No LLM, no user text; camera names from the one accessor; nb/en/de.
"""

import inspect
from datetime import UTC, datetime, timedelta

from kaare_core.dev_slot import steps
from kaare_core.frigate_user import picture_health
from kaare_core.tools.i18n import _T, t

BASE = {"date": "2026-12-12", "lang": "nb", "summary_text": "x", "findings": [], "notes": {}, "proposals": []}
COUNTS = {"inngang": {"recording_gap": 2, "timeout": 1}, "nord": {"event_404": 1}}


def _names(cam: str) -> str:
    return {"inngang": "Inngang", "nord": "Nord"}.get(cam, cam)


def test_no_lines_when_nothing_is_missing():
    assert picture_health.morning_lines({}, "nb") == []
    assert picture_health.morning_lines(None, "nb") == []
    assert picture_health.morning_lines({"inngang": {}}, "nb") == []


def test_lines_per_camera_with_cause_words_biggest_first():
    lines = picture_health.morning_lines(COUNTS, "nb", display=_names)
    assert lines[0] == t("picture_report_h", "nb") and lines[-1] == ""
    body = lines[1:-1]
    assert len(body) == 2 and body[0].startswith("- Inngang") and body[1].startswith("- Nord")
    assert "3" in body[0] and t("picture_cause_recording_gap", "nb") in body[0] and t("picture_cause_timeout", "nb") in body[0]
    assert t("picture_cause_event_404", "nb") in body[1]


def test_unknown_cause_and_bad_rows_never_raise():
    lines = picture_health.morning_lines({"x": {"strange": 2, "timeout": "nan"}, "y": "bad"}, "en", display=str)
    assert lines and "strange" in "\n".join(lines)


def test_display_failure_falls_back_to_the_id():
    def boom(_cam):
        raise RuntimeError("names unavailable")
    assert "- inngang" in "\n".join(picture_health.morning_lines(COUNTS, "en", display=boom))


def test_report_has_the_block_only_when_given_and_nonzero():
    head = t("picture_report_h", "nb")
    assert head not in steps.build_report(**BASE, b3={})
    assert head not in steps.build_report(**BASE, b3={"no_picture": {}})
    assert head in steps.build_report(**BASE, b3={"no_picture": COUNTS})


def test_report_step_reads_the_last_24_hours(monkeypatch):
    seen = {}

    def counts(since, until=None):
        seen["since"], seen["until"] = since, until
        return COUNTS
    monkeypatch.setattr(picture_health, "no_picture_counts", counts)
    now = datetime(2026, 12, 12, 3, 30, tzinfo=UTC)
    assert steps._no_picture_last_night(now) == COUNTS
    assert seen["since"] == (now - timedelta(hours=24)).timestamp() and seen["until"] == now.timestamp()


def test_report_step_wires_it():
    src = inspect.getsource(steps.run_b4)
    assert 'b3["no_picture"] = _no_picture_last_night(' in src


def test_i18n_keys_have_three_languages():
    keys = [k for k in _T if k.startswith(("picture_report_", "picture_cause_"))]
    assert {"picture_report_h", "picture_report_line"} <= set(keys)
    for cause in ("recording_gap", "event_404", "no_snapshot", "timeout", "unreadable", "error"):
        assert f"picture_cause_{cause}" in keys
    for k in keys:
        assert set(_T[k]) >= {"nb", "en", "de"}, k
