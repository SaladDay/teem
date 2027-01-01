"Calls that nobody waits for any more are paused, not lost."
import asyncio
import json
import os
import signal
import time
from contextlib import suppress

import pytest
from pretend import Call, Pretend, go, rows, submit, until

from teem import Agent, GaveUp, Shared, gather, look, scope, start, task, tool

h = Pretend("test_cancel")


class Club(Shared):
    "Knows who is here."

    def __init__(self):
        self.log = []

    def joined(self, who):
        self.log.append(f"+{who}")

    def left(self, who):
        self.log.append(f"-{who}")

    @tool
    def hire(self, part: str) -> str:
        "Let a worker build a part."
        return start(Worker.build, part)


class Worker(Agent):
    harness = h
    uses = [Club]

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Planner(Worker):
    pass


@pytest.fixture
def slow():
    "While this is not empty, whoever is told to build something slow takes very long. The others are done at once."
    slow = ["slow"]

    @h.plays
    async def brain(t):
        if "slow" in t.heard and slow:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "slow built" if "slow" in t.heard else "quick built")

    return slow


def open_calls(folder) -> int:
    return len(rows(folder, "select id from calls where state='open'"))


async def cancelled(call):
    call.cancel()
    with suppress(asyncio.CancelledError):
        await call


def test_the_first_of_many_wins_and_the_others_stop(tmp_path, slow):
    async def flow():
        club = Club()
        with scope(club):
            calls = [asyncio.create_task(Worker().build(p)) for p in ("slow 1", "quick", "slow 2")]
            await until(lambda: len(h.working) >= 2)
            for first in asyncio.as_completed(calls):
                result = await first
                break
            for c in calls:
                await cancelled(c)
            await until(lambda: len(club.log) == 6 and not h.working)
            assert sorted(club.log) == sorted(f"{x}worker-{i}" for x in "+-" for i in (1, 2, 3))
            h.peak = 0
            assert await gather(*(Worker().build(f"{i}") for i in range(9))) == ["quick built"] * 9
            assert h.peak <= 3
        return result

    assert go(flow(), tmp_path, at_once=3) == "quick built"
    assert open_calls(tmp_path) == 2 == [a.state for a in look(tmp_path).agents].count("dropped")
    assert rows(tmp_path, "select name from agents where state in ('working', 'queued')") == []


def test_one_cancelled_while_in_line_never_starts(tmp_path, slow):
    async def flow():
        with scope(Club()):
            calls = [asyncio.create_task(Worker().build(p)) for p in ("slow 1", "slow 2")]
            await until(lambda: len(rows(tmp_path, "select name from agents where state='queued'")) == 1 and h.working)
            for c in reversed(calls):
                await cancelled(c)
            return await Worker().build("quick")

    assert go(flow(), tmp_path, at_once=1) == "quick built"
    assert h.count("started") == 2


def test_gather_stops_the_others_on_the_first_error(tmp_path):
    club, working = Club(), asyncio.Event()

    @h.plays
    async def brain(t):
        if "slow" in t.heard:
            working.set()
            await asyncio.sleep(60)
        await working.wait()
        return "ok" if t.results else Call("give_up", {"reason": "no"})

    async def flow():
        with scope(club):
            with pytest.raises(GaveUp):
                await gather(Worker().build("slow"), Worker().build("quick"))
            await until(lambda: not h.working and len(club.log) == 4)

    go(flow(), tmp_path)
    assert [r["state"] for r in rows(tmp_path, "select state from calls order by args")] == ["gaveup", "open"]


def test_leaving_a_scope_pauses_what_is_open_inside(tmp_path, slow):
    club = Club()

    async def flow():
        with scope(club):
            call = asyncio.create_task(Worker().build("slow"))
            await until(lambda: h.working)
        await until(lambda: not h.working and club.log == ["+worker-1", "-worker-1"])
        await cancelled(call)

    go(flow(), tmp_path)
    assert open_calls(tmp_path) == 1


def test_a_cancelled_call_is_taken_up_again_in_the_same_run(tmp_path, slow):
    club = Club()

    async def flow():
        with scope(club):
            call = asyncio.create_task(Worker().build("slow"))
            await until(lambda: h.working)
            await cancelled(call)
            slow.clear()
            return await Worker().build("slow")

    assert go(flow(), tmp_path) == "slow built"
    assert [r["name"] for r in rows(tmp_path, "select name from agents")] == ["worker-1"]
    assert club.log == ["+worker-1", "-worker-1"] * 2


def test_a_cancelled_call_is_taken_up_again_in_the_next_run(tmp_path, slow):
    async def flow():
        with scope(Club()):
            call = asyncio.create_task(Worker().build("slow"))
            if slow:
                await until(lambda: h.working)
                return await cancelled(call)
            return await call

    go(flow(), tmp_path)
    slow.clear()
    assert go(flow(), tmp_path) == "slow built"
    assert len(rows(tmp_path, "select name from agents")) == 1 and open_calls(tmp_path) == 0


def test_cancelling_a_planner_pauses_its_jobs(tmp_path):
    slow = True

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            if slow:
                await asyncio.sleep(60)
            return "ok" if t.results else submit("build", "part built")
        if not t.answers("hire"):
            return Call("club_hire", {"part": "one"})
        return submit("build", "all built") if "part built" in t.heard and not t.results else "ok"

    async def flow():
        nonlocal slow
        club = Club()
        with scope(club):
            call = asyncio.create_task(Planner().build("garden"))
            await until(lambda: h.working == ["worker-1"])
            await cancelled(call)
            await until(lambda: not h.working and sorted(club.log) == ["+planner-1", "+worker-1", "-planner-1", "-worker-1"])
            slow = False
            return await Planner().build("garden")

    assert go(flow(), tmp_path) == "all built"
    assert len(rows(tmp_path, "select name from agents")) == 2 and len(rows(tmp_path, "select id from jobs")) == 1


