"Objects that several agents use: their tools, hooks and what is kept of them."
import asyncio
import random
import threading

import pytest
from pretend import Call, Pretend, go, rows, settled, state, submit, until

from teem import Agent, File, Shared, caller, scope, start, task, tell, tool

h = Pretend("test_shared")


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."


def polish(what: str) -> str:
    "Polish something."
    return f"{what} shines"


class Box(Shared):
    "A box with a lid."

    def __init__(self, size: int = 1, label: str = ""):
        self.size, self.label, self.items, self.index = size, label, [], {}
        self._opened = 0

    def tools(self):
        return [*super().tools(), tool(polish)]

    @tool
    def put(self, x: str) -> int:
        "Put something in."
        self.items.append(x)
        self._opened += 1
        return len(self.items)

    @tool
    def take_too_much(self) -> str:
        "Always fails."
        self.items.append("half done")
        tell(caller(), "you have it")
        start(Worker.build, "a bigger box")
        raise ValueError("no room for that")

    @tool
    async def slowly(self) -> str:
        "Puts one in, waits, and fails after the second."
        self.items.append("first")
        await asyncio.sleep(.01)
        self.items.append("second")
        raise ValueError("dropped it")

    @tool
    def keep(self, f: File) -> str:
        "Keep a file."
        self.items.append(f)
        return f"kept {f.name}"

    @tool
    def fill(self, n: int):
        "Fill it up."
        self.items = [f"item {i}" for i in range(n)]
        self.index = {f"item {i}": i for i in range(n)}

    @tool
    def tidy(self):
        "Throw some out, everywhere."
        del self.items[700:710], self.items[-900:], self.index["item 5"], self.index["item 2500"]
        self.items[3] = "another"
        self.items.insert(1200, "in between")
        self.index["new"] = [1, 2, {"three": 3}]

    @tool
    def roll(self) -> float:
        "Roll a die."
        self._opened += 1
        return random.random()


class Packer(Worker):
    uses = [Box]


class Club(Shared):
    "A club with a password."

    def __init__(self):
        self.log = []

    def joined(self, who):
        self.log.append(f"+{who}")
        return "the password is swordfish"

    def left(self, who):
        self.log.append(f"-{who}")


class SlowClub(Club):
    async def joined(self, who):
        await asyncio.sleep(.02)
        return super().joined(who)

    async def left(self, who):
        await asyncio.sleep(.02)
        super().left(who)


def test_an_agent_sees_what_an_object_is_and_its_tools(tmp_path):
    turns = []

    @h.plays
    def brain(t):
        turns.append(t)
        return [Call("box_put", {"x": "a cup"}), Call("box_polish", {"what": "the cup"}), submit("build", "done"), "ok"][len(t.results)]

    async def flow():
        with scope(Box()):
            await Packer().build("door")

    go(flow(), tmp_path)
    assert "A box with a lid." in turns[0].system + turns[0].said and turns[0].has("teem_box_put")
    assert turns[2].results[0] == "1" and "the cup shines" in turns[2].results[1]


def test_wrong_arguments_are_refused_with_a_reason(tmp_path):
    @h.plays
    def brain(t):
        return [Call("box_put", {"y": "a cup"}), submit("build", t.results[0] if t.results else ""), "ok"][len(t.results)]

    async def flow():
        box = Box()
        with scope(box):
            why = await Packer().build("door")
        assert box.items == []
        return why

    assert "x" in go(flow(), tmp_path)


def test_a_tool_that_fails_leaves_nothing_behind(tmp_path):
    @h.plays
    def brain(t):
        last = t.results[-1] if t.results else ""
        return [Call("box_put", {"x": "a cup"}), Call("box_take_too_much"), submit("build", last), "ok"][len(t.results)]

    async def flow():
        box = Box()
        with scope(box):
            assert "no room for that" in await Packer().build("door")
            with pytest.raises(ValueError, match="no room"):
                box.take_too_much()
        assert box.items == ["a cup"]

    go(flow(), tmp_path)
    assert rows(tmp_path, "select id from jobs") == [] and rows(tmp_path, "select id from messages where kind='tell'") == []


