"What is done again after an edit, what is not, and who is taken for whom. Every answer has a number of its own."
import asyncio
import functools
import json
import random
import re
import time
from contextlib import suppress

import pytest
from pretend import Call, Pretend, go, rows, settled, submit, until
from tasks import Tasks

from teem import Agent, GaveUp, Principle, Shared, caller, gather, scope, task, tool

h = Pretend("test_edits")


class Notes(Shared):
    def __init__(self, about: str = ""):
        self.notes = []

    @tool
    def post(self, x: str):
        "Write a note."
        self.notes.append(x)

    @tool
    def read(self) -> list:
        "All notes."
        return self.notes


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


def kind(name: str, text: str, **settings) -> type[Agent]:
    "A class of agents, as it stands in the file at the moment of a run."
    space = {"__name__": __name__}
    exec(f"async def do(self, what: str) -> str:\n    {text!r}", space)
    space["do"].__qualname__ = f"{name}.do"
    return type(name, (Agent,), {"harness": h, "do": task(space["do"]), **settings})


Plain = kind("Plain", "Work.")
Writer = kind("Writer", "Post something.", uses=[Notes])
Better = kind("Writer", "Post something better.", uses=[Notes])
Reader = kind("Reader", "Read the notes.", uses=[Notes])
Holder = kind("Holder", "Hold the key.", uses=[Key])
Coder = kind("Coder", "Code it.", folder="app")


class Cut(BaseException):
    "The run ends in the middle."


@pytest.fixture
def asked():
    "Who has been asked, in order. Writers post their task, readers say what they have read; 'slow' ones take longer."
    asked, n = [], iter(range(1, 1000))

    @h.plays
    async def brain(t):
        if any("Accepted" in a for a in t.answers("submit_do")):
            return "ok"
        if not t.all_results:
            asked.append(t.name)
            if "slow" in t.said:
                await asyncio.sleep(.2)
            if "Post" in t.heard:
                return Call("notes_post", {"x": t.users[0].splitlines()[0]})
        if "Read" in t.heard and (not t.answers("notes_read") or "Look at it again" in t.said and not t.results):
            return Call("notes_read")
        if hold and hold[0] in t.name:
            await asyncio.sleep(60)
        return submit("do", f"{next(n)}: {t.answers('notes_read')[-1] if 'Read' in t.heard else ''}")
    hold.clear()
    return asked


hold = []  # whoever is named here thinks for long


def again(asked, flow, folder):
    asked.clear()
    return go(flow, folder), [*asked]


# nothing is done again without need


def test_results_handled_as_they_come(tmp_path, asked):
    async def flow():
        with scope(n := Notes()):
            for done in asyncio.as_completed([Plain().do("slow one"), Plain().do("two")]):
                n.post(await done)
            return await Reader().do("all"), n.notes
    first = go(flow(), tmp_path)
    assert len(first[1]) == 2
    for _ in range(2):
        assert again(asked, flow(), tmp_path) == (first, [])


def test_a_step_taken_out_and_one_that_is_refused(tmp_path, asked):
    peek = True

    async def flow():
        with scope(k := Key(), n := Notes()):
            n.post("rules")
            if peek:
                n.read()
            k.take()
            with suppress(ValueError):
                k.take()
            return await Reader().do("all")
    first = go(flow(), tmp_path)
    assert again(asked, flow(), tmp_path) == (first, [])
    peek = False
    assert again(asked, flow(), tmp_path) == (first, [])


def test_things_around_a_branch_are_not_its_arguments(tmp_path, asked):
    async def flow():
        done = []

        async def part(name):
            done.append(await Plain().do(name))

        async def team(name):
            with scope(Notes()):
                return await Writer().do(f"{name} {len(done)}")
        await gather(part("slow a"), part("b"))
        return await gather(team("x"), team("y"))
    first = go(flow(), tmp_path)
    assert again(asked, flow(), tmp_path) == (first, [])


