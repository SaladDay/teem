"Work that an object starts for an agent and that goes on behind it."
import asyncio

import pytest
from pretend import Call, Pretend, go, rows, settled, state, submit, until

from teem import Agent, Principle, Shared, caller, gather, scope, start, stop, task, tool

h = Pretend("test_jobs")


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."


async def script(part: str) -> str:
    await asyncio.sleep(.02)
    if part == "bad":
        raise ValueError("the script is broken")
    return f"{part} built"


class Desk(Shared):
    "Hands out work."

    def __init__(self):
        self.over, self._quick = [], {}

    @tool
    def hire(self, part: str) -> str:
        "Let a worker build a part. Answers with the job."
        return start(Worker.build, part)

    @tool
    def run(self, part: str) -> str:
        "Let a script build a part."
        return start(script, part)

    @tool
    def fire(self, job: str):
        "Stop a job."
        stop(job)

    @tool
    async def quick(self, part: str) -> str:
        "Have a part built and wait for it."
        job = start(Worker.build, part)
        self._quick[job] = asyncio.get_running_loop().create_future()
        return await self._quick[job]

    def ended(self, job):
        self.over.append({"by": str(job.by), "caller": str(caller()), "result": job.result, "who": job.who, "error": job.error})
        if job.id in self._quick:
            self._quick[job.id].set_result(job.result)
        elif "first" in str(job.args):
            start(Worker.build, "second")
        else:
            super().ended(job)


class Planner(Agent):
    harness = h
    uses = [Desk]

    @task
    async def plan(self, goal: str) -> str:
        "Plan the work."


def works(t):
    "A worker's brain."
    part = next(p for p in ("apple", "pear", "plum", "first", "second") if p in t.heard)
    return "ok" if t.results else submit("build", f"{part} built")


def plans(calls, enough):
    "A planner's brain: makes these calls, and submits as soon as it has heard enough. In between it just falls silent."
    def brain(t):
        if t.name.startswith("worker"):
            return works(t)
        if not t.all_results:
            return calls
        return "ok" if t.answers("submit_plan") and t.results or not enough(t.heard) else submit("plan", "all built")
    return h.plays(brain)


@pytest.mark.parametrize("kind", ["hire", "run"])
def test_the_planner_hears_of_every_job(tmp_path, kind):
    plans([Call(f"desk_{kind}", {"part": p}) for p in ("apple", "pear")], lambda heard: "apple built" in heard and "pear built" in heard)
    desk = Desk()

    async def flow():
        with scope(desk):
            return await Planner().plan("a garden")

    assert go(flow(), tmp_path) == "all built"
    assert sorted(j["result"] for j in desk.over) == ["apple built", "pear built"]
    assert {(j["by"], j["caller"]) for j in desk.over} == {("planner-1", "planner-1")} and not any(j["error"] for j in desk.over)
    if kind == "hire":
        assert {j["who"] for j in desk.over} == {"worker-1", "worker-2"}
    settled(tmp_path)


def test_submitting_is_refused_while_a_job_is_open(tmp_path):
    early = []

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            await asyncio.sleep(.1)
            return works(t)
        if not t.answers("hire"):
            return Call("desk_hire", {"part": "apple"})
        if t.answers("submit_plan") and t.results:
            return "ok"
        early.append("apple built" not in t.heard)
        return submit("plan", "too early" if early[-1] else "in time")

    async def flow():
        with scope(Desk()):
            return await Planner().plan("a garden")

    assert go(flow(), tmp_path) == "in time"
    assert early == [True, False]


def test_errors_of_a_job_go_to_its_owner(tmp_path):
    @h.plays
    def brain(t):
        if t.name.startswith("worker"):
            return "ok" if t.results else Call("give_up", {"reason": "no wood left"})
        if not t.all_results:
            return [Call("desk_run", {"part": "bad"}), Call("desk_hire", {"part": "apple"})]
        enough = "the script is broken" in t.heard and "no wood left" in t.heard
        return submit("plan", "none built") if enough and not t.results else "ok"

    desk = Desk()

    async def flow():
        with scope(desk):
            return await Planner().plan("a garden")

    assert go(flow(), tmp_path) == "none built"
    assert all(j["error"] for j in desk.over) and len(desk.over) == 2
    settled(tmp_path)


def test_a_job_can_be_started_when_another_one_is_over(tmp_path):
    plans([Call("desk_hire", {"part": "first"})], lambda heard: "second built" in heard)
    desk = Desk()

    async def flow():
        with scope(desk):
            return await Planner().plan("a garden")

    assert go(flow(), tmp_path) == "all built"
    assert [(j["result"], j["caller"]) for j in desk.over] == [("first built", "planner-1"), ("second built", "planner-1")]


