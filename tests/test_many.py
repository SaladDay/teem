"300 agents at once, with everything that can come in between."
import asyncio
import random
import time
from collections import Counter

import pytest
from pretend import Call, Pretend, go, rows, settled, submit, until

from teem import Agent, GaveUp, Principle, Shared, gather, scope, start, task, tell, tool

h = Pretend("test_many", think=.05, lag=.02)
TEAMS = 30


def three_words(result):
    return len(result.split()) == 3


class Desk(Shared):
    "Where work is handed out and news are told."

    def __init__(self):
        self.log, self.inside, self.hired = [], [], []

    @tool
    def hire(self, part: str):
        "Let a worker build a part. Asking twice is harmless."
        if part not in self.hired:
            self.hired.append(part)
            start(Worker.build, part)

    @tool
    def look(self) -> str:
        "Who is here?"
        return ", ".join(self.inside)

    @tool
    def news(self) -> bool:
        "Tell somebody the news."
        return tell(random.choice(self.inside), "news: it rains")

    @tool
    async def measure(self) -> str:
        "Takes a while."
        await asyncio.sleep(random.uniform(0, .05))
        return "long"

    def joined(self, who):
        self.inside.append(who)
        return "Welcome."

    def left(self, who):
        self.inside.remove(who)

    def ended(self, job):
        self.log.append(job.result or job.error)
        super().ended(job)


class Worker(Agent):
    harness = h
    uses = [Desk]
    principles = [Principle("Use three words.", three_words)]

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Planner(Worker): ...


@h.plays
def brain(t):
    "Looks at the whole conversation, not only at what was said last: anything may have come in between."
    if t.results and (t.answers("submit_build") or t.answers("give_up")) and "Use three words" not in t.results[-1]:
        return "ok"
    if "hopeless" in t.heard:
        return Call("give_up", {"reason": "it is hopeless"})
    if t.name.startswith("planner"):
        if sum("interrupted" not in a for a in t.answers("hire")) < 4:
            return [Call("desk_hire", {"part": f"part {t.name} {i}"}) for i in range(4)]
        return submit("build", "all is built") if t.heard.count("a good part") >= 4 else "ok"
    dice = random.Random(f"{t.name} {len(t.all_results)}")
    if len(t.all_results) < 2:
        return dice.choice([Call("desk_look"), Call("desk_measure"), [Call("desk_measure"), Call("desk_news")]])
    return submit("build", dice.choice(["a good part", "a good part", "bad"]))


async def humans():
    "Talk to anybody at any time, but not without end: a result does not count while something said is unread."
    dice, said = random.Random(1), Counter()
    while True:
        await asyncio.sleep(.05)
        if here := [w for w in h.seated if said[w] < 3]:
            said[who := dice.choice(here)] += 1
            h.human(who, "how is it going?")


async def team(n):
    with scope(desk := Desk()):
        plan = await Planner().build(f"plan {n}")
        parts = await gather(*(Worker().build(f"part {n}.{i}") for i in range(4)))
        with pytest.raises(GaveUp):
            await Worker().build(f"hopeless {n}")
    return plan, parts, desk


def test_300_agents_with_humans_and_a_dying_server(tmp_path):
    async def dying_server():
        for n in (60, 160):
            await until(lambda n=n: len(rows(tmp_path, "select id from calls where state='done'")) >= n)
            h.server_dies()

    async def flow():
        trouble = [asyncio.create_task(humans()), asyncio.create_task(dying_server())]
        done = await gather(*(team(n) for n in range(TEAMS)))
        for t in trouble:
            t.cancel()
        return done

    begun = time.perf_counter()
    done = go(flow(), tmp_path, at_once=64, limit=50)
    took = time.perf_counter() - begun
    for plan, parts, desk in done:
        assert plan == "all is built" and parts == ["a good part"] * 4
        assert desk.log == ["a good part"] * 4 and desk.inside == []
    assert len(rows(tmp_path, "select name from agents")) == TEAMS * 10
    assert h.count("lost") == 2 and h.count("human") > 20 and h.working == []
    settled(tmp_path)
    assert took < 25