def test_only_what_shares_something_with_the_edited_one(tmp_path, asked):
    names = ["one", "two"]  # chapters one after the other, with a board and a folder each

    async def flow():
        out = []
        for i, n in enumerate(names):
            with scope(Notes(str(i))):
                out.append(await Writer().do(n))
            out.append(await Plain(folder=f"f{i}").do(n))
        return out
    first = go(flow(), tmp_path)
    names[0] = "ONE"
    second, who = again(asked, flow(), tmp_path)
    assert who == ["writer-3", "plain-3"] and second[2:] == first[2:]


def test_a_side_branch_that_goes_on_after_an_error(tmp_path, asked):
    "What went on beside it may be asked once more, when the side branch is over. But not again and again."
    async def flow():
        with scope(n := Notes()):
            side = asyncio.create_task(Writer().do("slow side"))
            out = []
            for i in range(3):
                out.append(await Reader().do(f"part {i}"))
                n.post(f"part {i}")
                await asyncio.sleep(.1 if not hold else 0)
            if hold:
                raise Cut
            return await side, len(n.notes)
    hold.append("writer")
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    for _ in range(3):  # in which of the next two the side branch ends before `part 1` is a matter of chance
        again(asked, flow(), tmp_path)
        assert "reader-1" not in asked
    assert asked == []


# what rests on something that is done again is done again


@pytest.mark.parametrize("how", ["await", "gather", "TaskGroup", "create_task", "timeout"])
def test_a_judge_after_an_edit_and_a_second_cut(tmp_path, asked, how):
    W, cut = Writer, False

    async def write():
        if how == "await":
            return await W().do("x")
        if how == "gather":
            return await gather(W().do("x"))
        if how == "create_task":
            return await asyncio.create_task(W().do("x"))
        if how == "TaskGroup":
            async with asyncio.TaskGroup() as g:
                return g.create_task(W().do("x"))
        with suppress(TimeoutError):
            async with asyncio.timeout(.4):
                await W().do("x")

    async def flow():
        with scope(n := Notes()):
            await write()
            if cut:
                raise Cut
            return await Reader().do("the notes"), len(n.notes)
    if how == "timeout":
        hold.append("writer")
    first = go(flow(), tmp_path)
    assert first[1] == 1
    W, cut = Better, True
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    cut = False
    second, who = again(asked, flow(), tmp_path)
    assert who == ["reader-2"] and "better" in second[0] and second[1] == 2
    assert again(asked, flow(), tmp_path) == (second, [])


def test_whoever_is_moved_behind_another_one(tmp_path, asked):
    order = ["reader", "writer"]

    async def flow():
        with scope(n := Notes()):
            return [await {"reader": Reader, "writer": Writer}[k]().do("x") for k in order], [*n.read()]
    go(flow(), tmp_path)
    order.reverse()
    out, who = again(asked, flow(), tmp_path)
    assert who == ["reader-2"] and "Post something" in out[0][1]
    assert again(asked, flow(), tmp_path) == (out, [])


def test_the_clock_of_the_machine_may_be_set_back(tmp_path, asked, monkeypatch):
    who, now = Writer, time.time

    async def flow():
        with scope(Notes()):
            await who().do("x")
            return await Reader().do("x")
    monkeypatch.setattr(time, "time", lambda: now() + 3600)
    go(flow(), tmp_path)
    monkeypatch.undo()
    who = Better
    out, names = again(asked, flow(), tmp_path)
    assert names == ["writer-2", "reader-2"]
    assert again(asked, flow(), tmp_path) == (out, [])


def test_somebody_half_way_is_told_that_others_have_done_their_work_again(tmp_path, asked):
    W = Writer

    async def flow():
        with scope(Notes()):
            await W().do("x")
            t = asyncio.create_task(Reader().do("the notes"))
            if hold:
                await until(lambda: rows(tmp_path, "select 1 from events where agent='reader-1' and kind='tool'"))
                raise Cut
            return await t
    hold.append("reader")
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    hold.clear()
    W = Better
    first, who = again(asked, flow(), tmp_path)
    assert who == ["writer-2"] and "better" in first
    assert again(asked, flow(), tmp_path) == (first, [])


# who is taken for whom


