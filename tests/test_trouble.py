"Failing turns, a dying server, and those who are not heard of for long. The clock is moved instead of waiting."
import asyncio
import sys
import time

import pytest
from pretend import Call, Pretend, TurnFailed, go, rows, settled, state, submit, until

from teem import Agent, GaveUp, Principle, Shared, caller, scope, start, task, tell, tool
from teem.harness import HarnessError

h = Pretend("test_trouble")


class Watch(Shared):
    def __init__(self):
        self.puts = []

    @tool
    def call(self, who: str, text: str) -> bool:
        "Tell somebody something."
        return tell(who, text)

    @tool
    def put(self, x: str) -> str:
        "Put something in; the server dies of it."
        self.puts.append(x)
        tell(caller(), "by the way")
        h.server_dies()
        return "kept"

    @tool
    async def look(self) -> str:
        "The server dies at the second look."
        self.puts.append("a look")
        if len(self.puts) == 2:
            h.server_dies()
            await asyncio.sleep(60)
        return f"look {len(self.puts)}"


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Watched(Worker):
    uses = [Watch]


class Clock:
    def __init__(self, patch):
        self.ahead, mono, wall = 0, time.monotonic, time.time
        patch.setattr(time, "monotonic", lambda: mono() + self.ahead)
        patch.setattr(time, "time", lambda: wall() + self.ahead)

    def forward(self, minutes: float):
        self.ahead += 60 * minutes

    async def through_trouble(self, folder, call):
        "Await a call. Whenever an agent is in trouble, time flies."
        call = asyncio.ensure_future(call)
        while not call.done():
            if rows(folder, "select name from agents where state='trouble'"):
                self.forward(11)
            await asyncio.sleep(.02)
        return await call


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def said(folder, kind) -> int:
    return len(rows(folder, "select id from messages where kind=?", kind))


def test_a_failed_turn_is_continued_after_a_minute(tmp_path, clock):
    @h.plays
    def brain(t):
        if len(t.users) == 1:
            raise TurnFailed("overloaded")
        return "ok" if t.results else submit("build", "done")

    async def flow():
        call = asyncio.create_task(Worker().build("door"))
        await until(lambda: state(tmp_path, "worker-1") == "trouble")
        clock.forward(.5)
        await asyncio.sleep(.2)
        assert h.count("started") == 1
        clock.forward(.6)
        return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


def test_a_long_outage_never_leads_to_giving_up(tmp_path, clock):
    fails = []

    @h.plays
    def brain(t):
        if len(fails) < 12:
            fails.append(t)
            raise TurnFailed("overloaded")
        return "ok" if t.results else submit("build", "done")

    async def flow():
        return await clock.through_trouble(tmp_path, Worker().build("door"))

    assert go(flow(), tmp_path) == "done"


def test_somebody_in_trouble_gives_the_slot_to_others(tmp_path, clock):
    @h.plays
    def brain(t):
        if "bad" in t.heard and len(t.users) == 1:
            raise TurnFailed("overloaded")
        return "ok" if t.results else submit("build", "done")

    async def flow():
        call = asyncio.create_task(Worker().build("bad"))
        await until(lambda: state(tmp_path, "worker-1") == "trouble")
        await Worker().build("good")
        return await clock.through_trouble(tmp_path, call)

    assert go(flow(), tmp_path, at_once=1) == "done"


def test_an_unknown_model_ends_the_run(tmp_path):
    @h.plays
    def brain(t):
        raise TurnFailed("no such model: typo", "provider.no-route", final="setup")

    async def flow():
        await Worker(model="p/typo").build("door")

    with pytest.raises(Exception, match="no such model: typo"):
        go(flow(), tmp_path)
    assert [r["state"] for r in rows(tmp_path, "select state from calls")] == ["open"]


def test_a_request_refused_three_times_is_given_up(tmp_path, clock):
    @h.plays
    def brain(t):
        raise TurnFailed("content policy", "provider.invalid-request", final="request")

    async def flow():
        with pytest.raises(GaveUp) as e:
            await clock.through_trouble(tmp_path, Worker().build("door"))
        return e.value.who

    assert go(flow(), tmp_path) == "worker-1"
    assert h.count("failed") == 3


