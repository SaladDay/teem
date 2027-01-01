"The same command again, after the program was changed or cut short."
import asyncio
import random
from typing import Annotated

import pytest
from pretend import Call, Pretend, go, rows, settled, state, submit, until
from pydantic import AfterValidator

from teem import Agent, GaveUp, Principle, Shared, caller, gather, scope, task, tell, tool

h = Pretend("test_resume")
WORDS = ("apple", "pear", "plum", "goal")
FILE = '''
class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "{build}"

    @task
    async def review(self, what: str) -> str:
        "{review}"
'''


def worker(build="Build one part.", review="Review the work.", **settings) -> type[Agent]:
    "The class Worker as it stands in the file at the moment of a run."
    space = {"Agent": Agent, "task": task, "h": h, "__name__": __name__}
    exec(FILE.format(build=build, review=review), space)
    return type("Worker", (space["Worker"],), settings)


class Cut(Exception):
    "The run ends in the middle."


@pytest.fixture
def asked():
    "What the agents were asked to do, in order. They do it at once, and never answer the same twice."
    asked, n = [], iter(range(1, 100))

    @h.plays
    def brain(t):
        if t.results:
            return "ok"
        verb, word = "build" if "Build" in t.said else "review", next(w for w in WORDS if w in t.said)
        asked.append(f"{verb} {word}")
        return submit(verb, f"{word} {next(n)}")
    return asked


# what is done stays done


def test_the_second_run_asks_nobody(tmp_path, asked):
    W = worker()

    async def flow():
        parts = await gather(W().build("apple"), W().build("pear"))
        return await W().review(" and ".join(parts))

    first = go(flow(), tmp_path)
    assert len(asked) == 3
    assert go(flow(), tmp_path) == first
    assert len(asked) == 3 and h.count("started") == 3


def test_a_changed_task_is_done_again_with_what_depends_on_it(tmp_path, asked):
    W = worker()

    async def flow():
        apple = await W().build("apple")
        return await W().review(apple), await W().build("pear")

    first = go(flow(), tmp_path)
    W = worker(review="Review the work twice.")
    asked.clear()
    go(flow(), tmp_path)
    assert asked == ["review apple"]
    W = worker(build="Build one part well.")
    asked.clear()
    go(flow(), tmp_path)
    assert asked == ["build apple", "review apple", "build pear"]
    W = worker()
    asked.clear()
    assert go(flow(), tmp_path) == first and asked == []  # an edit taken back finds the old answers


def test_a_changed_argument_and_an_inserted_branch_touch_nothing_else(tmp_path, asked):
    W, parts = worker(), ["apple", "pear"]

    async def flow():
        return dict(zip(parts, await gather(*(W().build(p) for p in parts))))

    first = go(flow(), tmp_path)
    parts = ["goal", "apple", "plum"]
    asked.clear()
    assert go(flow(), tmp_path)["apple"] == first["apple"]
    assert sorted(asked) == ["build goal", "build plum"]


def test_changed_class_settings_redo_nothing(tmp_path, asked):
    W = worker(model="p/a", principles=["Be quick."])

    async def flow():
        return await W().build("apple")

    first = go(flow(), tmp_path)
    W = worker(model="p/b", principles=["Be careful."], tools=["read"])
    assert go(flow(), tmp_path) == first and len(asked) == 1


@pytest.mark.parametrize("before, after, again", [
    ({"model": "p/a"}, {"model": "p/b"}, True), ({}, {"tools": ["read"]}, True), ({"principles": ["A."]}, {"principles": ["B."]}, True),
    ({}, {"folder": "app"}, True)])
def test_changed_settings_of_an_instance(tmp_path, asked, before, after, again):
    W, settings = worker(), before

    async def flow():
        return await W(**settings).build("apple")

    go(flow(), tmp_path)
    settings = after
    go(flow(), tmp_path)
    assert len(asked) == 1 + again


