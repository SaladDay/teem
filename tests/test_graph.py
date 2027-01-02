"What a run looks like as a graph: which tasks came after which, who shares what in which scope, and what a program is going to do."
import asyncio
import json

import pretend
import pytest
from pretend import Call, Pretend, submit

from teem import Agent, GaveUp, Principle, Shared, gather, scope, task
from teem.look import whole
from teem.sketch import sketch
from teem.store import Store

h = Pretend("test_graph")


class Board(Shared):
    def __init__(self):
        self.notes = []


class Library(Shared):
    def __init__(self):
        self.facts = []


class Worker(Agent):
    harness = h

    @task
    async def do(self, what: str, known: str = "", goal: str = "") -> str:
        "Do it."


class Member(Worker):
    uses = [Board]


class Reader(Worker):
    uses = [Library]


class Judge(Agent):
    harness = h

    @task
    async def choose(self, drafts: list[str]) -> str:
        "Which one is the best?"


def brain(t):
    return "ok" if t.results else submit("choose", "the best") if t.name.startswith("judge") else submit("do", f"result of {t.name}")


def drawn(flow, folder):
    "The graph of this flow when it is over; and of each task, known by its input, after which ones it came and whose results went into it."
    h.plays(brain)
    pretend.go(flow, folder, limit=15)
    return read(folder)


def read(folder):
    store = Store(folder / "run.db")
    _, graph = whole(store)
    what = {str(c["id"]): json.loads(c["args"]).get("what", "judge") for c in store.all("select id, args from calls")}
    store.close()

    def names(of):
        return sorted(what[i] for i in (graph.sets[of] if isinstance(of, str) else of))
    return graph, {what[id]: (names(t.after), names(t.parts)) for id, t in graph.tasks.items()}


def test_a_squad_stands_in_a_scope_of_its_own(tmp_path):
    "Two groups, each with a board of its own: who belongs to which, and what each is about."
    async def squad(goal):
        with scope(Board(), principles=["Be kind."]):
            return await gather(*(Member().do(what, goal=goal) for what in ("for", "against")))

    async def flow():
        await gather(squad("tides"), squad("wind"))
    graph, _ = drawn(flow(), tmp_path)
    assert sorted((s.about, len(s.things), len(s.rules)) for s in graph.scopes.values()) == [("tides", 1, 1), ("wind", 1, 1)]
    assert sorted((graph.scopes[t.scope].about, t.about) for t in graph.tasks.values()) == [("tides", "against"), ("tides", "for"), ("wind", "against"), ("wind", "for")]


def test_one_board_for_two_scopes_makes_one_around_them(tmp_path):
    async def flow():
        board = Board()

        async def group(goal):
            with scope(board, Library(), principles=[f"Think of {goal}."]):
                return await gather(Member().do("write", goal=goal), Reader().do("read", goal=goal))
        await gather(group("tides"), group("wind"))
    graph, _ = drawn(flow(), tmp_path)
    inner = [graph.scopes[t.scope] for t in graph.tasks.values()]
    around = {s.up for s in inner}
    assert len(around) == 1 and [t.split("/")[-1].split(":")[0] for t in graph.scopes[around.pop()].things] == ["Board"]
    assert all([t.split("/")[-1].split(":")[0] for t in s.things] == ["Library"] for s in inner)


def test_what_came_after_what_is_known_also_where_no_result_was_passed_on(tmp_path):
    async def chain(side):
        await Worker().do(f"{side} a")
        await Worker().do(f"{side} b")

    async def flow():
        await Worker().do("begin")
        await gather(chain("left"), chain("right"))
        return await Worker().do("end")
    _, rows = drawn(flow(), tmp_path)
    assert {what: after for what, (after, _) in rows.items()} == {
        "begin": [], "left a": ["begin"], "right a": ["begin"], "left b": ["left a"], "right b": ["right a"], "end": ["left b", "right b"]}


def test_who_goes_on_while_another_one_is_at_work_does_not_come_after_that_one(tmp_path):
    over = asyncio.Event()

    async def slow(t):
        if "what: two" in t.said:
            await over.wait()
        return brain(t)

    async def flow():
        one, two = asyncio.create_task(Worker().do("one")), asyncio.create_task(Worker().do("two"))
        await Worker().do("next", await one)
        over.set()
        await two
        await Worker().do("end")
    h.plays(slow)
    pretend.go(flow(), tmp_path, limit=15)
    _, rows = read(tmp_path)
    assert rows["next"] == (["one"], ["one"]) and rows["end"] == (["next", "two"], [])


def test_a_text_that_was_chosen_comes_from_who_chose_it(tmp_path):
    async def flow():
        drafts = await gather(*(Worker().do(n) for n in ("one", "two")))
        await Judge().choose(drafts)
        return await Worker().do("polish", drafts[0])
    graph, rows = drawn(flow(), tmp_path)
    assert rows["judge"] == (["one", "two"], ["one", "two"]) and rows["polish"] == (["judge"], ["judge"])
    assert len(graph.sets) == 1  # written once, for both
    assert [graph.tasks[i].about for i in graph.last] == ["polish"]  # what the flow has returned is his work


def test_with_whom_a_run_has_failed(tmp_path):
    def gives_up(t):
        return brain(t) if "what: fine" in t.said or t.results else Call("give_up", {"reason": "no wood"})

    async def flow():
        await gather(Worker().do("fine"), Worker().do("roof"))
    h.plays(gives_up)
    with pytest.raises(GaveUp):
        pretend.go(flow(), tmp_path, limit=15)
    graph, _ = read(tmp_path)
    assert [(graph.tasks[i].about, graph.tasks[i].state) for i in graph.last] == [("roof", "open")]  # the next run tries again