def test_a_new_folder_in_front_does_not_get_the_answer_about_another_one(tmp_path, asked):
    names = ["a", "b"]

    async def flow():
        return dict(zip(names, await gather(*(Plain(folder=n).do("Say what is in your folder.") for n in names))))
    first = go(flow(), tmp_path)
    names.insert(0, "c")
    second, who = again(asked, flow(), tmp_path)
    assert who == ["plain-3"] and {n: second[n] for n in "ab"} == first


def test_equal_calls_keep_their_order(tmp_path, asked):
    plans = []

    async def flow():
        for x in plans:
            await Plain().do(x)
        with scope(Notes()):
            return [await Reader().do("the app") for _ in range(3)]
    first = go(flow(), tmp_path)
    plans.append("one")
    assert again(asked, flow(), tmp_path) == (first, ["plain-1"])


def test_an_answer_given_twice_in_one_run_is_not_replaced(tmp_path, asked):
    parts = ["plum", "goal", "apple"]

    async def flow():
        with scope(Notes()):
            return [await Writer().do(p) for p in parts]
    go(flow(), tmp_path)
    parts[:] = ["apple", "pear", "apple"]
    second = go(flow(), tmp_path)
    assert again(asked, flow(), tmp_path) == (second, [])


@pytest.mark.parametrize("edit", ["planner", "in front", "second task"])
def test_the_number_of_agents_after_an_edit(tmp_path, edit):
    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "Plan" in t.heard and not t.answers("tasks_plain_do"):
            return [Call("tasks_plain_do", {"what": w}) for w in "abc"]
        if "Plan" in t.heard and t.heard.count("is done") < 3:
            return "I am waiting."
        return submit("do", t.heard)

    async def flow():
        if edit == "second task":
            p = Plain()
            await p.do("a")
            return await p.do("b" if not edited else "c")
        if edited and edit == "in front":
            await Plain().do("the law")
        with scope(Tasks(Plain)):
            return await kind("Planner", "Plan it well." if edited and edit == "planner" else "Plan it.", uses=[Tasks])().do("x")
    for edited in (False, True, True):
        go(flow(), tmp_path)
        settled(tmp_path)


@pytest.mark.parametrize("line", ["gather", "planner", "check", "pushed back"])
def test_who_does_not_come_back_leaves(tmp_path, line):
    hold.clear()

    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "Plan" in t.said or "Plan" in t.heard:
            if not t.answers("tasks_holder_do"):
                return Call("tasks_holder_do", {"what": "x"})
            return submit("do", t.users[-1]) if "is done" in t.heard or "failed" in t.heard else "I am waiting."
        if "Hold" in t.heard:
            if not t.answers("key_take"):
                return Call("key_take")
            if hold:
                await asyncio.sleep(60)
            return submit("do", t.answers("key_take")[-1])
        return submit("do", "x")

    async def ask(result):
        return None if "you have it" in await Holder().do(result) else "no key"

    async def flow(edited):
        with scope(k := Key(), Tasks(Holder)):
            if line == "planner":
                t = asyncio.create_task(kind("Planner", "Plan it well." if edited else "Plan it.", uses=[Tasks])().do("x"))
            elif line == "check":
                t = asyncio.create_task(Plain(principles=[Principle("Ask.", ask)]).do("x"))
            elif line == "gather":
                t = asyncio.create_task(gather(Holder().do("y" if edited else "x")))
            else:
                if edited:
                    await Plain().do("in front")
                t = asyncio.create_task(Holder().do("x"))
            if hold:
                await until(lambda: k.holder)
                raise Cut
            return str(await t), k.holder
    hold.append("holder")
    with pytest.raises(Cut):
        go(flow(False), tmp_path)
    hold.clear()
    out, holder = go(flow(True), tmp_path)
    assert ("you have it" in out or line == "check") and holder == ""
    assert line != "pushed back" or h.count("started", "holder-2") == 0
    settled(tmp_path)