@pytest.mark.parametrize("bad", ["before", "after"])
def test_a_message_whose_sending_failed_is_heard_once(tmp_path, clock, bad):
    heard = []

    @h.plays
    def brain(t):
        heard.append(t.heard)
        return "ok" if t.results else submit("build", "done")

    h.bad_says.append(bad)

    async def flow():
        return await clock.through_trouble(tmp_path, Worker().build("green door"))

    assert go(flow(), tmp_path) == "done"
    assert heard[-1].count("green door") == 1
    settled(tmp_path)


# the server dies


def test_whoever_was_in_a_turn_is_told_to_go_on_after_the_server_died(tmp_path):
    turns = []

    @h.plays
    async def brain(t):
        turns.append(t)
        if len(t.users) == 1:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        call = asyncio.create_task(Worker().build("door"))
        await until(lambda: turns)
        h.server_dies()
        return await call

    assert go(flow(), tmp_path) == "done"
    assert "door" in turns[-1].users[0] and len(turns[-1].users) == 2
    settled(tmp_path)


def test_whoever_was_waiting_has_its_tools_again_after_the_server_died(tmp_path):
    turns = []

    @h.plays
    def brain(t):
        turns.append(t)
        if t.results:
            return "ok"
        return submit("build", "woken") if "wake up" in t.said else Call("wait", {"reason": "a call"})

    async def flow():
        watch = Watch()
        with scope(watch):
            call = asyncio.create_task(Watched().build("door"))
            await until(lambda: state(tmp_path, "watched-1") == "waiting" and not h.working)
            h.server_dies()
            await until(lambda: h.count("lost"))
            await asyncio.sleep(.1)
            assert state(tmp_path, "watched-1") == "waiting" and len(turns) == 2
            watch.call("watched-1", "wake up")
            return await call

    assert go(flow(), tmp_path) == "woken"
    settled(tmp_path)


def test_whoever_was_done_when_the_server_died_is_not_told_to_go_on(tmp_path):
    turns = []

    @h.plays
    async def brain(t):
        turns.append(t)
        if t.results and len(t.users) == 1:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        w = Worker()
        await w.build("door")
        await until(lambda: len(turns) == 2)
        h.server_dies()
        await w.build("window")

    go(flow(), tmp_path)
    assert len(turns[-1].users) == 2 and said(tmp_path, "again") == 0
    settled(tmp_path)


@pytest.mark.parametrize("later", [0, .02, .03, .04, .06])
def test_the_server_dies_while_a_result_is_being_checked(tmp_path, later):
    checking, checked = asyncio.Event(), asyncio.Event()

    async def check(result):
        checking.set()
        await checked.wait()

    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "done")

    async def flow():
        call = asyncio.create_task(Worker(principles=[Principle("Slowly.", check)]).build("door"))
        await checking.wait()
        h.server_dies()
        await asyncio.sleep(later)
        checked.set()
        return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


@pytest.mark.parametrize("seed", range(6))
def test_a_result_that_arrives_after_the_server_died(tmp_path, seed):
    @h.plays
    def brain(t):
        if len(t.users) == 1 and not t.results:
            asyncio.get_running_loop().call_later(.001, slow.server_dies)
        return "ok" if t.results else submit("build", "done")

    slow = Pretend(h.brain, seed=seed, lag=.1)

    async def flow():
        return await Worker(harness=slow).build("door")

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


def test_a_tool_call_that_went_through_is_named_when_its_answer_was_lost(tmp_path):
    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.answers("submit_build")):
            return "ok"
        return submit("build", t.heard) if "went through" in t.heard else [Call("watch_put", {"x": x}) for x in ("a red brick", "a blue one")]

    async def flow():
        watch = Watch()
        with scope(watch):
            told = await Watched().build("door")
        assert len(watch.puts) == len(set(watch.puts))  # nothing is done twice
        return told, watch.puts

    told, puts = go(flow(), tmp_path)
    assert all(f'watch_put with {{"x": "{x}"}} went through' in told for x in puts)
    after = h.happened[max(i for i, (kind, *_) in enumerate(h.happened) if kind == "lost"):]
    assert "went through" in next(text for kind, _, text in after if kind == "say")  # it hears of that before anything else