def test_a_run_of_an_older_version_is_read_from_its_times(tmp_path):
    async def squad(goal):
        with scope(Board()):
            await gather(*(Member().do(f"{goal} {n}", goal=goal) for n in "ab"))

    async def flow():
        await gather(squad("tides"), squad("wind"))
        await Worker().do("end")
    graph, rows = drawn(flow(), tmp_path)
    store = Store(tmp_path / "run.db", write=True)
    store.db.execute("delete from events where kind='inside'")
    store.db.execute("delete from meta where k='scopes'")
    store.close()
    older, old = read(tmp_path)
    assert old == rows and old["end"] == (["tides a", "tides b", "wind a", "wind b"], [])
    for g in (graph, older):
        squads = {t.scope for t in g.tasks.values() if t.scope}
        assert sorted(sorted(t.about for t in g.tasks.values() if t.scope == s) for s in squads) == [["tides a", "tides b"], ["wind a", "wind b"]]


def test_what_was_done_before_stays_in_the_graph_when_the_program_has_grown(tmp_path):
    async def flow(more):
        await Worker().do("a")
        if more:
            await Worker().do("b")
    drawn(flow(False), tmp_path)
    graph, rows = drawn(flow(True), tmp_path)
    assert rows == {"a": ([], []), "b": (["a"], [])} and [t.state for t in graph.tasks.values()] == ["done", "done"]


# What a program is going to do

async def helper(what):
    plan = await Worker().do(what)
    return await Worker().do("next", plan)


async def once(what):
    return await Worker().do(what)


async def straight(goal):
    return await Judge().choose([await Worker().do(goal)])


async def beside(goal):
    found = await gather(helper("a"), once("b"), *(Worker().do(x) for x in ("c", "d", "e")))
    return await Judge().choose(found)


async def unknown(goal):
    parts = (await Worker().do(goal)).split()
    with scope(Board(), Library()):
        return await Judge().choose(await gather(*(Member().do(p) for p in parts)))


async def again(goal):
    writer, text = Worker(), ""
    for _ in range(3):
        text = await writer.do(goal, text)
        await Judge().choose([text])


async def asks_itself(n):
    await Worker().do("x")
    return await asks_itself(n - 1)


async def squad(goal, parts):
    people = [Member() for _ in parts]
    with scope(Board()):
        found = await gather(*(p.do(x) for p, x in zip(people, parts)))
    return people[0], found


async def squads():
    "Who speaks for a squad has been in it: the plan follows him through lists, and back out of a function."
    teams = await gather(*(squad(goal, parts) for goal, parts in {"a": ["1", "2"], "b": ["3"]}.items()))
    with scope(Board()):
        return await gather(*(speaker.do("meet", known) for speaker, known in teams))


async def knows():
    scout = Reader()
    with scope(Library()):
        await scout.do("look")
        tries = [Reader(knows=scout) for _ in range(3)]
        found = await gather(*(t.do("try") for t in tries))
        return await next(t for t, x in zip(tries, found) if x).do("finish")


async def village(people):
    "Each place is there once, and everybody goes from one to another: those who are at one place are in one room."
    places, library = {name: Board() for name in ("inn", "school")}, Library()

    async def day(way):
        with scope(library):
            for place in way:
                with scope(places[place], Board()):
                    await Member().do("look")
    await gather(*(day(way) for way in people))


@pytest.mark.parametrize(("flow", "steps", "rooms"), [
    (squads(), [("Member", 0, [], 0, 0), ("Member", 2, [0], 3, 1)], [(-1, ["Board"], 2, "squad"), (-1, ["Board"], 1, "")]),
    (knows(), [("Reader", 1, [], 0, 0), ("Reader", 3, [0], 1, 0), ("Reader", 1, [0, 1], 2, 0)], [(-1, ["Library"], 1, "")]),
    (straight("x"), [("Worker", 1, [], 0, -1), ("Judge", 1, [0], 0, -1)], []),
    (beside("x"), [("Worker", 1, [], 0, -1), ("Worker", 1, [0], 1, -1), ("Worker", 1, [], 0, -1), ("Worker", 3, [], 0, -1), ("Judge", 1, [1, 2, 3], 3, -1)], []),
    (unknown("x"), [("Worker", 1, [], 0, -1), ("Member", 0, [0], 1, 0), ("Judge", 1, [1], 1, 0)], [(-1, ["Board", "Library"], 1, "")]),
    (again("x"), [("Worker", 1, [], 0, -1), ("Judge", 3, [0], 1, -1)], []),
    (asks_itself(3), [("Worker", 1, [], 0, -1)], []),
    (village(["ab", "ba"]), [("Member", 0, [], 0, 2)], [(-1, ["Library"], 1, ""), (0, ["Board"], 2, ""), (1, ["Board"], 0, "day")]),
])
def test_what_a_program_is_going_to_do_is_read_from_its_source(flow, steps, rooms):
    plan = sketch(flow)
    flow.close()
    assert [(s["kind"], s["n"], s["ups"], s["phase"], s["room"]) for s in plan["steps"]] == steps
    assert [(r["up"], r["things"], r["n"], r["name"]) for r in plan["rooms"]] == rooms


def test_a_rule_is_written_down_once_and_where_it_holds(tmp_path):
    async def flow():
        rule = Principle("Say where it is from.", check=lambda result: True)
        with scope(principles=[rule]):
            await gather(*(Worker(principles=["Be short."]).do(x) for x in "ab"))
    graph, _ = drawn(flow(), tmp_path)
    store = Store(tmp_path / "run.db")
    assert store.know("rules") == [["Say where it is from.", True], ["Be short.", False]]
    assert [s.rules for s in graph.scopes.values()] == [[0]] and [t.rules for t in graph.tasks.values()] == [[1], [1]]