def test_a_task_that_ran_into_a_timeout_goes_on_where_it_was(tmp_path):
    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "apple" in t.heard and "pear" not in t.heard and slow:
            await asyncio.sleep(60)
        return submit("do", "pear" if "pear" in t.heard else "apple")

    async def flow():
        w, out = Plain(), "late"
        with suppress(TimeoutError):
            async with asyncio.timeout(.3 if slow else 20):
                out = await w.do("apple")
        return out, await w.do("pear")
    slow = True
    assert go(flow(), tmp_path) == ("late", "pear")
    slow = False
    assert go(flow(), tmp_path) == ("apple", "pear")


# checks


def longer(n, r):
    return None if len(r) >= n else "too short"


def at_least(n):
    return lambda r: longer(n, r)


class Least:
    def __init__(self, n):
        self.n = n

    def __call__(self, r):
        return longer(self.n, r)

    def look(self, r):
        return longer(self.n, r)


@pytest.mark.parametrize("check", [at_least, lambda n: functools.partial(longer, n), Least, lambda n: Least(n).look, lambda n: lambda r, n=n: longer(n, r)])
def test_a_check_with_another_number(tmp_path, check):
    h.plays(lambda t: "ok" if "Accepted" in "".join(t.results) else submit("do", "x" * (3 + 2 * t.heard.count("too short"))))

    async def flow(n):
        with scope(principles=[Principle("Long enough.", check(n))]):
            return await Plain().do("x")
    assert go(flow(3), tmp_path) == "xxx" and go(flow(5), tmp_path) == "xxxxx"
    assert Principle("a", check(3)).digest == Principle("a", check(3)).digest


def test_giving_up_with_work_still_out(tmp_path):
    @h.plays
    async def brain(t):
        if "Plan" not in t.heard:
            await asyncio.sleep(60)
        steps = [Call("tasks_plain_do", {"what": "roof"}), Call("give_up", {"reason": "no"}), Call("tasks_stop", {"task": 1}), Call("give_up", {"reason": "no"}), "ok"]
        return steps[len(t.all_results)]

    async def flow():
        with scope(t := Tasks(Plain)):
            with pytest.raises(GaveUp):
                await kind("Planner", "Plan it.", uses=[Tasks])().do("x")
            return t.handed[0].state
    assert go(flow(), tmp_path) == "stopped"
    assert "still going on" in rows(tmp_path, "select data from events where kind='refused'")[0]["data"]


# an edit that is taken back, and work that comes late


class Draft(Shared):
    def __init__(self):
        self.text = ""

    @tool
    def write(self, x: str):
        "Write it."
        self.text = x

    @tool
    def look(self) -> str:
        "Read it."
        return self.text


@pytest.fixture
def wrote():
    "Those who are told to write do so, in the draft and in their folder; the others say what they have found. Returns who has been asked."
    asked = []

    @h.plays
    async def brain(t):
        what = re.search(r"what: (.*)", t.said)
        if any("Accepted" in a for a in t.results):
            return "ok"
        if what and not t.results:
            asked.append(t.name)
        file = t.folder / "app.txt"
        if "Write" in t.heard:
            file.write_text(re.search(r"what: (.*)", t.heard)[1])
            if not t.answers("draft_write"):
                return Call("draft_write", {"x": file.read_text()})
        elif not t.results:
            return Call("draft_look")
        if hold and hold[0] in t.name:
            await asyncio.sleep(60)
        return submit("do", "written" if "Write" in t.heard else f"{t.answers('draft_look')[-1]} {file.read_text() if file.exists() else ''}".strip())
    hold.clear()
    return asked


@pytest.mark.parametrize("cut", [False, True])
def test_an_edit_that_is_taken_back(tmp_path, wrote, cut):
    async def flow(topic, cut=False):
        with scope(d := Draft()):
            await kind("Author", "Write it.", uses=[Draft], folder="app")().do(topic)
            if cut:
                raise Cut
            return await kind("Critic", "Judge it.", uses=[Draft], folder="app")().do("the draft"), d.text
    assert go(flow("spring"), tmp_path) == ("spring spring", "spring")
    if cut:
        with pytest.raises(Cut):
            go(flow("winter", True), tmp_path)
    else:
        assert go(flow("winter"), tmp_path) == ("winter winter", "winter")
    assert go(flow("spring"), tmp_path) == ("spring spring", "spring")
    assert again(wrote, flow("spring"), tmp_path) == (("spring spring", "spring"), [])