def test_an_async_tool_can_wait_for_its_own_job(tmp_path):
    @h.plays
    def brain(t):
        if t.name.startswith("worker"):
            return works(t)
        return [Call("desk_quick", {"part": "apple"}), submit("plan", t.results[-1] if t.results else ""), "ok"][len(t.results)]

    async def flow():
        with scope(Desk()):
            return await Planner().plan("a garden")

    assert go(flow(), tmp_path, at_once=1) == "apple built"


def test_a_stopped_job_holds_nobody_up(tmp_path):
    building = asyncio.Event()

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            building.set()
            await asyncio.sleep(60)
        if not t.answers("hire"):
            return Call("desk_hire", {"part": "apple"})
        if not t.answers("fire"):
            await building.wait()
            return Call("desk_fire", {"job": t.answers("hire")[0]})
        return "ok" if t.answers("submit_plan") and t.results else submit("plan", "without it")

    async def flow():
        with scope(Desk()):
            result = await Planner().plan("a garden")
            await until(lambda: "worker-1" not in h.working)
            return result

    assert go(flow(), tmp_path) == "without it"
    assert rows(tmp_path, "select id from jobs where state='open'") == []


@pytest.mark.parametrize("where", ["flow", "function"])
def test_the_flow_starts_no_jobs(tmp_path, where):
    @tool
    def launch() -> str:
        "Start it."
        return start(Worker.build, "apple")

    async def flow():
        with scope(Desk()):
            return launch() if where == "function" else start(Worker.build, "apple")

    with pytest.raises(RuntimeError, match="tools and hooks of a Shared"):
        go(flow(), tmp_path)


def test_what_would_not_be_found_after_a_restart_ends_the_run_and_does_not_bother_the_agent(tmp_path):
    class Office(Shared):
        @tool
        def hire(self):
            "Hire somebody with a rule that lives only in here."
            start(Worker(principles=[Principle("Short.", lambda r: len(r) < 9)]).build, "apple")
    h.plays(lambda t: Call("office_hire"))

    async def flow():
        with scope(Office()):
            await type("Boss", (Worker,), {"uses": [Office]})().build("all")
    with pytest.raises(TypeError, match="Worker was given .* top level of a module"):
        go(flow(), tmp_path)


class Pair(Shared):
    "Two who work for each other."

    def __init__(self):
        self.ann, self.bob, self.errors = Mate(), Mate(), []

    @tool
    def give(self, who: str):
        "Give him the next part."
        start(getattr(self, who).build, f"for {who}")

    @tool
    async def ask(self, who: str):
        "Wait for the next part."
        await getattr(self, who).build(f"for {who}")

    def ended(self, job):
        self.errors.append(job.error)
        super().ended(job)


class Mate(Worker):
    uses = [Pair]


@pytest.mark.parametrize("calls", [["ask ann"], ["give ann"], ["give bob", "give ann"], ["ask bob", "give ann"]])
def test_nobody_waits_for_himself(tmp_path, calls):
    "Ann is at work until all that she has given to others is done, so nobody can give her something that has to be done before."
    @h.plays
    def brain(t):
        how, who = calls[int(t.name[-1]) - 1].split() if int(t.name[-1]) <= len(calls) else ("", "")
        if how and not t.all_results:
            return Call(f"pair_{how}", {"who": who})
        if "Accepted" in "".join(t.results) or how == "give" and "is over" not in t.heard:
            return "ok"
        return submit("build", "".join(t.all_results))

    async def flow():
        with scope(pair := Pair()):
            return await pair.ann.build("all"), pair.errors
    out, errors = go(flow(), tmp_path)
    assert "mate-1 is at work" in (out if calls == ["ask ann"] else errors[0])
    settled(tmp_path)


class Crowd(Shared):
    "Many at once."

    def __init__(self):
        self.done, self.who, self.over = [], "", False

    @tool
    def all(self):
        "Everything, in the background."
        start(self._all)

    async def _all(self):
        await gather(*(self._one(i) for i in range(4)))
        self.who = str(caller())

    async def _one(self, i: int):
        await asyncio.sleep(i * .05)
        self.done.append(i)

    @tool
    def refuse(self):
        "Never works."
        raise ValueError("no")

    def ended(self, job):
        self.over = True
        super().ended(job)


def test_what_a_method_does_side_by_side_is_kept(tmp_path):
    "Also if a tool of the same object fails in between: only what that one has changed is undone."
    @h.plays
    def brain(t):
        if not t.all_results:
            return Call("crowd_all")
        return "ok" if "Accepted" in t.all_results[-1] else submit("build", "x") if "is over" in t.heard else Call("crowd_refuse")
    crowd = Crowd()

    async def flow():
        with scope(crowd):
            await type("Boss", (Worker,), {"uses": [Crowd]})().build("all")
    go(flow(), tmp_path)
    assert crowd.done == [0, 1, 2, 3] and crowd.who == "boss-1"


class Cut(Exception):
    "The run ends in the middle."