def test_an_async_tool_that_fails_loses_only_the_last_stretch(tmp_path):
    @h.plays
    def brain(t):
        return [Call("box_slowly"), submit("build", t.results[-1] if t.results else ""), "ok"][len(t.results)]

    async def flow():
        box = Box()
        with scope(box):
            assert "dropped it" in await Packer().build("door")
        return box.items

    assert go(flow(), tmp_path) == ["first"]
    assert go(flow(), tmp_path) == ["first"]


def test_an_object_can_keep_files(tmp_path):
    @h.plays
    def brain(t):
        (t.folder / "cup.txt").write_text("a cup" if not t.results else "broken")
        return [Call("box_keep", {"f": "cup.txt"}), submit("build", "done"), "ok"][len(t.results)]

    async def flow():
        box = Box()
        with scope(box):
            await Packer().build("door")
            return box.items[0].text()

    assert go(flow(), tmp_path) == "a cup"
    assert go(flow(), tmp_path) == "a cup"


def test_state_is_kept_but_not_what_starts_with_an_underscore(tmp_path):
    size = 1

    async def flow():
        box = Box(size)
        with scope(box):
            box.put("a cup")
        return box.items, box._opened, box.size

    assert go(flow(), tmp_path) == (["a cup"], 1, 1)
    size = 5  # new constructor arguments count
    assert go(flow(), tmp_path) == (["a cup"], 0, 5)


def test_an_object_can_be_used_by_the_flow_before_its_scope(tmp_path):
    @h.plays
    def brain(t):
        return [Call("box_put", {"x": "a plate"}), submit("build", t.results[0] if t.results else ""), "ok"][len(t.results)]

    async def flow():
        box = Box()
        box.put("a cup")
        with scope(box):
            assert await Packer().build("door") == "2"
        box.put("a fork")
        return box.items

    assert go(flow(), tmp_path) == ["a cup", "a plate", "a fork"]
    assert go(flow(), tmp_path) == ["a cup", "a plate", "a fork"]


def test_long_lists_and_dicts_come_back_as_they_were(tmp_path):
    async def flow():
        box = Box()
        with scope(box):
            box.fill(3000)
            box.tidy()
        return box.items, box.index

    first = go(flow(), tmp_path)
    assert len(first[0]) == 2091 and len(first[1]) == 2999
    assert go(flow(), tmp_path) == first


def test_an_attribute_that_cannot_be_saved_is_named(tmp_path):
    class Shop(Shared):
        def __init__(self):
            self.goods, self.door = [], threading.Lock()

    async def flow():
        with scope(Shop()):
            pass

    with pytest.raises(Exception, match="door"):
        go(flow(), tmp_path)


def test_a_tool_called_from_the_flow_is_a_recorded_step(tmp_path):
    async def flow():
        box = Box()
        with scope(box):
            return box.roll(), box.roll(), box._opened

    a, b, n = go(flow(), tmp_path)
    assert a != b and n == 2
    assert go(flow(), tmp_path) == (a, b, 0)


@pytest.mark.parametrize("kind", [Club, SlowClub])
def test_joined_and_left_run_once_for_every_call(tmp_path, kind):
    heard = []

    class Member(Worker):
        uses = [kind]

    @h.plays
    def brain(t):
        heard.append(t.heard)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        club, m = kind(), Member()
        with scope(club):
            await m.build("door")
            if kind is Club:
                assert club.log[-1] == "-member-1"  # before the flow goes on
            await m.build("window")
        return club

    assert go(flow(), tmp_path).log == ["+member-1", "-member-1"] * 2
    assert heard[-1].count("swordfish") == 2
    settled(tmp_path)