def test_a_stage_that_comes_back_when_nobody_has_worked_in_between(tmp_path, asked):
    async def flow(all):
        with scope(Notes()):
            out = [await Writer().do("one")]
            return out + [await Reader().do("the notes")] if all else out
    first = go(flow(True), tmp_path)
    go(flow(False), tmp_path)
    assert again(asked, flow(True), tmp_path) == (first, [])


def test_who_ran_out_of_time_and_finishes_in_the_next_run(tmp_path, wrote):
    async def flow(limit):
        with scope(Draft()):
            out = "out of time"
            with suppress(TimeoutError):
                async with asyncio.timeout(limit):
                    out = await kind("Author", "Write it.", uses=[Draft])().do("the plan")
            return out, await kind("Critic", "Judge it.", uses=[Draft])().do("the draft")
    hold.append("author")
    assert go(flow(.3), tmp_path)[0] == "out of time"
    assert again(wrote, flow(.3), tmp_path)[1] == []  # he goes on, and has not finished: no new verdict
    hold.clear()
    assert again(wrote, flow(20), tmp_path) == (("written", "the plan"), ["critic-2"])
    assert again(wrote, flow(20), tmp_path) == (("written", "the plan"), [])


def test_who_was_taken_out_half_way_and_comes_back(tmp_path, asked):
    async def flow(with_him):
        with scope(Notes()):
            if with_him:
                t = asyncio.create_task(Writer().do("x"))
                if hold:
                    await until(lambda: rows(tmp_path, "select 1 from events where kind='tool'"))
                    raise Cut
                await t
            return await Reader().do("the notes")
    hold.append("writer")
    with pytest.raises(Cut):
        go(flow(True), tmp_path)
    hold.clear()
    go(flow(False), tmp_path)
    assert again(asked, flow(True), tmp_path)[1] == ["reader-2"]
    assert again(asked, flow(True), tmp_path)[1] == []


def test_those_behind_somebody_whose_result_is_sent_back(tmp_path, asked):
    async def flow(least):
        with scope(Notes()):
            with scope(principles=[Principle("Long enough.", at_least(least))]):
                await Writer().do("x")
            return await Reader().do("the notes")
    go(flow(1), tmp_path)

    @h.plays
    def brain(t):
        asked.append(t.name)
        return "ok" if "Accepted" in "".join(t.results) else submit("do", "x" * 99)
    go(flow(50), tmp_path)
    assert "reader-2" in asked
    assert again(asked, flow(50), tmp_path)[1] == []


@pytest.mark.parametrize("cut", [False, True])
def test_who_never_finishes_in_time(tmp_path, wrote, cut):
    "His new work is seen by those behind him, also if the run is cut before they are asked, but only once."
    async def flow(what, cut=False):
        async def other():
            return await Plain().do(what)
        with scope(Draft()):
            t = asyncio.create_task(other())
            with suppress(TimeoutError):
                async with asyncio.timeout(.3):
                    await kind("Author", "Write it.", uses=[Draft])().do(what)
            await t
            if cut:
                raise Cut
            return await kind("Critic", "Judge it.", uses=[Draft])().do("the draft")
    hold.append("author")
    assert go(flow("spring"), tmp_path) == "spring"
    if cut:
        with pytest.raises(Cut):
            go(flow("winter", True), tmp_path)
    assert go(flow("winter"), tmp_path) == "winter"
    assert "critic-3" not in again(wrote, flow("winter"), tmp_path)[1]


def test_a_report_about_somebody_who_gave_up(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("do", "x" if ready or "report" in t.said else "no") if "report" in t.said or ready else Call("give_up", {"reason": "no"}))
    ready = False

    async def flow():
        with scope(Notes()):
            try:
                await Writer().do("x")
            except GaveUp:
                await Reader().do("a report")
                raise
            return await Reader().do("a report")
    with pytest.raises(GaveUp):
        go(flow(), tmp_path)
    ready = True
    go(flow(), tmp_path)
    assert h.count("human", "reader-2") == 0 and rows(tmp_path, "select 1 from agents where name='reader-2'")