def test_two_classes_with_the_same_task_do_not_swap_their_answers(tmp_path, asked):
    class Careful(worker()): ...
    class Fast(worker()): ...
    pair = [Careful, Fast]

    async def flow():
        return dict(zip([c.__name__ for c in pair], await gather(*(c().build("apple") for c in pair))))

    first = go(flow(), tmp_path)
    pair.reverse()
    assert go(flow(), tmp_path) == first and len(asked) == 2


def test_only_positional_text_arguments_of_a_used_object_count(tmp_path, asked):
    class Repo(Shared):
        def __init__(self, path: str, size: int, hint: str = ""):
            self.path, self.size, self.hint = path, size, hint

    W, repo = worker(uses=[Repo]), lambda: Repo("./old", 1)

    async def flow():
        with scope(repo()):
            return await W().build("apple")

    first = go(flow(), tmp_path)
    repo = lambda: Repo("./old", 2, hint="be quick")
    assert go(flow(), tmp_path) == first
    repo = lambda: Repo("./new", 2)
    assert go(flow(), tmp_path) != first
    assert len(asked) == 2


def test_two_instances_keep_their_own_next_calls(tmp_path, asked):
    W, n = worker(), 2

    async def flow():
        peers = [W() for _ in range(n)]
        await gather(*(p.build("goal") for p in reversed(peers)))
        await gather(*(p.review("goal") for p in reversed(peers)))

    go(flow(), tmp_path)
    n = 3
    go(flow(), tmp_path)
    assert len(asked) == 6
    assert rows(tmp_path, "select b.id from calls a join calls b on b.prev = a.id where a.agent != b.agent") == []
    assert len({r["prev"] for r in rows(tmp_path, "select prev from calls where prev is not null")}) == 3


# recorded steps and objects


class Dice(Shared):
    def __init__(self):
        self.rolled = []

    @tool
    def roll(self) -> float:
        "Roll a die."
        self.rolled.append(random.random())
        return self.rolled[-1]


@pytest.mark.parametrize("shares", [{"uses": [Dice]}, {"folder": "all"}, {}])
def test_what_saw_shared_things_is_repeated_when_somebody_before_it_who_had_them_too_is_asked_anew(tmp_path, asked, shares):
    W, judge = worker(**shares), worker(**shares)

    async def flow():
        dice = Dice()
        with scope(dice):
            await W().build("apple")
            return dice.roll(), await judge().review("goal"), len(dice.rolled)

    first = go(flow(), tmp_path)
    assert go(flow(), tmp_path) == first
    W = worker(build="Build one part well.", **shares)
    second = go(flow(), tmp_path)
    judge_again, roll_again = bool(shares), "uses" in shares  # who works in the same folder has not touched the dice
    assert (second[0] != first[0], second[1] != first[1], second[2]) == (roll_again, judge_again, 1 + roll_again)
    assert go(flow(), tmp_path) == second and len(asked) == (4 if shares else 3)


def test_equal_teams_do_not_swap_their_judges(tmp_path):
    said = []

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "Review" in t.said:
            if hold and "team 1" in t.said:
                await asyncio.sleep(60)
            said.append(t.name)
            return submit("review", f"judged {t.name}")
        return submit("build", "x")

    async def team(i):
        with scope(Dice()):
            await W().build(f"team {i}")
            return await worker(uses=[Dice])().review("the work")

    async def flow():
        a = asyncio.create_task(team(0))
        first = await a
        if hold:
            raise Cut
        return first, await team(1)
    W, hold = worker(uses=[Dice]), ["hold"]
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    W = worker(build="Build it well.", uses=[Dice])
    a, b = go(flow(), tmp_path)
    assert a != b and len(said) == 3  # both teams were judged anew