@pytest.mark.parametrize("hook", ["joined", "left"])
def test_a_bug_in_a_hook_ends_the_run(tmp_path, hook):
    def broken(self, who):
        raise KeyError("a bug")

    Bad = type("Bad", (Shared,), {hook: broken, "__doc__": "Broken."})

    class Member(Worker):
        uses = [Bad]

    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "done")

    async def flow():
        with scope(Bad()):
            await Member().build("door")

    with pytest.raises(KeyError):
        go(flow(), tmp_path)


def test_agents_can_be_asked_inside_a_tool(tmp_path):
    class Desk(Shared):
        @tool
        async def expert(self, q: str) -> str:
            "Ask an expert."
            return await Worker().build(q)

    class Planner(Worker):
        uses = [Desk]

    @h.plays
    def brain(t):
        if t.name.startswith("worker"):
            return "ok" if t.results else submit("build", "42")
        return [Call("desk_expert", {"q": "what?"}), submit("build", t.results[-1] if t.results else ""), "ok"][len(t.results)]

    async def flow():
        with scope(Desk()):
            return await Planner().build("door")

    assert go(flow(), tmp_path, at_once=1) == "42"
    settled(tmp_path)


def test_an_async_tool_is_cancelled_when_the_turn_ends(tmp_path):
    sitting, ended = asyncio.Event(), []

    class Chair(Shared):
        @tool
        async def sit(self) -> str:
            "Sit down for an hour."
            sitting.set()
            try:
                await asyncio.sleep(3600)
            finally:
                ended.append(caller())

    class Sitter(Worker):
        uses = [Chair]

    @h.plays
    def brain(t):
        if "stand up" in t.said:
            return "ok" if t.results else submit("build", "done")
        return Call("chair_sit")

    async def flow():
        with scope(Chair()):
            call = asyncio.create_task(Sitter().build("door"))
            await sitting.wait()
            h.human_stop("sitter-1")
            await until(lambda: ended == ["sitter-1"])
            await until(lambda: state(tmp_path, "sitter-1") == "held")
            h.human("sitter-1", "stand up")
            return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


class Items(Shared):
    "Things to do."

    def __init__(self):
        self.items, self.by = [{"n": 0, "state": "open"}, {"n": 1, "state": "open"}], {"a": {"state": "open"}}

    @tool
    async def work(self):
        "Work on the first ones."
        one, a = self.items[0], self.by["a"]
        one["state"] = a["state"] = "running"
        await asyncio.sleep(.2)
        one["state"] = a["state"] = "done"

    @tool
    def add(self):
        "Fails."
        self.items.insert(0, {"n": -1})
        self.by["b"] = 1
        raise ValueError("no")


def test_a_failing_tool_does_not_take_things_out_of_the_hands_of_a_sleeping_one(tmp_path):
    h.plays(lambda t: "ok" if t.answers("submit_build") else submit("build", "x") if t.results else [Call("items_work"), Call("items_add"), Call("items_add")])

    async def flow():
        with scope(s := Items()):
            await Worker(uses=[Items]).build("x")
            return s.items, s.by
    done = [{"n": 0, "state": "done"}, {"n": 1, "state": "open"}], {"a": {"state": "done"}}
    assert go(flow(), tmp_path) == done and go(flow(), tmp_path) == done


class Door(Shared):
    async def joined(self, who):
        return await Worker().build("a welcome")


def test_no_agents_while_joining(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))

    async def flow():
        with scope(Door()):
            return await Worker(uses=[Door]).build("x")
    with pytest.raises(RuntimeError, match="no agents in joined"):
        go(flow(), tmp_path)


class Late(Shared):
    async def left(self, who):
        await asyncio.sleep(.05)
        raise OSError("disk full")


def test_a_hook_that_fails_after_the_flow_is_over_is_not_hidden(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))

    async def flow():
        with scope(Late()):
            return await Worker(uses=[Late]).build("x")
    with pytest.raises(OSError, match="disk full"):
        go(flow(), tmp_path)
    assert rows(tmp_path, "select v from meta where k='state'") == [{"v": '"failed"'}]