# who comes after whom


@pytest.mark.parametrize("how", ["one after the other", "a shared one"])
def test_whoever_awaits_a_task_comes_after_it(tmp_path, asked, how):
    names = ["a", "b"]

    async def flow(cut=False):
        with scope(Notes()):
            ts = [asyncio.create_task(Writer().do(n)) for n in names]
            if how == "a shared one":
                async def chapter(i):
                    for t in ts:
                        await t
                    return await Reader().do(f"chapter {i}")
                return await gather(chapter(1), chapter(2))
            for t in ts:
                await t
            if cut:
                raise Cut
            return [await Reader().do("the notes")]
    go(flow(), tmp_path)
    names[1] = "B"
    if how == "one after the other":
        with pytest.raises(Cut):
            go(flow(True), tmp_path)
    out, who = again(asked, flow(), tmp_path)
    assert {w.partition("-")[0] for w in who} >= {"reader"} and len([w for w in who if "reader" in w]) == len(out)
    assert again(asked, flow(), tmp_path) == (out, [])


def test_a_lead_whose_people_work_in_a_shared_folder(tmp_path):
    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        app = t.folder / "app.txt"
        if "Set up" in t.heard:
            app.write_text(t.heard.split("what: ")[1].split()[0])
        if "Plan" in t.heard and "is done" not in t.heard:
            return "waiting" if t.all_results else Call("tasks_coder_do", {"what": "the page"})
        return submit("do", t.heard.split("The result:")[1].split()[0] if "Plan" in t.heard else app.read_text())

    async def flow(what):
        await kind("Builder", "Set up.", folder="app")().do(what)
        with scope(Tasks(Coder)):
            return await kind("Lead", "Plan it.", uses=[Tasks])().do("the goal")
    for what in ("Flask", "FastAPI", "Flask"):
        assert go(flow(what), tmp_path) == what
    h.happened.clear()
    assert go(flow("Flask"), tmp_path) == "Flask" and not h.count("started")


@pytest.mark.parametrize("edit", ["first", "hired"])
def test_hired_people_who_are_half_way_when_something_is_edited(tmp_path, edit, monkeypatch):
    heard = []

    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "Post" in t.heard:
            return submit("do", "x") if t.all_results else Call("notes_post", {"x": t.heard.split("what: ")[1].split()[0]})
        if "Plan" in t.heard:
            return submit("do", "x") if "is done" in t.heard or "failed" in t.heard else "waiting" if t.all_results else Call("tasks_reader_do", {"what": "the notes"})
        if not t.answers("notes_read") or "Look at it again" in t.said and not t.results:
            return Call("notes_read")
        if hold:
            await asyncio.sleep(60)
        heard.append(t.answers("notes_read")[-1])
        return submit("do", "x")

    async def flow(what):
        with scope(Notes(), Tasks(Reader)):
            await Writer().do(what)
            t = asyncio.create_task(kind("Lead", "Plan it.", uses=[Tasks])().do("the goal"))
            if hold:
                await until(lambda: rows(tmp_path, "select 1 from events where agent='reader-1' and kind='tool'"))
                raise Cut
            return await t
    hold[:] = ["reader"]
    with pytest.raises(Cut):
        go(flow("Flask"), tmp_path)
    hold.clear()
    if edit == "hired":
        monkeypatch.setitem(globals(), "Reader", kind("Reader", "Read the notes well.", uses=[Notes]))
    go(flow("FastAPI" if edit == "first" else "Flask"), tmp_path)
    assert ("FastAPI" in heard[-1]) == (edit == "first") and "Flask" in heard[-1]
    assert not rows(tmp_path, "select 1 from jobs where state='failed'")


# steps of the flow