@pytest.mark.parametrize("how", ["gather", "TaskGroup"])
def test_teams_find_their_own_board_again(tmp_path, how):
    class Board(Shared):
        def __init__(self):
            self.notes = []

        @tool
        def post(self, text: str):
            "Post a note."
            self.notes.append(text)

    W, teams, first, boards = worker(), ["apple", "pear"], asyncio.Event(), {}

    @h.plays
    async def brain(t):
        if "apple" in t.said:
            await first.wait()  # the first team is slower than the second
        return "ok" if t.results else submit("build", "done")

    async def team(name):
        await W().build(name)
        with scope(board := Board()):
            boards[name] = board
            board.post(name)
            first.set()

    async def flow():
        if how == "gather":
            await asyncio.gather(*(team(n) for n in teams))
        else:
            async with asyncio.TaskGroup() as g:
                for n in teams:
                    g.create_task(team(n))

    go(flow(), tmp_path)
    teams = ["plum", *teams]
    go(flow(), tmp_path)
    assert {n: b.notes for n, b in boards.items()} == {n: [n] for n in teams}
    assert h.count("started") == 3


# what was open goes on


def test_an_open_call_goes_on_in_its_old_session(tmp_path):
    W, first, turns = worker(), True, []

    @h.plays
    async def brain(t):
        turns.append(t)
        if first:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        call = asyncio.create_task(W().build("apple"))
        if first:
            await until(lambda: turns)
            raise Cut
        return await call

    with pytest.raises(Cut):
        go(flow(), tmp_path)
    first = False
    assert go(flow(), tmp_path) == "done"
    assert len(turns[-1].users) == 2 and "apple" in turns[-1].users[0] and "apple" not in turns[-1].users[1]
    assert len(rows(tmp_path, "select name from agents")) == 1
    settled(tmp_path)


def test_an_agent_that_asked_is_left_alone_after_a_restart(tmp_path):
    W, first = worker(tools=["question"]), True

    @h.plays
    def brain(t):
        if t.results:
            return "ok"
        return submit("build", "blue it is") if "blue" in t.said else Call("ask", {"question": "Red or blue?"})

    async def flow():
        call = asyncio.create_task(W().build("apple"))
        await until(lambda: state(tmp_path, "worker-1") == "asking" and not h.working)
        if first:
            raise Cut
        await until(lambda: h.seated)
        await asyncio.sleep(.1)
        assert h.count("say") == 1
        h.human("worker-1", "blue")
        return await call

    with pytest.raises(Cut):
        go(flow(), tmp_path)
    first = False
    assert go(flow(), tmp_path) == "blue it is"


def test_what_could_not_be_said_before_the_end_is_said_in_the_next_run(tmp_path):
    class Phone(Shared):
        @tool
        def call(self, who: str, text: str) -> bool:
            "Tell somebody something."
            return tell(who, text)

    W, first, heard = worker(uses=[Phone]), True, []

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "pear" in t.heard:
            await asyncio.sleep(60 if first else 0)
            return submit("build", "done")
        heard.append(t.heard)
        return submit("build", "heard it") if "psst" in t.heard else Call("wait", {"reason": "a call"})

    async def flow():
        phone = Phone()
        with scope(phone):
            waiting = asyncio.create_task(W().build("apple"))
            if first:
                await until(lambda: state(tmp_path, "worker-1") == "waiting")
            block = asyncio.create_task(W().build("pear"))
            if first:
                await until(lambda: h.working == ["worker-2"])
                assert phone.call("worker-1", "psst")  # nobody can wake up now: the only slot is taken
                raise Cut
            return await gather(waiting, block)

    with pytest.raises(Cut):
        go(flow(), tmp_path, at_once=1)
    first = False
    assert go(flow(), tmp_path, at_once=1) == ["heard it", "done"]
    assert heard[-1].count("psst") == 1
    settled(tmp_path)


# checks


