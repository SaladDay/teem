"The small operations a flow is made of: steps, the order in which results come, an agent that is given more to do, one that knows what another knows."
import asyncio
import functools
import json
import random
import re

import pytest
from pretend import Call, Pretend, go, rows, settled, submit, until

from teem import Agent, GaveUp, Principle, Shared, gather, run, scope, start, task, tell, tool

h = Pretend("test_atoms")


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."

    @task
    async def change(self, how: str) -> str:
        "Change what you have built."


class Judge(Agent):
    harness = h

    @task
    async def judge(self, what: str) -> str:
        "Judge it."


class Cut(Exception):
    "The run ends in the middle."


def asked_brain(asked: list):
    async def brain(t):
        if t.results:
            return "ok"
        kind, word = re.findall(r"(part|how|what): (.*)", t.heard)[-1]
        asked.append(word)
        if m := re.search(r"after (\d+)", word):
            await asyncio.sleep(int(m[1]) / 100)
        if "impossible" in word:
            return Call("give_up", {"reason": "it is impossible"})
        return submit({"part": "build", "how": "change", "what": "judge"}[kind], f"{t.name}: " + ", ".join(w for _, w in re.findall(r"(part|how|what): (.*)", t.heard)))
    return brain


@pytest.fixture
def asked():
    "Everybody delivers his task and all he has ever been given to do, after as long as the task says."
    h.plays(asked_brain(asked := []))
    return asked


# who comes first


async def first_of(*work):
    "The first good result. The others are stopped."
    for t in asyncio.as_completed(tasks := [asyncio.ensure_future(w) for w in work]):
        try:
            return await t
        except GaveUp:
            continue
        finally:
            if any(t.done() and not t.exception() for t in tasks):
                [t.cancel() for t in tasks]


def test_the_first_one_stays_the_first_one(tmp_path, asked):
    async def flow(cut):
        best = await first_of(Worker().build("a after 30"), Worker().build("b after 10"), Worker().build("impossible"))
        judged = await Judge().judge(best)
        if cut:
            raise Cut
        return judged
    with pytest.raises(Cut):
        go(flow(True), tmp_path)
    asked.clear()
    assert go(flow(False), tmp_path) == "judge-1: worker-2: b after 10"
    assert not [w for w in asked if not w.startswith("a")]