def test_a_tool_call_that_was_cut_is_not_taken_for_the_same_one_before_it(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.answers("submit_build") else submit("build", t.heard) if len(t.users) > 1 else Call("watch_look")

    async def flow():
        with scope(Watch()):
            return await Watched().build("door")
    told = go(flow(), tmp_path)
    assert "interrupted" in told and "went through" not in told


# silence for long


def test_whoever_waits_for_its_own_command_is_not_reminded(tmp_path):
    @h.plays
    def brain(t):
        if t.results:
            return "I will wait"
        return submit("build", "over") if "<background-result>" in t.said else Call("shell", {"seconds": .8})

    async def flow():
        call = asyncio.create_task(Worker().build("door"))
        await until(lambda: state(tmp_path, "worker-1") == "waiting")
        return await call

    assert go(flow(), tmp_path) == "over"
    assert said(tmp_path, "remind") == 0
    settled(tmp_path)


def test_those_who_wait_for_nobody_are_reminded_ever_more_seldom_and_never_given_up(tmp_path, clock):
    @h.plays
    def brain(t):
        if t.results:
            return "ok"
        return submit("build", "done") if len(t.users) >= 7 else Call("wait", {"reason": "nobody"})

    @tool
    async def decide():
        "A person, who takes his time. As long as he may answer, nobody is in a hurry."
        await asyncio.sleep(3600)

    async def flow():
        watch = Watch()
        with scope(watch):
            call, _ = asyncio.create_task(Watched().build("door")), asyncio.create_task(decide())
            await until(lambda: state(tmp_path, "watched-1") == "waiting" and not h.working)
            clock.forward(9)
            await asyncio.sleep(.2)
            assert h.count("started") == 1
            clock.forward(2)
            await until(lambda: h.count("silent") == 2)
            clock.forward(15)
            await asyncio.sleep(.2)
            assert h.count("silent") == 2
            clock.forward(10)
            while not call.done():
                clock.forward(60)
                await asyncio.sleep(.05)
            return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


def test_when_nothing_can_come_any_more_they_are_reminded_soon(tmp_path, clock):
    h.plays(lambda t: "ok" if t.results else submit("build", "done") if len(t.users) == 2 else Call("wait", {"reason": "somebody who has left"}))

    async def flow():
        call = asyncio.create_task(Worker().build("door"))
        await until(lambda: state(tmp_path, "worker-1") == "waiting" and not h.working)
        clock.forward(1)
        return await call

    assert go(flow(), tmp_path) == "done"


def test_whoever_talks_on_after_submitting_is_stopped_after_a_minute(tmp_path, clock):
    @h.plays
    async def brain(t):
        if t.results and len(t.users) == 1:
            await asyncio.sleep(3600)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        w = Worker()
        await w.build("door")
        again = asyncio.create_task(w.build("window"))
        await asyncio.sleep(.2)
        assert h.working == ["worker-1"] and h.count("started") == 1
        clock.forward(1.1)
        await again

    go(flow(), tmp_path)
    assert h.count("stopped") == 1
    settled(tmp_path)


def test_who_asks_or_is_held_has_its_tools_again_after_the_server_died(tmp_path):
    @h.plays
    async def brain(t):
        if "red" in t.said:
            return "ok" if t.results else submit("build", "red")
        return "I wait." if t.results else Call("ask", {"question": "Which?"}) if t.name == "worker-1" else await asyncio.sleep(60)

    async def flow():
        calls = [asyncio.create_task(Worker(tools=["question"]).build(x)) for x in ("a", "b")]
        await until(lambda: state(tmp_path, "worker-1") == "asking" and h.working == ["worker-2"])
        h.human_stop("worker-2")
        await until(lambda: state(tmp_path, "worker-2") == "held")
        h.human("worker-2", "explain")
        await until(lambda: h.working == ["worker-2"])
        h.server_dies()
        await until(lambda: h.count("lost") and sorted(h.seated) == ["worker-1", "worker-2"])
        assert [state(tmp_path, f"worker-{i}") for i in (1, 2)] == ["asking", "held"]
        for i in (1, 2):
            h.human(f"worker-{i}", "red")
        return await asyncio.gather(*calls)
    assert go(flow(), tmp_path) == ["red", "red"]


def test_a_conversation_that_somebody_deleted_begins_again(tmp_path):
    @h.plays
    async def brain(t):
        return "ok" if t.answers("submit_build") else submit("build", t.heard) if "part: x" in t.heard and h.count("lost") else await asyncio.sleep(60)

    async def flow():
        t = asyncio.create_task(Worker().build("x"))
        await until(lambda: h.working)
        h.human_deletes("worker-1")
        return await t
    assert "part: x" in go(flow(), tmp_path)
    assert h.count("lost") == 1 and h.count("enter") == 2


def test_who_leaves_after_three_refusals_is_known(tmp_path, clock):
    class Book(Shared):
        def __init__(self):
            self.log = []

        def left(self, who):
            self.log.append((str(who), str(caller())))

    @h.plays
    def brain(t):
        raise TurnFailed("not this", final="request")

    async def flow():
        with scope(b := Book()):
            with pytest.raises(GaveUp, match="refuses the request: not this"):
                await clock.through_trouble(tmp_path, Worker(uses=[Book]).build("x"))
            return b.log
    assert go(flow(), tmp_path) == [("worker-1", "worker-1")]


def test_a_harness_that_does_not_open_ends_the_run_at_once(tmp_path, monkeypatch):
    async def closed(*a):
        raise HarnessError("There is no OpenCode here")
    monkeypatch.setattr(Pretend, "open", closed)
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="There is no OpenCode here"):
        go(Worker().build("x"), tmp_path)
    assert time.monotonic() - began < 5