def test_only_a_changed_check_runs_again_on_what_is_done(tmp_path, asked):
    calls = []

    def one(result):
        calls.append("one")

    def two(result):
        calls.append("two")

    W = worker(principles=[Principle("Good work.", one)])

    async def flow():
        return await W().build("apple")

    first = go(flow(), tmp_path)
    assert go(flow(), tmp_path) == first and calls == ["one"]
    W = worker(principles=[Principle("Good work.", two)])
    assert go(flow(), tmp_path) == first and calls == ["one", "two"]
    assert len(asked) == 1


def test_a_result_that_fails_a_changed_check_is_reopened_and_later_calls_are_set_aside(tmp_path):
    turns = []

    @h.plays
    def brain(t):
        turns.append(t)
        if t.results:
            return "ok"
        if "Review" in t.said:
            return submit("review", f"seen {len(turns)}")
        return submit("build", "a golden door" if "too plain" in t.said else "a door")

    def plain(result):
        return "too plain" if result == "a door" else None

    W = worker()

    async def flow():
        w = W()
        return await w.build("goal"), await w.review("your work")

    first = go(flow(), tmp_path)
    W = worker(principles=[Principle("Nothing plain.", plain)])
    n = len(turns)
    second = go(flow(), tmp_path)
    assert first[0] == "a door" and second[0] == "a golden door" and second[1] != first[1]
    assert "Build one part" in turns[n].users[0] and "Review" not in turns[n].heard  # as it was before the review
    assert sorted(r["state"] for r in rows(tmp_path, "select state from calls")) == ["done", "done", "replaced"]
    settled(tmp_path)


def test_a_changed_second_task_branches_off_the_conversation(tmp_path):
    W, turns = worker(), []

    @h.plays
    def brain(t):
        turns.append(t)
        return "ok" if t.results else submit("review" if "Review" in t.said else "build", f"done {len(turns)}")

    async def flow():
        w = W()
        return await w.build("goal"), await w.review("your work")

    first = go(flow(), tmp_path)
    old, W, n = turns[-1], worker(review="Review it with care."), len(turns)
    second = go(flow(), tmp_path)
    assert second[0] == first[0] and second[1] != first[1]
    assert "Build one part." in turns[n].heard and "Review the work." not in turns[n].heard
    assert turns[n].folder == old.folder


# giving up


def test_giving_up_is_replayed_if_the_flow_caught_it(tmp_path):
    W = worker()

    @h.plays
    def brain(t):
        return "ok" if t.results else Call("give_up", {"reason": "no compiler"})

    async def flow():
        try:
            return await W().build("apple")
        except GaveUp as e:
            return e.reason

    assert go(flow(), tmp_path) == go(flow(), tmp_path)
    assert h.count("started") == 1


def test_giving_up_is_tried_again_if_it_ended_the_run(tmp_path):
    W, installed, turns = worker(), False, []

    @h.plays
    def brain(t):
        turns.append(t)
        if t.results:
            return "ok"
        return submit("build", "done") if installed else Call("give_up", {"reason": "no compiler"})

    async def flow():
        return await W().build("apple")

    with pytest.raises(GaveUp):
        go(flow(), tmp_path)
    installed = True
    assert go(flow(), tmp_path) == "done"
    assert "apple" in turns[-1].users[0] and len(rows(tmp_path, "select name from agents")) == 1  # the same session
    settled(tmp_path)


class Notes(Shared):
    def __init__(self):
        self.notes = []

    @tool
    def post(self, x: str):
        "Post."
        self.notes.append(x)


def test_a_side_branch_that_is_still_open_does_not_repeat_the_steps_of_the_flow(tmp_path):
    W, cut = worker(), [True]

    @h.plays
    async def brain(t):
        if "goal" in t.heard and cut:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "x")

    async def flow():
        with scope(n := Notes()):
            slow = asyncio.create_task(W().build("goal"))
            for i in range(3):
                await gather(*(W().build(f"apple {i} {j}") for j in range(2)))
                n.post(f"note {i}")
            if cut:
                raise Cut
            await slow
            return n.notes
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    cut.clear()
    assert go(flow(), tmp_path) == ["note 0", "note 1", "note 2"]