class Shop(Shared):
    "One of everything."

    def __init__(self):
        self.sold = {}

    @tool
    def buy(self, x: str, who: str) -> str:
        "Buy it."
        if x in self.sold:
            raise ValueError(f"{self.sold[x]} has it")
        self.sold[x] = who
        return "yours"

    @tool
    def give_back(self, x: str):
        "Give it back."
        del self.sold[x]

    @tool
    async def slowly(self, x: str) -> str:
        "Always refuses."
        await asyncio.sleep(0)
        raise KeyError(x)


def test_a_refusal_is_given_again_if_the_flow_has_caught_it(tmp_path, asked):
    async def flow():
        with scope(s := Shop()):
            out = [s.buy("car", "ann")]
            for do in (lambda: s.buy("car", "bob"), lambda: s.buy("car", "cleo")):
                try:
                    out.append(do())
                except ValueError as e:
                    out.append(str(e))
            with pytest.raises(KeyError, match="car"):
                await s.slowly("car")
            s.give_back("car")
            return out, await kind("Buyer", "Work.", uses=[Shop])().do("x")
    first = go(flow(), tmp_path)
    assert first[0] == ["yours", "ann has it", "ann has it"]
    for _ in range(2):
        assert again(asked, flow(), tmp_path) == (first, [])


@pytest.mark.parametrize("how", ["bare", "from", "group"])
def test_a_refusal_that_ends_the_run_is_tried_again(tmp_path, how):
    async def flow():
        with scope(s := Shop()):
            if broken:
                s.buy("car", "ann")
            try:
                if how == "group":
                    async def buy():
                        return s.buy("car", "bob")
                    async with asyncio.TaskGroup() as g:
                        t = g.create_task(buy())
                    return t.result()
                return s.buy("car", "bob")
            except ValueError as e:
                if how == "from":
                    raise RuntimeError("no car") from e
                raise
            finally:
                if broken:
                    s.give_back("car")
    broken = True
    with pytest.raises((ValueError, RuntimeError, ExceptionGroup)):
        go(flow(), tmp_path)
    broken = False
    assert go(flow(), tmp_path) == "yours"


def test_a_look_in_between_redoes_nothing(tmp_path, asked):
    async def flow(peek):
        with scope(n := Notes()):
            await Writer().do("x")
            if peek:
                n.read()
            return await gather(*(Reader().do(f"part {i}") for i in range(3)))
    first = go(flow(False), tmp_path)
    assert again(asked, flow(True), tmp_path) == (first, []) == again(asked, flow(True), tmp_path)


def test_an_object_is_known_by_where_it_was_made(tmp_path, asked):
    async def flow():
        n = Notes()

        async def part(x):
            n.post(await Plain().do(x))
        await gather(part("slow a"), part("b"))
        with scope(n):
            return await Reader().do("all")
    first = go(flow(), tmp_path)
    for _ in range(2):
        assert again(asked, flow(), tmp_path) == (first, [])


# who is taken for whom


@pytest.mark.parametrize("how", ["gather", "for"])
def test_scopes_with_other_rules(tmp_path, how):
    h.plays(lambda t: "ok" if t.results else submit("do", re.search(r"Write in (\w+)", t.system)[1]))

    async def flow(langs):
        async def one(lang):
            with scope(principles=[f"Write in {lang}."]):
                return await Plain().do("the law")
        return await gather(*(one(x) for x in langs)) if how == "gather" else [await one(x) for x in langs]
    for langs in (["German", "French"], ["Italian", "German", "French"], ["French"]):
        assert go(flow(langs), tmp_path) == langs
    assert len(rows(tmp_path, "select 1 from agents")) == 3


def test_equal_calls_moved_into_a_branch(tmp_path, asked):
    async def flow(n):
        async def titles():
            return [await Plain().do("the talk") for _ in range(n)]
        if n == 1:
            found, _ = await titles(), await Plain().do("the poster")
        else:
            found, _ = await gather(titles(), Plain().do("the poster"))
        return await Plain().do(str(found))
    go(flow(1), tmp_path)
    second = go(flow(3), tmp_path)
    assert again(asked, flow(3), tmp_path) == (second, [])


