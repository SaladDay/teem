"examples/tasks.py: an orchestrator hands out work and speaks with those who do it."
import asyncio
import inspect
import re
from typing import Annotated

import pretend
import pytest
from pretend import Call, Pretend, rows, settled, submit, until
from pydantic import Field
from tasks import Tasks

from teem import Agent, File, scope, task

h = Pretend("test_tasks")


def go(flow, folder):
    return pretend.go(flow, folder, limit=12)


class Worker(Agent):
    "Builds parts, quickly."
    harness = h

    @task
    async def build(self, part: str, files: list[File] = []) -> str:
        "Build one part."


class Planner(Agent):
    harness = h
    uses = [Tasks]

    @task
    async def plan(self, goal: str) -> str:
        "Plan the work."


def plans(work, *steps, enough):
    "The planner makes each of these calls as soon as it has heard of so many tasks. When it has heard of enough it submits all it was told."
    async def brain(t):
        if t.name.startswith("worker"):
            return "ok" if re.search("Accepted|Noted", "".join(t.results)) else await w if inspect.isawaitable(w := work(t)) else w
        if len(t.all_results) > len(steps):
            return "ok"
        need, call = [*steps, (enough, submit("plan", "\n".join([*t.users[1:], *t.all_results])))][len(t.all_results)]
        return call if len(re.findall(r"^Task \d+ \(", t.heard, re.MULTILINE)) >= need else "I wait."
    return h.plays(brain)


def build(part: str, **more) -> Call:
    return Call("tasks_worker_build", {"part": part, **more})


def parts(t) -> list[str]:
    "All this worker has ever been given to do."
    return re.findall(r"^part: (.*)", t.heard, re.MULTILINE)


async def planned():
    with scope(Tasks(Worker)):
        return await Planner().plan("x")


def test_tasks_run_side_by_side_and_each_result_comes_back(tmp_path):
    plans(lambda t: submit("build", f"built {parts(t)[0]}"), (0, build("a")), (0, build("b")), (0, build("c")), (3, Call("tasks_overview")), enough=3)
    told = go(planned(), tmp_path)
    for n, p in enumerate("abc", 1):
        assert re.search(rf"Task {n} \(worker_build .*'{p}'.*\) is done. The result:\n+built {p}", told)
        assert f"This is task {n}, worker-{n} does it." in told and re.search(rf"^{n}  done  worker_build .*'{p}'.*worker-{n}", told, re.MULTILINE)
    settled(tmp_path)


def test_whoever_is_at_work_can_be_corrected(tmp_path):
    plans(lambda t: submit("build", t.said) if "make it red" in t.heard else Call("read"),
          (0, build("a")), (0, Call("tasks_say", {"task": 1, "text": "make it red"})), (1, Call("tasks_say", {"task": 1, "text": "make it blue"})), enough=1)
    told = go(planned(), tmp_path)
    assert "From planner-1, who gave you this task:\nmake it red" in told and "task 1 is over (done)" in told and "blue" not in told
    settled(tmp_path)


def test_more_for_whoever_has_done_a_task(tmp_path):
    plans(lambda t: Call("give_up", {"reason": "which colour?"}) if parts(t)[-1] == "door" else submit("build", " then ".join(parts(t))),
          (0, build("door")), (1, build("a red door", by=1)), (2, build("a window", by=2)), (3, build("a roof")), (4, build("x", by=9)), enough=4)
    told = go(planned(), tmp_path)
    assert "failed: which colour?" in told and "door then a red door\n" in told and "door then a red door then a window" in told
    assert "\na roof" in told and "you have not handed out a task 9" in told
    assert [r["name"] for r in rows(tmp_path, "select name from agents order by name")] == ["planner-1", "worker-1", "worker-2"]
    settled(tmp_path)


def test_a_task_that_was_stopped_and_its_worker_goes_on_with_another(tmp_path):
    plans(lambda t: submit("build", " then ".join(parts(t))) if "short" in t.heard else asyncio.sleep(60),
          (0, build("long")), (0, Call("tasks_stop", {"task": 1})), (0, build("short", by=1)), (1, Call("tasks_overview")), enough=1)
    told = go(planned(), tmp_path)
    assert "Stopped: 1" in told and "long then short" in told and "1  stopped" in told and "2  done" in told
    settled(tmp_path)


def test_nobody_else_can_touch_a_task(tmp_path):
    plans(lambda t: submit("build", "x"), (0, build("a")), (1, build("b")), enough=2)

    async def flow():
        with scope(t := Tasks(Worker)):
            await Planner().plan("x")
            h.plays(lambda t: [Call("tasks_stop", {"task": 1}), Call("tasks_overview"), submit("plan", "\n".join(t.all_results)), "ok"][len(t.all_results)])
            return await Planner().plan("y"), [x.state for x in t.handed]
    told, states = go(flow(), tmp_path)
    assert "you have not handed out a task 1" in told and "None yet." in told and states == ["done", "done"]


def test_after_a_kill_everybody_goes_on(tmp_path):
    class Cut(BaseException):
        pass
    hold = [1]

    async def work(t):
        if hold and parts(t)[-1] != "a":
            await asyncio.sleep(60)
        return submit("build", " then ".join(parts(t)))
    plans(work, (0, build("a")), (1, build("b", by=1)), (2, build("c", by=2)), enough=3)

    async def flow():
        t = asyncio.create_task(planned())
        if hold:
            await until(lambda: len(rows(tmp_path, "select 1 from jobs")) == 2)
            raise Cut
        return await t
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    assert "a then b then c" in go(flow(), tmp_path) and len(rows(tmp_path, "select 1 from agents")) == 2
    settled(tmp_path)


def test_the_tool_takes_what_the_task_takes():
    class Digger(Agent):
        @task
        async def dig(self, depth: Annotated[int, Field(description="in metres", le=9)]) -> str:
            "Dig."
    hire, dig = (t._tool for t in Tasks(Worker, Digger).tools()[:2])
    assert {*hire.schema()["properties"]} == {"part", "files", "by"} and hire.schema()["required"] == ["part"] and "Builds parts, quickly." in hire.doc
    assert dig.schema()["properties"]["depth"] == {"description": "in metres", "maximum": 9, "type": "integer"} and "class of an agent" not in dig.doc