def test_a_slow_changed_check_does_not_make_a_second_call_do_things_again(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", f"{t.name} {len(t.users)}"))

    def checked(text):
        async def check(_):
            await asyncio.sleep(.02)
        return Principle(text, check)

    async def flow(rule):
        w = worker()(principles=[rule])
        return await gather(w.build("a"), w.build("b"))
    first = go(flow(checked("r")), tmp_path)
    assert go(flow(checked("r")), tmp_path) == first and len(rows(tmp_path, "select name from agents")) == 1


def test_a_result_type_that_has_become_stricter_sends_old_results_back(tmp_path):
    def loud(x: str) -> str:
        if not x.isupper():
            raise ValueError("write it in capitals")
        return x

    def singer(kind):
        class Singer(Agent):
            harness = h

            @task
            async def sing(self) -> kind:
                "Sing."
        return Singer
    h.plays(lambda t: "ok" if t.results else submit("sing", "LA" if "capitals" in t.said else "la"))
    assert go(singer(str)().sing(), tmp_path) == "la"
    assert go(singer(Annotated[str, AfterValidator(loud)])().sing(), tmp_path) == "LA"
    assert len(rows(tmp_path, "select name from agents")) == 1


class Key(Shared):
    def __init__(self):
        self.holder = ""

    @tool
    def take(self) -> str:
        "Take the key."
        if self.holder:
            raise ValueError(f"{self.holder} has it")
        self.holder = str(caller())
        return "you have it"

    def left(self, who):
        if self.holder == who:
            self.holder = ""


def test_who_is_not_asked_any_more_leaves(tmp_path):
    W, hold = worker(uses=[Key]), ["hold"]

    @h.plays
    async def brain(t):
        if not t.answers("key_take"):
            return Call("key_take")
        if hold:
            await asyncio.sleep(60)
        return "ok" if t.answers("submit_build") else submit("build", t.answers("key_take")[-1])

    async def flow():
        with scope(k := Key()):
            t = asyncio.create_task(W().build("x"))
            if hold:
                await until(lambda: k.holder)
                raise Cut
            return await t
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    W = worker(build="Build it well.", uses=[Key])
    assert go(flow(), tmp_path) == "you have it"


def test_a_next_task_that_was_never_said_and_then_edited(tmp_path, monkeypatch):
    W, turns = worker(), []

    @h.plays
    def brain(t):
        turns.append(t)
        return "ok" if t.results else submit("build" if "Build" in t.said else "review", "x")

    async def flow():
        w = W()
        await w.build("apple")
        return await w.review("goal")
    say = Pretend.say

    async def cut(self, seat, id, text):
        if "Review" in text:
            raise RuntimeError("cut")
        await say(self, seat, id, text)
    monkeypatch.setattr(Pretend, "say", cut)
    with pytest.raises(RuntimeError, match="cut"):
        go(flow(), tmp_path)
    monkeypatch.undo()
    W = worker(review="Review it well.")
    assert go(flow(), tmp_path) == "x"
    assert "Review the work" not in turns[-1].heard and len(rows(tmp_path, "select name from agents")) == 1


def test_a_run_folder_can_be_moved(tmp_path):
    W, seen = worker(), []

    @h.plays
    def brain(t):
        seen.append((t.folder, sorted(f.name for f in t.folder.glob("*.txt"))))
        (t.folder / "work.txt").write_text("x")
        return "ok" if t.results else submit("build" if "Build" in t.said else "review", "x")

    async def flow(more):
        w = W()
        await w.build("apple")
        if not more:
            raise Cut
        return await w.review("goal")
    with pytest.raises(Cut):
        go(flow(False), tmp_path / "here")
    (tmp_path / "here").rename(tmp_path / "there")
    go(flow(True), tmp_path / "there")
    assert seen[-1] == (tmp_path / "there/agents/worker-1", ["work.txt"]) and not (tmp_path / "here").exists()
