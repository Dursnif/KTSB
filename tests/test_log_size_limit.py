"""The ordinary logs in logs/ have a size limit (storage_limits.logs_mb, GUI: Settings → Logs/Storage): nothing is cut
for being old; when the managed logs together pass the limit, each keeps its newest whole lines and the oldest go.
v1.11.1 had none — route_decisions, tool_calls, llm_calls and metrics_requests grow with every turn and request."""

import asyncio
import logging

import pytest

import kaare_night_sequence as ns
from kaare_core.storage import budget, limits, log_limits

MB = limits.MB


@pytest.fixture
def logs(tmp_path, monkeypatch):
    d = tmp_path / "logs"
    d.mkdir()
    monkeypatch.setattr(log_limits, "LOG_DIR", d)
    return d


def _fill(path, n, size=100):
    with open(path, "w", encoding="utf-8") as f:
        for i in range(n):
            f.write(f"{i:08d} " + "x" * (size - 10) + "\n")


def _first_last(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    return int(lines[0].split()[0]), int(lines[-1].split()[0]), len(lines)


def test_over_the_limit_the_oldest_lines_go_and_the_newest_stay(logs, monkeypatch):
    monkeypatch.setattr(limits, "get_mb", lambda key: 1 if key == "logs_mb" else limits.DEFAULTS_MB[key])
    _fill(logs / "route_decisions.log", 12_000)  # 1.2 MB
    _fill(logs / "tool_calls.log", 8_000)  # 0.8 MB
    _fill(logs / "audit.log", 3_000)  # not managed: never cut here
    audit_before = (logs / "audit.log").read_bytes()
    rep = log_limits.run_retention()
    managed = sum((logs / n).stat().st_size for n in ("route_decisions.log", "tool_calls.log"))
    assert managed <= 1 * MB
    for name, n in (("route_decisions.log", 12_000), ("tool_calls.log", 8_000)):
        first, last, count = _first_last(logs / name)
        assert last == n - 1 and first == n - count  # a contiguous newest tail: only the oldest lines went
        assert first > 0
    assert (logs / "audit.log").read_bytes() == audit_before
    assert rep["total_after"] <= rep["limit_bytes"]


def test_under_the_limit_or_off_nothing_is_touched(logs, monkeypatch):
    _fill(logs / "llm_calls.log", 5_000)
    before = (logs / "llm_calls.log").read_bytes()
    for mb in (1, 0):
        monkeypatch.setattr(limits, "get_mb", lambda key, mb=mb: mb if key == "logs_mb" else limits.DEFAULTS_MB[key])
        log_limits.run_retention()
        assert (logs / "llm_calls.log").read_bytes() == before


def test_a_handler_that_holds_the_file_keeps_writing_into_it(logs, monkeypatch):
    """The gateway and the night jobs keep their log open: the cut must be in place, not a new file under the old name."""
    monkeypatch.setattr(limits, "get_mb", lambda key: 1 if key == "logs_mb" else limits.DEFAULTS_MB[key])
    path = logs / "kaare_ha_gateway.log"
    _fill(path, 20_000)
    handler = logging.FileHandler(path, encoding="utf-8")
    lg = logging.getLogger("test_log_size_limit")
    lg.addHandler(handler)
    lg.propagate = False
    try:
        inode = path.stat().st_ino
        log_limits.run_retention()
        lg.warning("written after the cut")
        handler.flush()
        assert path.stat().st_ino == inode
        assert path.read_text(encoding="utf-8").endswith("written after the cut\n")
        assert path.stat().st_size <= 1 * MB + 100
    finally:
        lg.removeHandler(handler)
        handler.close()


def test_the_logs_class_has_a_control_in_the_storage_page():
    cls = next(c for c in budget.classes() if c.key == "logs")
    assert cls.get_limit is not None and cls.set_limit is not None
    assert cls.get_limit() == float(limits.get_mb("logs_mb"))


def test_the_night_sequence_runs_the_step(logs, monkeypatch):
    monkeypatch.setattr(limits, "get_mb", lambda key: 1 if key == "logs_mb" else limits.DEFAULTS_MB[key])
    _fill(logs / "metrics_requests.log", 15_000)
    rep = asyncio.run(ns._run_log_retention())
    assert rep["total_after"] <= 1 * MB


def test_the_night_sequence_s_storage_steps_bring_logs_under_the_limit(logs, monkeypatch):
    """Behaviour, as the night runs it: run_sequence() with only its storage steps (`*retention`) executed. v1.11.1 had no
    step for logs/ — the file stayed as big; now the managed logs end under the limit with the newest lines kept."""
    monkeypatch.setattr(limits, "get_mb", lambda key: 1 if key == "logs_mb" else limits.DEFAULTS_MB.get(key, 0))
    if hasattr(ns, "log_limits"):
        monkeypatch.setattr(ns.log_limits, "LOG_DIR", logs)
    ran = []

    async def only_storage(name, coro, timeout):
        if name.endswith("retention"):
            ran.append(name)
            await coro
        else:
            coro.close()
        return True

    monkeypatch.setattr(ns, "_step", only_storage)
    monkeypatch.setattr(ns.lovdata_adapter, "config", lambda: {"enabled": False})
    monkeypatch.setattr(ns.knowledge_reflection, "should_run", lambda: False)
    monkeypatch.setattr(ns, "_reflection_enabled", lambda s: False)
    monkeypatch.setattr(ns, "_dev_meeting_enabled", lambda s: False)
    path = logs / "route_decisions.log"
    _fill(path, 30_000)  # 3 MB
    asyncio.run(ns.run_sequence())
    assert "raw_log_retention" in ran
    assert path.stat().st_size <= 1 * MB
    first, last, count = _first_last(path)
    assert last == 29_999 and first == 30_000 - count