def test_jobs_go_on_after_a_restart_and_the_waiting_planner_hears_of_them(tmp_path):
    first, turns = True, []

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            if first:
                await asyncio.sleep(60)
            return works(t)
        turns.append(t)
        if not t.all_results:
            return [Call("desk_hire", {"part": p}) for p in ("apple", "pear")]
        return submit("plan", "all built") if "apple built" in t.heard and "pear built" in t.heard and not t.results else "ok"

    async def flow():
        with scope(Desk()):
            call = asyncio.create_task(Planner().plan("a garden"))
            if first:
                await until(lambda: sorted(h.working) == ["worker-1", "worker-2"] and state(tmp_path, "planner-1") == "waiting")
                raise Cut
            return await call

    with pytest.raises(Cut):
        go(flow(), tmp_path)
    first = False
    assert go(flow(), tmp_path) == "all built"
    assert len(rows(tmp_path, "select name from agents")) == 3 and len(rows(tmp_path, "select id from jobs")) == 2
    assert not any("interrupted" in u.lower() for u in turns[-1].users)  # it was waiting, so there was nothing to go on with
    settled(tmp_path)


def test_jobs_of_a_planner_that_is_not_asked_any_more_stay_asleep(tmp_path):
    goal, turns = "a garden", []

    @h.plays
    async def brain(t):
        turns.append(t.name)
        if t.name.startswith("worker"):
            if goal == "a garden":
                await asyncio.sleep(60)
            return works(t)
        if not t.all_results:
            return Call("desk_hire", {"part": "apple"})
        return submit("plan", "all built") if "apple built" in t.heard and not t.results else "ok"

    async def flow():
        with scope(Desk()):
            call = asyncio.create_task(Planner().plan(goal))
            if goal == "a garden":
                await until(lambda: h.working == ["worker-1"])
                raise Cut
            return await call

    with pytest.raises(Cut):
        go(flow(), tmp_path)
    goal = "a park"
    turns.clear()
    assert go(flow(), tmp_path) == "all built"
    assert set(turns) == {"planner-2", "worker-2"}


def test_a_bug_in_ended_ends_the_run_and_the_owner_hears_of_the_job_in_the_next_one(tmp_path, monkeypatch):
    def broken(self, job):
        raise KeyError("a bug")

    plans([Call("desk_run", {"part": "apple"})], lambda heard: "apple built" in heard)

    async def flow():
        with scope(Desk()):
            return await Planner().plan("a garden")

    with monkeypatch.context() as m, pytest.raises(KeyError):
        m.setattr(Desk, "ended", broken)
        go(flow(), tmp_path)
    assert go(flow(), tmp_path) == "all built"
    settled(tmp_path)


def test_the_same_job_again_after_a_restart_is_really_done_again(tmp_path):
    first, tests, cut = True, [], asyncio.Event()

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            if t.results:
                return "ok"
            tests.append(t)
            return submit("build", "3 tests fail" if len(tests) == 1 else "all tests pass")
        if "all tests pass" in t.heard:
            return "ok" if t.results else submit("plan", "tested")
        if "3 tests fail" in t.heard and first:
            cut.set()
            await asyncio.sleep(60)
        wanted = 2 if "3 tests fail" in t.heard else 1
        return Call("desk_hire", {"part": "apple"}) if len(t.answers("hire")) < wanted else "ok"

    async def flow():
        with scope(Desk()):
            call = asyncio.create_task(Planner().plan("a garden"))
            if first:
                await cut.wait()
                raise Cut
            return await call

    with pytest.raises(Cut):
        go(flow(), tmp_path)
    first = False
    assert go(flow(), tmp_path) == "tested"
    assert len(tests) == 2


async def cancels():
    t = asyncio.create_task(asyncio.sleep(5))
    await asyncio.sleep(.01)
    t.cancel()
    await t


class Odd(Shared):
    "Odd jobs."

    @tool
    def go(self) -> str:
        "Start one."
        return start(cancels)


class Leaver(Shared):
    def left(self, who):
        start(script, "x")


class Helper(Agent):
    harness = h

    @task
    async def help(self) -> str:
        "Help."


def test_a_job_that_cancels_itself_is_reported(tmp_path):
    h.plays(lambda t: Call("odd_go") if not t.all_results else submit("help", t.heard) if "CancelledError" in t.heard and not t.answers("submit_help")
            else "ok" if t.answers("submit_help") else Call("wait", {"reason": "for it"}) if not t.answers("wait") else "I wait.")

    async def flow():
        with scope(Odd()):
            return await Helper(uses=[Odd]).help()
    assert "It failed: CancelledError" in go(flow(), tmp_path)


def test_no_new_work_from_somebody_who_leaves(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("help", "x"))

    async def flow():
        with scope(Leaver()):
            return await Helper(uses=[Leaver]).help()
    with pytest.raises(RuntimeError, match="no start"):
        go(flow(), tmp_path)
