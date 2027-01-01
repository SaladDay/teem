"""kill -9 at chosen and at random moments. This file is also the program that gets killed: `python test_kill.py <flow> <folder>`.

A place where somebody has to be killed is `hold(name)`: the first time it leaves a mark and stays there for ever, later it does nothing.
"""
import asyncio
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pretend import Call, Pretend, rows, seen, settled, state, submit

import teem
from teem import Agent, Shared, gather, scope, start, task, tool

h = Pretend("test_kill")
JOBS = ["hired for apple", "hired for pear", "over: apple built", "over: pear built"]


async def hold(name: str):
    mark = Path(os.environ["MARKS"], name)
    if not mark.exists():
        asyncio.get_running_loop().call_later(.05, mark.touch)  # when the step before is saved
        await asyncio.sleep(3600)


class Office(Shared):
    "Hands out work and writes everything down."

    def __init__(self):
        self.log = []

    @tool
    def hire(self, part: str) -> str:
        "Let a worker build a part."
        self.log.append(f"hired for {part}")
        return start(Worker.build, part)

    @tool
    def look(self) -> str:
        "What was written down so far?"
        return "\n".join(self.log)

    @tool
    def note(self, text: str) -> int:
        "Write something down."
        self.log.append(text)
        return len(self.log)

    @tool
    async def dictate(self, text: str):
        "Write something down, word by word."
        for word in text.split():
            self.log.append(word)
            await hold(word)

    def joined(self, who):
        self.log.append(f"+{who}")

    async def left(self, who):
        await asyncio.sleep(0)
        if who == "holder-1":
            await hold("left")
        self.log.append(f"-{who}")

    def ended(self, job):
        self.log.append(f"over: {job.result}")
        super().ended(job)


class Worker(Agent):
    harness = h
    uses = [Office]

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Holder(Worker): ...


class Planner(Worker): ...


def plans(t):
    "It may have been interrupted at any point, so it first looks at what is already there."
    if not t.results:
        return Call("office_look")
    if len(t.results) == 1:
        if missing := [p for p in ("apple", "pear") if f"hired for {p}" not in t.results[0]]:
            return [Call("office_hire", {"part": p}) for p in missing]
        if "apple built" in t.heard and "pear built" in t.heard:
            return submit("build", "goal reached")
    return "ok"


@h.plays
async def brain(t):
    await asyncio.sleep(random.uniform(0, float(os.environ.get("THINK", "0"))))
    if t.name.startswith("planner"):
        return plans(t)
    if os.environ.get("FIRST") and len(t.all_results) == 1:
        return submit("build", "it is written down")
    if t.results:
        return "ok"
    part = next(p for p in ("apple", "pear", "stage") if p in t.heard)
    if os.environ.get("HOLD") == part:
        await hold(part)
    return Call("office_note", {"text": part}) if os.environ.get("FIRST") else submit("build", f"{part} built")


async def pair():
    with scope(Office()):
        return await gather(Worker().build("apple"), Worker().build("pear"))


async def office():
    with scope(o := Office()):
        result = await Planner().build("goal")
    return result, o.log


async def closing():
    with scope(o := Office()):
        h = Holder()
        await h.build("apple")
        await h.build("pear")
        return o.log


async def look():
    "What is written down after somebody, or nobody, has done something."
    with scope(o := Office()):
        if os.environ.get("FIRST") == "worker":
            await Worker().build("apple")
        elif os.environ.get("FIRST") == "step":
            await o.dictate("one two")
        return o.look()


async def town():
    async def team(n):
        with scope(o := Office()):
            goal = await Planner().build(f"goal {n}")
            for i in range(4):
                w = Worker()
                o.note(f"stage {i}: " + await w.build(f"stage {n}.{i}") + " and " + await w.build(f"stage {n}.{i} again"))
            return goal, o.log
    return await gather(*(team(n) for n in range(3)))


if __name__ == "__main__":
    print("ready", flush=True)
    print(json.dumps(teem.run(globals()[sys.argv[1]](), folder=sys.argv[2])))
    sys.exit()


@pytest.fixture
def program(tmp_path):
    "Starts a flow of this file as a process of its own. What is left of it afterwards is killed."
    started = []

    def begin(flow, **env) -> subprocess.Popen:
        env = {**os.environ, "MARKS": str(tmp_path), **env}
        started.append(subprocess.Popen([sys.executable, __file__, flow, str(tmp_path / "run")], env=env, stdout=-1, stderr=-1, text=True))
        return started[-1]

    yield begin
    for p in started:
        p.kill()
        p.communicate()