def test_when_nothing_is_heard_any_more_the_run_ends(tmp_path):
    @h.plays
    async def brain(t):
        await asyncio.sleep(60)

    async def flow():
        t = asyncio.create_task(Worker().build("x"))
        await until(lambda: h.working)
        h._hear(None, "broken", OSError("disk full"))
        await t
    with pytest.raises(OSError, match="disk full"):
        go(flow(), tmp_path)


async def hour():
    await asyncio.sleep(3600)


@tool
async def slow_step():
    "Takes an hour."
    await hour()


class Machine(Shared):
    @tool
    def compute(self):
        "Takes an hour."
        start(hour)

    @tool
    def compute_and_tell(self):
        "Takes no time, but to tell of it takes an hour."
        start(asyncio.sleep, 0)

    async def ended(self, job):
        await hour()


class Waits(Agent):
    harness, uses = h, [Machine]

    @task
    async def find(self, tool: str) -> str:
        "Use this tool and wait."


async def reminded_after_a_minute(folder, clock, tool: str) -> bool:
    h.plays(lambda t: "ok" if len(t.all_results) > 1 else Call("wait", {"reason": "news"}) if t.all_results else Call(tool))
    with scope(Machine()):
        call = asyncio.create_task(Waits().find(tool))
        await until(lambda: state(folder, "waits-1") == "waiting" and not h.working)
        clock.forward(1)
        await asyncio.sleep(.3)
        call.cancel()
        return said(folder, "remind") > 0


@pytest.mark.parametrize("tool", ["machine_compute", "machine_compute_and_tell"])
def test_who_waits_for_code_of_the_program_is_left_in_peace(tool, tmp_path, clock):
    assert not go(reminded_after_a_minute(tmp_path, clock, tool), tmp_path)


def test_a_step_that_was_cut_is_nothing_to_wait_for(tmp_path, clock):
    async def flow():
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(.1):
                await slow_step()
        return await reminded_after_a_minute(tmp_path, clock, "read")
    assert go(flow(), tmp_path)


def test_trouble_is_no_trouble_without_a_terminal(tmp_path, clock, monkeypatch):
    class Gone:
        def write(self, text):
            raise BrokenPipeError

        def flush(self):
            pass

    async def flow():
        monkeypatch.setattr(sys, "stderr", Gone())
        h.bad_says.append("before")
        return await clock.through_trouble(tmp_path, Worker().build("door"))
    h.plays(lambda t: "ok" if t.results else submit("build", "done"))
    assert go(flow(), tmp_path) == "done"