@pytest.mark.parametrize("seed", range(12))
def test_whoever_comes_is_handled_in_the_same_order(tmp_path, asked, seed):
    "Every result decides what is asked next, so another order would ask something else."
    dice = random.Random(seed)
    waits = [dice.randrange(30) for _ in range(8)]

    async def flow():
        seen = []

        async def one(i, w):
            seen.append((await Worker().build(f"{i} after {w}")).split()[1])
            if len(seen) % 3 == 0:
                seen.append((await Judge().judge(" then ".join(seen[-9:]))).split(":")[0])
                await one(f"{i}{i}", w // 3)
        await gather(*(one(i, w) for i, w in enumerate(waits)))
        return seen
    out = go(flow(), tmp_path)
    asked.clear()
    assert go(flow(), tmp_path) == out and asked == []


def test_steps_come_in_the_same_order_as_agents(tmp_path, asked):
    @tool
    async def fetch(url: str) -> str:
        "Get it."
        asked.append(url)
        await until(lambda: rows(tmp_path, "select 1 from calls where state='done' and args like '%quick%'"))
        return f"the page of {url}"

    async def flow():
        out = []
        for t in asyncio.as_completed([fetch("x"), Worker().build("quick"), Worker().build("slow after 30")]):
            out.append(await t)
        return await Judge().judge(" and ".join(out))
    out = go(flow(), tmp_path)
    assert re.search("quick and the page of x and worker-.: slow after 30", out)
    asked.clear()
    assert go(flow(), tmp_path) == out and asked == []


def test_those_who_come_in_the_same_moment(tmp_path, asked):
    "The flow gets them one at a time, also when they come from the agents."
    async def flow():
        rest, out = {asyncio.create_task(Worker().build(f"{i} after 10")) for i in range(30)}, []
        while rest:
            done, rest = await asyncio.wait(rest, return_when=asyncio.FIRST_COMPLETED)
            out.append(sorted(t.result() for t in done))
        return out
    out = go(flow(), tmp_path)
    asked.clear()
    assert go(flow(), tmp_path) == out and asked == []


def test_one_that_came_too_late_is_asked_again(tmp_path, asked):
    async def flow():
        slow = asyncio.create_task(Worker().build("slow after 30"))
        await asyncio.wait([slow, asyncio.create_task(Worker().build("quick"))], return_when=asyncio.FIRST_COMPLETED)
        slow.cancel()
        await asyncio.sleep(0)
        return await Worker().build("slow after 30")
    out = go(flow(), tmp_path)
    asked.clear()
    assert go(flow(), tmp_path) == out and asked == []


# steps of the flow


calls = []


@tool
def dice(sides: int) -> int:
    "Throw it."
    calls.append(sides)
    return random.randrange(10 ** 9)


@tool
async def later(x: str) -> str:
    "Wait, then refuse."
    calls.append(x)
    await asyncio.sleep(0)
    raise ValueError(f"no {x}")


def test_a_function_called_from_the_flow_is_done_once(tmp_path):
    async def flow():
        out = [dice(6), dice(6), dice(20)]
        try:
            await later("tea")
        except ValueError as e:
            out.append(str(e))
        return out
    calls.clear()
    out = go(flow(), tmp_path)
    assert len({*out}) == 4 and out[-1] == "no tea" and calls == [6, 6, 20, "tea"]
    assert go(flow(), tmp_path) == out and len(calls) == 4


def test_an_answer_of_the_wrong_type_is_not_kept(tmp_path):
    class Scale(Shared):
        @tool
        def weight(self) -> int:
            "How heavy it is."
            return right or "heavy"

    async def flow():
        return Scale().weight()
    right = None
    with pytest.raises(ValueError, match="valid integer"):
        go(flow(), tmp_path)
    right = 3
    assert go(flow(), tmp_path) == 3


def test_a_function_that_was_edited_is_done_again(tmp_path, monkeypatch):
    def made(text: str):
        (tmp_path / "m.py").write_text(text)
        space = {}
        exec(compile(text, str(tmp_path / "m.py"), "exec"), space)
        return space["size"]
    text = "from teem import tool\n@tool\ndef size(n: int) -> int:\n    'How big it is.'\n    return n\n"
    size = made(text)

    async def flow():
        return size(3)
    assert go(flow(), tmp_path / "run") == 3
    import linecache
    linecache.clearcache()
    size = made(text.replace("return n", "return n * 2"))
    assert go(flow(), tmp_path / "run") == 6


def test_outside_of_a_run_and_inside_of_tools_a_function_is_only_a_function(tmp_path, asked):
    calls.clear()
    assert dice(6) != dice(6) and len(calls) == 2

    class Table(Shared):
        @tool
        def throw(self) -> int:
            "Throw."
            return dice(6)

    async def flow():
        t = Table()
        return t.throw(), t.throw()
    a, b = go(flow(), tmp_path)
    assert a != b and go(flow(), tmp_path) == (a, b) and len(calls) == 4
    assert [r["task"] for r in rows(tmp_path, "select task from calls")] == ["Table.throw", "Table.throw"]


# an agent that somebody keeps


class Team(Shared):
    "Your team."

    def __init__(self, ann=None):
        self.ann, self.over, self.sums = ann or Worker(), [], 0

    @tool
    def hire(self, part: str) -> str:
        "Ann builds a part."
        start(self.ann.build, part)
        return self.ann.name

    @tool
    def again(self, how: str):
        "Ann changes what she has built."
        start(self.ann.change, how)

    @tool
    def twin(self, how: str):
        "Somebody else who knows what Ann knows."
        start(Worker(knows=self.ann).change, how)

    @tool
    def refuse(self):
        "Never works."
        start(self.ann.change, "never")
        raise ValueError("no")

    @tool
    def say(self, text: str) -> bool:
        "Say something to Ann."
        return tell(self.ann, text)

    @tool
    def add(self, a: int, b: int):
        "Add up, slowly."
        start(self._add, a, b=b)

    async def _add(self, a: int, b: int) -> int:
        await asyncio.sleep(.05)
        self.sums += 1
        return a + b

    def ended(self, job):
        self.over.append((job.fn, job.result, job.who))
        super().ended(job)


class Lead(Agent):
    harness = h
    uses = [Team]

    @task
    async def lead(self, goal: str) -> str:
        "Reach the goal."


def leads(*calls, enough):
    async def brain(t):
        if t.name.startswith("worker"):
            if t.results:
                return "ok"
            if "wait for it" in t.said:
                await asyncio.sleep(60)
            kind, what = re.findall(r"(part|how): (.*)", t.heard)[-1]
            return submit({"part": "build", "how": "change"}[kind], f"{what}, after {t.heard.count('done all of this, ') - 1} tasks" + (", in red" if "red!" in t.heard else ""))
        if len(t.all_results) < len(calls):
            return calls[len(t.all_results)]
        return "ok" if t.answers("submit_lead") else submit("lead", "done") if t.heard.count(" is over (") >= enough else "I wait."
    return h.plays(brain)


def test_one_that_is_kept_does_more_and_still_knows_everything(tmp_path):
    leads(Call("team_hire", {"part": "door"}), Call("team_again", {"how": "larger"}), Call("team_again", {"how": "smaller"}), enough=3)
    team = Team()

    async def flow():
        with scope(team):
            return await Lead().lead("a house")
    assert go(flow(), tmp_path) == "done"
    assert team.over == [("Worker.build", "door, after 0 tasks", "worker-1"), ("Worker.change", "larger, after 1 tasks", "worker-1"),
                         ("Worker.change", "smaller, after 2 tasks", "worker-1")]
    assert team.ann.name == "worker-1" and len(rows(tmp_path, "select * from agents")) == 2
    assert go(flow(), tmp_path) == "done" and h.count("started") == 6
    settled(tmp_path)


def test_one_that_is_kept_can_be_spoken_to_and_comes_back_after_a_restart(tmp_path):
    leads(Call("team_hire", {"part": "wait for it"}), Call("team_say", {"text": "red!"}), Call("team_again", {"how": "larger"}), enough=2)
    team = Team()

    async def flow(cut):
        with scope(team):
            t = asyncio.create_task(Lead().lead("a house"))
            if cut:
                await until(lambda: len(rows(tmp_path, "select * from jobs")) == 2)
                raise Cut
            return await t
    with pytest.raises(Cut):
        go(flow(True), tmp_path)

    team = Team()
    brain = leads(Call("team_hire", {"part": "wait for it"}), Call("team_say", {"text": "red!"}), Call("team_again", {"how": "larger"}), enough=2)
    h.plays(lambda t: brain(t) if t.name != "worker-1" or t.results or "how:" in t.said else submit("build", "it" + (", in red" if "red!" in t.heard else "")))
    go(flow(False), tmp_path)
    assert team.over == [("Worker.build", "it, in red", "worker-1"), ("Worker.change", "larger, after 1 tasks, in red", "worker-1")]
    settled(tmp_path)


@pytest.mark.parametrize("given", [False, True])
def test_one_that_is_kept_is_the_same_one_in_the_flow_and_after_a_restart(tmp_path, asked, given):
    "She remembers everything in the order in which it was done, wherever it was asked of her."
    async def brain(t):
        if t.name.startswith("worker"):
            return await everybody(t)
        what = json.loads(re.search("goal: (.*)", t.heard)[1])
        if len(t.all_results) < len(what):
            return Call(f"team_{what[len(t.all_results)]}", {"how": f"by {what[len(t.all_results)]}"} if what[len(t.all_results)] != "refuse" else {})
        return "ok" if t.answers("submit_lead") else submit("lead", "") if t.heard.count(" is over (") == len(what) - 1 else "I wait."
    everybody = asked_brain(asked)
    h.plays(brain)

    async def flow(cut):
        ann = Worker()
        with scope(team := Team(ann) if given else Team()):
            await Lead().lead(json.dumps(["refuse", "again"]))
            ann = ann if given else team.ann
            out = [await ann.change("a")]
            await Lead().lead(json.dumps(["refuse", "again", "again"]))
            if cut:
                raise Cut
            out.append(await ann.change("b"))
            await Lead().lead(json.dumps(["refuse", "twin"]))
            return [*out, await Worker(knows=ann).change("c"), *(result for _, result, _ in team.over)]
    with pytest.raises(Cut):
        go(flow(True), tmp_path)
    out = go(flow(False), tmp_path)
    assert out == ["worker-1: by again, a", "worker-1: by again, a, by again, by again, b", "worker-3: by again, a, by again, by again, b, c",
                   "worker-1: by again", "worker-1: by again, a, by again", "worker-1: by again, a, by again, by again",
                   "worker-2: by again, a, by again, by again, b, by twin"]
    asked.clear()
    assert go(flow(False), tmp_path) == out and asked == []
    settled(tmp_path)


def test_a_method_of_the_object_can_be_started_and_changes_it(tmp_path):
    leads(Call("team_add", {"a": 1, "b": 2}), Call("team_add", {"a": 3, "b": 4}), enough=2)
    team = Team()

    async def flow():
        with scope(team):
            return await Lead().lead("a sum")
    go(flow(), tmp_path)
    assert sorted(team.over) == [("_add", 3, None), ("_add", 7, None)] and team.sums == 2
    team, turns = Team(), h.count("started")
    go(flow(), tmp_path)
    assert team.sums == 2 and h.count("started") == turns


def test_one_who_is_hired_can_be_told_who_he_is(tmp_path):
    seen = []

    @h.plays
    def brain(t):
        seen.append((t.name, "You shout." in t.system, "Your role: You sing." in t.system))
        return "ok" if "Accepted" in "".join(t.results) else submit("change" if "how: " in t.heard else "build", "x")

    async def flow(role):
        ann = Loud(role=role)
        return await ann.build("door"), await ann.change("larger"), await Loud().build("roof")
    go(flow("You sing."), tmp_path)
    assert {*seen} == {("loud-1", True, True), ("loud-2", True, False)}
    seen.clear()
    go(flow("You sing."), tmp_path)
    assert not seen
    go(flow("You hum."), tmp_path)
    assert {name for name, *_ in seen} == {"loud-3"}  # somebody else. What the others did stays
    with pytest.raises(TypeError, match="docstring of the class"):
        type("Odd", (Worker,), {"role": "You sing."})


class Chief(Shared):
    "People of yours."

    def __init__(self):
        self.ann = Worker()

    @tool
    def hire(self, part: str):
        "Ann builds it. She cannot hire."
        start(self.ann.build, part)

    @tool
    def promote(self, part: str):
        "Ann builds it. From now on she can hire."
        self.ann.uses = [Chief]
        start(self.ann.build, part)


class Head(Agent):
    harness = h
    uses = [Chief]

    @task
    async def lead(self, goal: str) -> str:
        "Reach the goal."


def test_somebody_gets_a_tool_with_the_next_task(tmp_path):
    had = {}

    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if t.name.startswith("worker"):
            had[re.findall("part: (.*)", t.heard)[-1]] = t.name, t.has("chief_hire")
            return submit("build", "x")
        calls, over = [Call("chief_hire", {"part": "door"}), Call("chief_promote", {"part": "house"})], t.heard.count(" is over (")
        return calls[len(t.all_results)] if over == len(t.all_results) < 2 else submit("lead", "done") if over == 2 else "I wait."

    async def flow():
        with scope(Chief()):
            return await Head().lead("x")
    for _ in range(2):  # and the next run asks nobody
        assert go(flow(), tmp_path) == "done" and had == {"door": ("worker-1", False), "house": ("worker-1", True)}
    assert h.count("started", "worker-1") == 2


# one that knows what another one knows


class Loud(Worker):
    "You shout."


def test_who_knows_another_one_begins_with_his_conversation(tmp_path, asked):
    async def flow(cut=False):
        a = Worker()
        await a.build("door")
        b, c = Worker(knows=a), Loud(knows=a)
        await a.change("larger")
        if cut:
            raise Cut
        return await gather(b.change("smaller"), c.change("red"), a.change("blue"), Worker(knows=b).change("x"), return_exceptions=True), await b.change("again")
    with pytest.raises(Cut):
        go(flow(True), tmp_path)
    (b, c, a, x), again = go(flow(), tmp_path)
    assert b == "worker-2: door, smaller" and c == "loud-1: door, red" and a == "worker-1: door, larger, blue" and again == "worker-2: door, smaller, again"
    assert isinstance(x, RuntimeError)
    folders = [r["folder"] for r in rows(tmp_path, "select folder from agents where session!=''")]
    assert len({*folders}) == 3
    told = [r["text"] for r in rows(tmp_path, "select text from messages where agent='worker-2' and kind='opening' order by n")]
    assert ["work of somebody else" in t for t in told] == [True, False]
    asked.clear()
    assert go(flow(), tmp_path)[1] == again and asked == []
    settled(tmp_path)


def test_what_he_knows_ends_where_the_other_one_goes_on(tmp_path, asked, monkeypatch):
    monkeypatch.setattr(h, "lag", .03)

    async def flow(n):
        a = Worker()
        await a.build(f"door {n}")
        return await gather(*(Worker(knows=a).change(f"{i}") for i in range(5)), a.change("larger"))
    for n in range(5):
        assert not [x for x in go(flow(n), tmp_path)[:-1] if "larger" in x]


def test_who_knows_another_one_is_asked_again_when_that_one_has_corrected_his_work(tmp_path, asked):
    async def flow(least):
        a = Worker()
        with scope(principles=[Principle("Long enough.", functools.partial(longer, least))]):
            await a.build("door")
        return await Worker(knows=a).change("smaller")
    go(flow(3), tmp_path)
    h.plays(lambda t: "ok" if t.results and "Accepted" in t.results[-1] else submit("change" if "how: " in t.heard else "build", "x" * 99 + str(t.heard.count("Correct it"))))
    assert go(flow(50), tmp_path) == "x" * 99 + "1"


def longer(n, r):
    return len(r) >= n


def test_who_knows_another_one_is_somebody_else_when_that_one_is(tmp_path, asked):
    part = "door"

    async def flow():
        a = Worker()
        await a.build(part)
        return await Worker(knows=a).change("smaller")
    go(flow(), tmp_path)
    part = "window"
    assert "window, smaller" in go(flow(), tmp_path)


class Desk(Shared):
    "Where colleagues find each other."

    def __init__(self):
        self._over = asyncio.Event()

    @tool
    async def work(self):
        "Takes long."
        await self._over.wait()

    @tool
    async def ask(self, name: str, question: str) -> str:
        "A copy of a colleague answers, also while the colleague is at work."
        said = await Colleague(knows=name).answer(question)
        self._over.set()
        return said


class Colleague(Worker):
    uses = [Desk]

    @task
    async def answer(self, question: str) -> str:
        "Say what you know about it."


def test_a_tool_can_ask_a_copy_of_somebody_who_is_at_work(tmp_path):
    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "question: " in t.said:
            return submit("answer", f"{t.name} knows of {re.findall('part: (.*)', t.heard)}")
        if "part: a blue door" in t.heard:
            return submit("build", f"{t.all_results}, asked: {'question' in t.heard}") if t.results else Call("desk_work")
        return submit("build", t.results[-1]) if t.results else Call("desk_ask", {"name": "colleague-1", "question": "which colour?"})

    async def flow():
        with scope(Desk()):
            ann = asyncio.create_task(Colleague().build("a blue door"))
            await until(lambda: h.count("took", "colleague-1"))
            return await Colleague().build("the wall around it"), await ann
    assert go(flow(), tmp_path) == ("colleague-3 knows of ['a blue door']", "['Done.'], asked: False")
    told, = rows(tmp_path, "select text from messages where agent='colleague-3' and kind='opening'")
    assert "work of somebody else" in told["text"]
    assert go(flow(), tmp_path)[0].startswith("colleague-3") and h.count("started") == 3
    settled(tmp_path)


def test_only_a_tool_knows_somebody_by_name_and_only_if_he_has_begun(tmp_path):
    h.plays(lambda t: "ok" if "Accepted" in "".join(t.results) else submit("build", t.results[-1]) if t.results
            else Call("desk_ask", {"name": "colleague-7", "question": "where are you?"}))

    async def flow():
        with pytest.raises(TypeError, match="takes an agent"):
            Colleague(knows="colleague-7")
        with scope(Desk()):
            return await Colleague().build("door")
    assert go(flow(), tmp_path) == "Colleague(knows=...) takes somebody who has begun a task, and colleague-7 has not"


# where a run can be started


def test_a_second_run_in_the_same_program_begins_anew(tmp_path, asked):
    ann, team = Worker(), Team()

    async def flow():
        with scope(team):
            return await ann.build("a"), await ann.change("b"), await team.ann.build("c")
    first = go(flow(), tmp_path / "one")
    asked.clear()
    assert go(flow(), tmp_path / "one") == first and asked == []
    assert go(flow(), tmp_path / "two") == first and len(asked) == 3


def test_a_run_in_a_thread_beside_another_loop(tmp_path, asked):
    async def flow():
        return await Worker(principles=[Principle("Be quick.")]).build("door")

    async def notebook():
        return await asyncio.to_thread(run, flow(), tmp_path)
    assert asyncio.run(notebook()) == "worker-1: door"


def test_who_has_done_nothing_yet_can_be_known_by_nobody(tmp_path):
    async def main():
        dice(6)
        await Worker(knows=Worker()).change("smaller")
    with pytest.raises(RuntimeError, match="takes somebody who has done a task"):
        go(main(), tmp_path)


async def test_one_run_at_a_time(tmp_path):
    async def flow(n):
        h.plays(lambda t: "ok" if t.results else submit("build", "built"))
        return await Worker().build(n)
    both = await asyncio.gather(*(asyncio.to_thread(run, flow(n), tmp_path / n) for n in "ab"), return_exceptions=True)
    refused = [x for x in both if x != "built"]
    assert len(refused) == 1 and "already open" in str(refused[0])
    assert await asyncio.to_thread(run, flow("c"), tmp_path / "c") == "built"
