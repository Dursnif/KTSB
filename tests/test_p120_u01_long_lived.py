"""s06 round 11 — a long-lived task (Jang's loop, the night sequence's steps, the timer loop) sets a context per cycle. Outside
text in one cycle must not carry into the next: each cycle starts on «house», and leaves the task as it found it."""

import asyncio

import kaare_night_sequence as ns
from kaare_core import access
from kaare_core import reflection_loop as rl


def test_two_jang_cycles_in_one_task_each_start_at_home(tmp_path, monkeypatch):
    thoughts = tmp_path / "inner_thoughts.txt"
    thoughts.write_text("a thought\n", encoding="utf-8")
    monkeypatch.setattr(rl, "_INNER_THOUGHTS_PATH", thoughts)
    seen = []

    def read_tail(path):
        seen.append(access.current().origin)
        access.observe("web_search")  # this cycle brought outside text in
        raise RuntimeError("test: stop the cycle here")

    monkeypatch.setattr(rl, "_read_inner_tail", read_tail)

    async def two_cycles():
        await rl._run_jang_reflection()
        await rl._run_jang_reflection()
        return access.current()

    after = asyncio.run(two_cycles())
    assert seen == [access.ORIGIN_HOUSE, access.ORIGIN_HOUSE]
    assert after == access.STRICTEST or after.rid.startswith("rid-test-")  # the cycle left no context behind


def test_night_steps_one_after_another_each_start_at_home(monkeypatch):
    seen = []

    async def step_body():
        seen.append(access.current().origin)
        access.observe("camera")

    async def night():
        for name in ("one", "two", "three"):
            await ns._step(name, step_body(), 10)

    asyncio.run(night())
    assert seen == [access.ORIGIN_HOUSE] * 3


def test_entering_with_a_new_rid_starts_fresh():
    async def go():
        access.enter(access.make(rid="rid-a", user_id="kare", source="reflection"))
        access.observe("web_search")
        access.enter(access.make(rid="rid-b", user_id="kare", source="reflection"))
        return access.current().origin
    assert asyncio.run(go()) == access.ORIGIN_HOUSE