@pytest.mark.parametrize("how", ["ctrl-c", "error"])
def test_when_the_run_ends_early_nobody_leaves_and_all_stays_open(tmp_path, slow, how):
    async def flow():
        club = Club()
        with scope(club):
            call = asyncio.create_task(Worker().build("slow"))
            if slow:
                await until(lambda: h.working)
                if how == "error":
                    raise ArithmeticError
                os.kill(os.getpid(), signal.SIGINT)
            await call
        return club.log

    with pytest.raises(KeyboardInterrupt if how == "ctrl-c" else ArithmeticError):
        go(flow(), tmp_path)
    assert open_calls(tmp_path) == 1
    slow.clear()
    assert go(flow(), tmp_path) == ["+worker-1", "-worker-1"]
    assert len(rows(tmp_path, "select name from agents")) == 1


class Slow(Shared):
    "Takes its time."

    def __init__(self):
        self.inside, self.line, self.done = "", [], 0

    @tool
    async def enter(self):
        "Go in."
        await asyncio.sleep(.2)
        self.inside = "somebody"

    @tool
    async def queue(self):
        "Stand in line."
        self.line.append(1)
        try:
            await asyncio.sleep(60)
        finally:
            self.line.pop()

    @tool
    def begin(self):
        "Start ticking."
        start(tick)


ticks = []


async def tick():
    while True:
        ticks.append(1)
        await asyncio.sleep(.01)


class Guest(Agent):
    harness = h
    uses = [Slow]

    @task
    async def stay(self) -> str:
        "Stay."


def test_a_result_is_refused_while_another_tool_is_at_work(tmp_path):
    h.plays(lambda t: "ok" if any("Accepted" in r for r in t.results[-1:]) else [Call("slow_enter"), submit("stay", "x")] if not t.results else submit("stay", "x"))

    async def flow():
        with scope(s := Slow()):
            return await Guest().stay(), s.inside
    assert go(flow(), tmp_path) == ("x", "somebody")
    assert "still at work" in rows(tmp_path, "select result from calls") [0]["result"] or rows(tmp_path, "select count(*) n from calls")[0]["n"] == 1


def test_tools_of_a_call_that_is_over_are_cancelled(tmp_path):
    h.plays(lambda t: Call("slow_queue"))

    async def flow():
        with scope(s := Slow()):
            t = asyncio.create_task(Guest().stay())
            await until(lambda: s.line)
            t.cancel()
            await until(lambda: not s.line)
            return s.line
    assert go(flow(), tmp_path) == []


def test_an_error_ends_the_run_at_once_although_a_tool_is_at_work(tmp_path):
    h.plays(lambda t: Call("slow_queue"))
    began = time.monotonic()

    async def flow():
        with scope(s := Slow()):
            t = asyncio.create_task(Guest().stay())
            await until(lambda: s.line)
            raise RuntimeError("enough", t)
    with pytest.raises(RuntimeError, match="enough"):
        go(flow(), tmp_path)
    assert time.monotonic() - began < 5


def test_the_same_instance_can_be_asked_again_after_a_timeout(tmp_path, slow):
    async def flow():
        w = Worker()
        with scope(Club()):
            with suppress(TimeoutError):
                async with asyncio.timeout(.3):
                    await w.build("slow")
            slow.clear()
            return await w.build("slow")
    assert go(flow(), tmp_path) == "slow built"
    assert len(rows(tmp_path, "select id from calls")) == 1


def test_leaving_a_scope_stops_calls_in_line_and_jobs_of_the_flow(tmp_path, slow):
    async def bad():
        await asyncio.sleep(.2)
        raise ValueError("no")

    async def flow():
        w = Worker()
        with suppress(ValueError), scope(Club(), s := Slow()):
            s.begin()
            await asyncio.gather(w.build("slow one"), w.build("slow two"), bad())
        n, said = len(ticks), h.count("say")
        await asyncio.sleep(.3)
        return len(ticks) - n, h.count("say") - said
    assert go(flow(), tmp_path) == (0, 0)


def test_ctrl_c_while_the_last_words_are_said_still_closes_everything(tmp_path):
    @h.plays
    async def brain(t):
        if t.results:
            await asyncio.sleep(30)
        return submit("build", "x")

    async def flow():
        with scope(Club()):
            r = await Worker().build("x")
        asyncio.get_running_loop().call_later(.3, os.kill, os.getpid(), signal.SIGINT)
        return r
    assert go(flow(), tmp_path) == "x"
    assert h._heard is None and json.loads(rows(tmp_path, "select v from meta where k='state'")[0]["v"]) == "done"


def test_an_instance_has_gone_on_when_its_first_call_is_stopped(tmp_path):
    "In the second run a copy of the agent does the first one, while the instance has the name of the one that did the other."
    h.plays(lambda t: (submit("build", "quick") if "quick" in t.said else Call("wait", {"reason": "for ever"})) if not t.results else "ok")

    async def main():
        w = Worker(uses=[])
        with scope(Club()):
            slow = asyncio.ensure_future(w.build("slow"))
            await until(lambda: rows(tmp_path, "select 1 from agents where state='waiting'"))
            quick = asyncio.ensure_future(w.build("quick"))
            await asyncio.sleep(.3)
            slow.cancel()
            return await quick
    for _ in range(3):
        assert go(main(), tmp_path, limit=10) == "quick"
    assert [r["agent"] for r in rows(tmp_path, "select agent from calls where agent!='' order by id")] == ["worker-2", "worker-1"]
