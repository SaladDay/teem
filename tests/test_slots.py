"Who may work when: `at_once` slots, and who gives his up."
import asyncio

from pretend import Call, Pretend, go, settled, state, submit, until

from teem import Agent, Principle, Shared, gather, scope, task, tell, tool

h = Pretend("test_slots")


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Bell(Shared):
    "A bell and a place where four have to meet."

    def __init__(self):
        self._four = asyncio.Barrier(4)

    @tool
    def ring(self, who: str) -> str:
        "Wake somebody up."
        return str(tell(who, "wake up"))

    @tool
    async def meet(self) -> str:
        "Wait until four are here."
        await self._four.wait()
        return "all here"


class Guest(Worker):
    uses = [Bell]


def test_never_more_turns_than_slots(tmp_path):
    @h.plays
    async def brain(t):
        await asyncio.sleep(.02)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        await gather(*(Worker().build(f"{i}") for i in range(12)))

    go(flow(), tmp_path, at_once=3)
    assert 1 < h.peak <= 3
    settled(tmp_path)


def test_async_tools_and_checks_give_the_slot_to_others(tmp_path):
    together = asyncio.Barrier(4)

    async def check(result):
        await together.wait()

    @h.plays
    async def brain(t):
        await asyncio.sleep(.01)
        return [Call("bell_meet"), submit("build", "done"), "ok"][len(t.results)]

    async def flow():
        with scope(Bell()):
            await gather(*(Guest(principles=[Principle("Together.", check)]).build(f"{i}") for i in range(4)))

    go(flow(), tmp_path, at_once=2)
    assert h.peak <= 2
    settled(tmp_path)


class Desk(Shared):
    "Somebody to ask."

    @tool
    async def ask(self, what: str) -> str:
        "Somebody new answers."
        return await Worker().build(what)


class Asker(Worker):
    uses = [Desk]


def test_whom_a_tool_waits_for_does_not_stand_in_the_line(tmp_path):
    order = []

    @h.plays
    async def brain(t):
        await asyncio.sleep(.02)
        if not t.all_results:
            order.append(t.name)
        if "ask" in t.heard and not t.all_results:
            return Call("desk_ask", {"what": "quick"})
        return "ok" if "Accepted" in "".join(t.results) else submit("build", "done")

    async def flow():
        with scope(Desk()):
            asker = asyncio.create_task(Asker().build("ask"))
            await until(lambda: h.working == ["asker-1"])
            await gather(asker, *(Worker().build(f"{i}") for i in range(5)))

    go(flow(), tmp_path, at_once=1)
    assert order.index("worker-6") == 2 and len(order) == 7  # one was let in when the asker gave up his slot
    settled(tmp_path)


def test_waiting_gives_the_slot_to_others(tmp_path):
    @h.plays
    def brain(t):
        if "sleep" not in t.heard:
            return [Call("bell_ring", {"who": "guest-1"}), submit("build", "rang"), "ok"][len(t.all_results)]
        if t.results:
            return "ok"
        return submit("build", "awake") if "wake up" in t.said else Call("wait", {"reason": "the bell"})

    async def flow():
        with scope(Bell()):
            sleeper = asyncio.create_task(Guest().build("sleep"))
            await until(lambda: state(tmp_path, "guest-1") == "waiting")
            return await Guest().build("ring"), await sleeper

    assert go(flow(), tmp_path, at_once=1) == ("rang", "awake")
    settled(tmp_path)


def test_a_human_wakes_an_agent_even_without_a_free_slot(tmp_path):
    free = asyncio.Event()

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "sleep" in t.heard:
            if "now" not in t.said:
                return Call("wait", {"reason": "somebody"})
            free.set()
        elif "block" in t.heard:
            await free.wait()
        await asyncio.sleep(.02)
        return submit("build", "done")

    async def flow():
        calls = [asyncio.create_task(Worker().build("sleep"))]
        await until(lambda: state(tmp_path, "worker-1") == "waiting")
        calls.append(asyncio.create_task(Worker().build("block")))
        await until(lambda: h.working == ["worker-2"])
        h.human("worker-1", "now")
        await gather(*calls)
        await until(lambda: not h.working)
        h.peak = 0
        await gather(*(Worker().build(f"{i}") for i in range(4)))
        assert h.peak == 1  # the slot too many is gone again

    go(flow(), tmp_path, at_once=1)
    settled(tmp_path)
