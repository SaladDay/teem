"examples/hire.py: a planner hires people, gives them more to do and speaks with them."
import asyncio
import inspect
import re

import pretend
import pytest
from hire import Team
from pretend import Call, Pretend, rows, settled, submit, until

from teem import Agent, scope, task
from teem.look import whole
from teem.store import Store

h = Pretend("test_hire")


def go(flow, folder):
    return pretend.go(flow, folder, limit=12)


class Worker(Agent):
    "Builds parts, quickly."
    harness = h

    @task
    async def build(self, name: str, goal: str, stop: str) -> str:
        "Build one part."


class Planner(Agent):
    harness = h
    uses = [Team]

    @task
    async def plan(self, goal: str) -> str:
        "Plan the work."


def plans(work, *steps, enough):
    "The planner makes each of these calls as soon as it has heard of so many pieces of work. When it has heard of enough it submits all it was told."
    async def brain(t):
        if t.name.startswith("worker"):
            return "ok" if re.search("Accepted|Noted", "".join(t.results)) else await w if inspect.isawaitable(w := work(t)) else w
        if len(t.all_results) > len(steps):
            return "ok"
        need, call = [*steps, (enough, submit("plan", "\n".join([*t.users, *t.all_results])))][len(t.all_results)]
        return call if len(re.findall(r"^worker-\d+, .*: (?:done|failed)", t.heard, re.MULTILINE)) >= need else "I wait."
    return h.plays(brain)


def work(name: str, **more) -> dict:
    return {"name": name, "goal": f"There is {name}.", "stop": "When it stands.", **more}


def hire(name: str, **more) -> Call:
    return Call("team_hire", work(name, **{"kind": "worker", "role": "You know wood.", "boundary": "The colours.", **more}))


def assign(who: str, name: str) -> Call:
    return Call("team_assign", work(name, who=who))


def names(t) -> list[str]:
    "All this worker has ever been given to do."
    return re.findall(r"^name: (.*)", t.heard, re.MULTILINE)


async def planned():
    with scope(Team(Worker)):
        return await Planner().plan("x")


def test_they_work_side_by_side_and_each_result_comes_back(tmp_path):
    plans(lambda t: submit("build", f"built {names(t)[0]}"), (0, hire("a door")), (0, hire("a roof")), (2, Call("team_overview")), enough=2)
    told = go(planned(), tmp_path)
    assert "worker: Builds parts, quickly.\nBuild one part." in told
    for n, name in enumerate(("a door", "a roof"), 1):
        assert re.search(rf"^worker-{n}, {name}: done. The result:\n+built {name}", told, re.MULTILINE) and f"worker-{n}  done  {name}: " in told
    _, graph = whole(Store(tmp_path / "run.db"))
    assert sorted(t.about for t in graph.tasks.values() if t.task == "Worker.build") == ["a door", "a roof"]  # what one sees in the picture
    settled(tmp_path)


def test_what_belongs_to_the_person_stays_with_the_next_work(tmp_path):
    seen = []

    def work(t):
        seen.append((names(t)[-1], "You know wood.\nNot yours: The colours." in t.system))
        return Call("give_up", {"reason": "which colour?"}) if names(t)[-1] == "a door" else submit("build", " then ".join(names(t)))
    plans(work, (0, hire("a door")), (1, assign("worker-1", "a red door")), (2, assign("worker-9", "a window")), enough=2)
    told = go(planned(), tmp_path)
    assert "a door: failed: which colour?" in told and "a door then a red door" in told and "you have not hired worker-9" in told
    assert {*seen} == {("a door", True), ("a red door", True)}
    assert [r["name"] for r in rows(tmp_path, "select name from agents order by name")] == ["planner-1", "worker-1"]
    settled(tmp_path)


def test_nobody_is_hired_without_saying_all_or_for_what_was_done(tmp_path):
    plans(lambda t: Call("give_up", {"reason": "no wood"}), (0, hire("a door", role=" ")), (0, hire("a door", kind="plumber")), (0, hire("x" * 81)),
          (0, Call("team_hire", work("a door", kind="worker"))), (0, hire("a door")), (1, hire("a door")), enough=1)
    told = go(planned(), tmp_path)
    for why in ("say something about: role", "you can hire: worker", "the name is too long", "role: Field required; boundary: Field required",
                "worker-1 has had this work, failed: no wood. If yours"):
        assert why in told
    assert len(rows(tmp_path, "select 1 from agents")) == 2


def test_whoever_is_at_work_can_be_corrected_and_stopped(tmp_path):
    plans(lambda t: submit("build", t.said) if "make it red" in t.heard else Call("read"),
          (0, hire("a door")), (0, Call("team_stop", {"who": "worker-1"})), (0, Call("team_say", {"who": "worker-1", "text": "make it blue"})),
          (0, assign("worker-1", "a roof")), (0, Call("team_say", {"who": "worker-1", "text": "make it red"})), (1, Call("team_overview")), enough=1)
    told = go(planned(), tmp_path)
    assert "From planner-1, who has hired you:\nmake it red" in told and "worker-1 has nothing to do" in told and "blue" not in told
    assert "worker-1  stopped  a door" in told and "worker-1  done  a roof" in told
    settled(tmp_path)


def test_nobody_else_can_touch_it(tmp_path):
    plans(lambda t: submit("build", "x"), (0, hire("a door")), enough=1)

    async def flow():
        with scope(Team(Worker)):
            await Planner().plan("x")
            h.plays(lambda t: [Call("team_stop", {"who": "worker-1"}), Call("team_overview"), submit("plan", "\n".join(t.all_results)), "ok"][len(t.all_results)])
            return await Planner().plan("y")
    told = go(flow(), tmp_path)
    assert "you have not hired worker-1" in told and "None yet." in told


def test_after_a_kill_everybody_goes_on(tmp_path):
    class Cut(BaseException):
        pass
    hold = [1]

    async def work(t):
        if hold and names(t)[-1] != "a door":
            await asyncio.sleep(60)
        return submit("build", " then ".join(names(t)))
    plans(work, (0, hire("a door")), (1, assign("worker-1", "a roof")), (2, assign("worker-1", "a wall")), enough=3)

    async def flow():
        t = asyncio.create_task(planned())
        if hold:
            await until(lambda: len(rows(tmp_path, "select 1 from jobs")) == 2)
            raise Cut
        return await t
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    assert "a door then a roof then a wall" in go(flow(), tmp_path) and len(rows(tmp_path, "select 1 from agents")) == 2
    settled(tmp_path)