def kill_when(p: subprocess.Popen, true):
    "kill -9 as soon as this is true."
    end = time.monotonic() + 40
    while not true():
        time.sleep(.02)
        assert time.monotonic() < end and p.poll() is None, "it did not get there" if p.poll() is None else p.communicate()
    p.kill()
    p.wait()


def result(p: subprocess.Popen):
    out, err = p.communicate(timeout=50)
    assert p.returncode == 0, err
    return json.loads(out.splitlines()[-1])


def test_after_a_kill_done_calls_are_kept_and_open_ones_go_on(tmp_path, program):
    run = tmp_path / "run"
    kill_when(program("pair", HOLD="pear"), lambda: (tmp_path / "pear").exists() and rows(run, "select id from calls where state='done'"))
    assert result(program("pair")) == ["apple built", "pear built"]
    apple, pear = seen(run)["worker-1"], seen(run)["worker-2"]
    assert len(apple) == len(pear) == 1  # one session each
    assert len(apple[0].users) == 1 and len(pear[0].users) == 2
    settled(run)


def test_a_waiting_planner_hears_of_jobs_that_end_after_a_kill(tmp_path, program):
    run = tmp_path / "run"
    kill_when(program("office", HOLD="pear"), lambda: (tmp_path / "pear").exists() and state(run, "planner-1") == "waiting")
    goal, log = result(program("office"))
    assert goal == "goal reached"
    came_and_went = [f"{x}{a}" for a in ("planner-1", "worker-1", "worker-2") for x in "+-"]
    assert sorted(log) == sorted([*JOBS, *came_and_went])
    assert len(seen(run)["planner-1"]) == 1
    settled(run)


def test_an_interrupted_goodbye_is_said_in_the_next_run(tmp_path, program):
    kill_when(program("closing"), lambda: (tmp_path / "left").exists())
    assert rows(tmp_path / "run", "select state from calls")[0]["state"] == "done"
    assert result(program("closing")) == ["+holder-1", "-holder-1"] * 2
    settled(tmp_path / "run")


def test_killed_again_and_again_it_ends_the_same(tmp_path, program):
    for i in range(6):
        p = program("town", THINK=".2")
        assert p.stdout.readline() == "ready\n"
        time.sleep(random.Random(i).uniform(.2, 2))
        p.kill()
        p.wait()
    for goal, log in result(program("town")):
        assert goal == "goal reached"
        assert sorted(x for x in log if x[0] not in "+-") == [*JOBS, *(f"stage {i}: stage built and stage built" for i in range(4))]
        assert sorted(x[1:] for x in log if x[0] == "+") == sorted(x[1:] for x in log if x[0] == "-")
        assert len([x for x in log if x[0] == "+"]) == 3 + 4 * 2
    assert len(rows(tmp_path / "run", "select name from agents")) == 3 * (3 + 4)
    settled(tmp_path / "run")


def test_what_somebody_does_who_was_killed_taken_out_and_put_back(tmp_path, program):
    kill_when(program("look", FIRST="worker", HOLD="apple"), lambda: (tmp_path / "apple").exists())
    assert result(program("look")) == "+worker-1"
    assert result(program("look", FIRST="worker")) == "+worker-1\napple"


def test_what_a_step_has_done_before_it_was_killed_and_taken_out(tmp_path, program):
    assert result(program("look")) == ""
    kill_when(program("look", FIRST="step"), lambda: (tmp_path / "one").exists())
    assert result(program("look")) == "one"


def test_a_second_process_on_the_same_folder_is_refused(tmp_path, program):
    p = program("pair", HOLD="pear")
    while not (tmp_path / "pear").exists():
        time.sleep(.02)
        assert p.poll() is None, p.communicate()
    assert program("pair").wait(timeout=40) != 0
    assert p.poll() is None


def test_an_argument_that_is_a_set_is_the_same_in_every_process(tmp_path):
    flow = f"""
import sys; sys.path.insert(0, {str(Path(__file__).parent)!r})
import teem
from pretend import Pretend, submit
class Worker(teem.Agent):
    harness = Pretend(lambda t: "ok" if t.results else submit("build", "done"))
    @teem.task
    async def build(self, parts: set[str]) -> str:
        "Build the parts."
async def flow():
    return await Worker().build(set("abcdefghij"))
teem.run(flow(), folder={str(tmp_path / "run")!r})
"""
    for seed in "12":
        subprocess.run([sys.executable, "-c", flow], check=True, timeout=50, env={**os.environ, "PYTHONHASHSEED": seed})
    assert len(rows(tmp_path / "run", "select id from calls")) == 1