def test_a_lost_holder_leaves_before_others_come(tmp_path):
    "Also if its line is still there, but what it did before is done again."
    class Desks(Key):
        def joined(self, who):
            assert not self.holder, f"{self.holder} sits here"
            self.holder = str(who)

    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if hold and "second" in t.heard:
            await asyncio.sleep(60)
        return submit("do", "x")
    D = kind("Sitter", "Sit.", uses=[Desks, Notes])

    async def flow(what):
        with scope(d := Desks(), n := Notes()):
            n.post(what)
            w = D()
            await w.do("first")
            t = asyncio.create_task(w.do("second"))
            if hold:
                await until(lambda: h.count("started", "sitter-1") == 2)
                raise Cut
            return await t, d.holder
    hold[:] = ["sitter"]
    with pytest.raises(Cut):
        go(flow("a"), tmp_path)
    hold.clear()
    assert go(flow("b"), tmp_path) == ("x", "")


# programs made up at random


def program(dice, depth=0):
    "A tree of work: ('do', number) and ('row' | 'side by side', parts). Numbers say who it is, `versions` how his task reads now."
    parts = []
    for _ in range(dice.randint(1, 4)):
        if depth < 2 and dice.random() < .4:
            parts.append((dice.choice(["row", "side by side"]), program(dice, depth + 1)))
        else:
            parts.append(("do", dice.randrange(10**6)))
    return parts


def changed(dice, parts):
    out = []
    for how, x in parts:
        r = dice.random()
        if r < .12:
            continue
        if r < .24:
            out.append(("do", dice.randrange(10**6)))
        out.append((how, x + 10**6 if r > .85 else x) if how == "do" else (how, changed(dice, x)))
    return out


@pytest.mark.parametrize("seed", range(40))
def test_random_programs(tmp_path, seed):
    """Everybody reads the notes, then leaves one. After any edits and cuts, everybody has seen the notes of all who come before him in the flow,
    a program that has not changed asks nobody, and after an edit that is taken back the last note is by somebody who is in the program.
    Not so if some work side by side: who worked beside others that stay, and is taken out, leaves his note behind."""
    dice, asked = random.Random(seed), []

    @h.plays
    async def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        me = f'{re.search(r"what: (.*)", t.heard)[1]} {t.name}'
        if "Look at it again" in t.said and not t.results or not t.answers("notes_read"):
            return Call("notes_read")
        if me not in t.answers("notes_read")[-1] and not t.answers("notes_post"):
            asked.append(me)
            return Call("notes_post", {"x": me})
        return submit("do", json.dumps([me, json.loads(t.answers("notes_read")[-1])]))
    Both = kind("Both", "Read, then post.", uses=[Notes])

    async def flow(parts, cut):
        left = [cut]

        async def do(parts, together):
            async def one(how, x):
                if how != "do":
                    return await do(x, how == "side by side")
                if left[0] == 0:
                    raise Cut
                left[0] -= 1
                return json.loads(await Both().do(str(x)))
            if together:
                return await gather(*(one(*p) for p in parts))
            return [await one(*p) for p in parts]
        with scope(n := Notes()):
            return await do(parts, False), n.notes[-1]

    def check(parts, out, together, before):
        mine = set()
        for (how, x), o in zip(parts, out, strict=True):
            known = before if together else before | mine
            if how == "do":
                assert known <= {*o[1]}, f"{o[0]} has not seen {known - {*o[1]}}"
                mine.add(o[0])
            else:
                mine |= check(x, o, how == "side by side", known)
        return mine
    def people(parts):
        return {y for how, x in parts for y in ([str(x)] if how == "do" else people(x))}
    parts = first = program(dice)
    for i in range(5):
        for _ in range(dice.randrange(3)):
            with suppress(Cut):
                go(flow(parts, dice.randrange(6)), tmp_path)
        out, last = go(flow(parts, -1), tmp_path)
        check(parts, out, False, set())
        assert i not in (0, 2) or last.split()[0] in people(parts) or "side by side" in str(parts)
        asked.clear()
        assert go(flow(parts, -1), tmp_path) == (out, last) and asked == []
        parts = first if i == 1 else changed(dice, parts)
