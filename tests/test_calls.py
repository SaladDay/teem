"A call: what it takes, what it gives back, and what is refused."
import asyncio
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pydantic
import pytest
from pretend import Call, Pretend, go, rows, settled, submit

from teem import Agent, File, GaveUp, Principle, Shared, Who, caller, gather, scope, task, tool

h = Pretend("test_calls")


@dataclass
class Point:
    x: int
    y: int


class Review(pydantic.BaseModel):
    verdict: str
    points: list[Point] = []


class Worker(Agent):
    "You build things."
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."

    @task
    async def merge(self, parts: list[str]) -> str:
        "Merge the parts."


class Sampler(Agent):
    harness = h

    @task
    async def a_str(self) -> str: "Deliver a_str."
    @task
    async def an_int(self) -> int: "Deliver an_int."
    @task
    async def a_point(self) -> Point: "Deliver a_point."
    @task
    async def a_review(self) -> Review: "Deliver a_review."
    @task
    async def a_list(self) -> list[Point]: "Deliver a_list."
    @task
    async def a_dict(self) -> dict[str, float]: "Deliver a_dict."
    @task
    async def nothing(self) -> None: "Deliver nothing."


class Copyist(Agent):
    harness = h

    @task
    async def write(self) -> File:
        "Write the file."

    @task
    async def read(self, book: File, also: list[File]) -> str:
        "Read the files."


class Box(Shared):
    "A box for notes."

    def __init__(self, label: str = ""):
        self.label = label

    @tool
    def look(self) -> str:
        "What is written on the box?"
        return f"box {self.label}"


class Packer(Worker):
    uses = [Box]


def test_parallel_calls_and_one_that_needs_their_results(tmp_path):
    both = asyncio.Barrier(2)

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "Merge the parts" in t.said:
            return submit("merge", " + ".join(x for x in ("red apple", "red pear") if x in t.said))
        await both.wait()
        return submit("build", "red apple" if "apple" in t.said else "red pear")

    async def flow():
        return await Worker().merge(await gather(Worker().build("apple"), Worker().build("pear")))

    assert go(flow(), tmp_path) == "red apple + red pear"
    assert {r["name"] for r in rows(tmp_path, "select name from agents")} == {"worker-1", "worker-2", "worker-3"}
    settled(tmp_path)


def test_an_instance_remembers_and_is_asked_in_one_session(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", str(len(t.users)))

    async def flow():
        w = Worker()
        assert (await w.build("apple"), await w.build("pear"), w.name) == ("1", "2", "worker-1")

    go(flow(), tmp_path)
    assert [r["tokens"] > 0 for r in rows(tmp_path, "select tokens from agents")] == [True]
    settled(tmp_path)


def test_two_calls_of_one_instance_at_once_go_one_after_the_other(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "apple" if "apple" in t.said else "pear")

    async def flow():
        w = Worker()
        return await gather(w.build("apple"), w.build("pear"))

    assert go(flow(), tmp_path) == ["apple", "pear"]
    assert len(rows(tmp_path, "select name from agents")) == 1 and h.count("started") == 2


@pytest.mark.parametrize("name, given, result", [
    ("a_str", "text", "text"), ("an_int", 3, 3), ("a_point", {"x": 1, "y": 2}, Point(1, 2)),
    ("a_review", {"verdict": "good", "points": [{"x": 1, "y": 2}]}, Review(verdict="good", points=[Point(1, 2)])),
    ("a_list", [{"x": 1, "y": 2}], [Point(1, 2)]), ("a_dict", {"pi": 3.14}, {"pi": 3.14}), ("nothing", None, None)])
def test_a_result_arrives_as_its_type_also_from_the_store(tmp_path, name, given, result):
    @h.plays
    def brain(t):
        return "ok" if t.results else submit(name, given)

    async def flow():
        return await getattr(Sampler(), name)()

    assert go(flow(), tmp_path) == result
    assert go(flow(), tmp_path) == result
    assert h.count("started") == 1


def test_files_travel_with_their_contents(tmp_path):
    first, second = bytes(range(256)) * 50, b"a file from outside"

    @h.plays
    def brain(t):
        if t.has("submit_write") and "Write the file" in t.said:
            if t.results:
                (t.folder / "out.bin").write_bytes(b"changed afterwards")
                return "ok"
            (t.folder / "out.bin").write_bytes(first)
            return submit("write", "out.bin")
        if t.results:
            return "ok"
        found = [p for p in (t.folder / "in").rglob("*") if p.is_file() and str(p.relative_to(t.folder)) in t.said]
        return submit("read", str(sorted(p.name for p in found if p.read_bytes() in (first, second))))

    async def flow():
        (tmp_path / "outside.txt").write_bytes(second)
        book, other = await Copyist().write(), File(tmp_path / "outside.txt")
        (tmp_path / "outside.txt").unlink()
        assert book.bytes() == first and book.name == "out.bin"
        return await Copyist().read(book, [other])

    assert go(flow(), tmp_path / "run") == "['out.bin', 'outside.txt']"


def test_a_file_that_is_not_there_is_refused(tmp_path):
    @h.plays
    def brain(t):
        if not t.results:
            return submit("write", "nowhere.txt")
        (t.folder / "real.txt").write_text("here")
        return submit("write", "real.txt") if "nowhere.txt" in t.results[-1] else "ok"

    async def flow():
        return (await Copyist().write()).text()

    assert go(flow(), tmp_path) == "here"


def test_a_wrong_type_is_refused_with_a_reason_and_can_be_corrected(tmp_path):
    @h.plays
    def brain(t):
        if not t.results:
            return submit("a_point", {"x": "many", "y": 2})
        return submit("a_point", {"x": 1, "y": 2}) if "valid integer" in t.results[-1] else "ok"

    async def flow():
        return await Sampler().a_point()

    assert go(flow(), tmp_path) == Point(1, 2)


def test_the_task_that_was_not_given_cannot_be_submitted(tmp_path):
    @h.plays
    def brain(t):
        return [submit("merge", "wrong one"), submit("build", "right one")][len(t.results)] if len(t.results) < 2 else "ok"

    async def flow():
        return await Worker().build("apple")

    assert go(flow(), tmp_path) == "right one"


def test_giving_up_raises_who_and_why(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "done") if "window" in t.said else Call("give_up", {"reason": "no wood left"})

    async def flow():
        w = Worker()
        with pytest.raises(GaveUp) as e:
            await w.build("door")
        assert await w.build("window") == "done"  # it can still be asked for something else
        return e.value.who, e.value.reason

    who, reason = go(flow(), tmp_path)
    assert who == "worker-1" and "no wood left" in reason
    settled(tmp_path)


def test_a_silent_agent_is_reminded_three_times_then_given_up(tmp_path):
    turns = []

    @h.plays
    def brain(t):
        turns.append(t)
        return "hm"

    async def flow():
        with pytest.raises(GaveUp):
            await Worker().build("door")

    go(flow(), tmp_path)
    assert len(turns) == 4 and len(turns[-1].users) == 4
    assert len(rows(tmp_path, "select id from messages where kind='remind'")) == 3
    settled(tmp_path)


def test_the_third_reminder_can_still_help(tmp_path):
    @h.plays
    def brain(t):
        return "hm" if t.results or len(t.users) < 4 else submit("build", "at last")

    async def flow():
        return await Worker().build("door")

    assert go(flow(), tmp_path) == "at last"


# rules and their checks


def says_why(result): return "too short" if len(result) < 5 else None


def says_no(result): return len(result) >= 5


def asserts(result): assert len(result) >= 5, "five letters at least"


def breaks(result):
    return result[5] == "f"


async def says_later(result):
    await asyncio.sleep(0)
    return "too short" if len(result) < 5 else ""


@pytest.mark.parametrize("check, why", [
    (says_why, "too short"), (says_no, "Be long."), (asserts, "five letters at least"), (says_later, "too short"), (breaks, "IndexError: string index out of range")])
def test_a_check_refuses_with_its_reason(tmp_path, check, why):
    @h.plays
    def brain(t):
        if not t.results:
            return submit("build", "abc")
        return submit("build", "abcdef") if why in t.results[-1] else "ok"

    async def flow():
        return await Worker(principles=[Principle("Be long.", check)]).build("word")

    assert go(flow(), tmp_path) == "abcdef"


def test_a_sync_check_runs_in_a_thread_and_knows_who_submits(tmp_path):
    saw = {}

    def check(result):
        who = caller()
        saw.update(who=who, inputs=who.inputs, wrote=(who.folder / "door.txt").read_text(), thread=threading.current_thread())

    @h.plays
    def brain(t):
        (t.folder / "door.txt").write_text("a door")
        return "ok" if t.results else submit("build", "done")

    async def flow():
        await Worker(principles=[Principle("Write it down.", check)]).build("door")

    go(flow(), tmp_path)
    assert saw.pop("thread") is not threading.main_thread()
    assert saw == {"who": "worker-1", "inputs": {"part": "door"}, "wrote": "a door"}


def test_an_agent_whose_results_are_refused_again_and_again_has_given_up(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.results and "is over" in t.results[-1] else submit("build", "done")

    async def flow():
        await Worker(principles=[Principle("Divide.", lambda result: 1 / 0)]).build("door")

    with pytest.raises(GaveUp, match="refused 10 times, the last time because: ZeroDivisionError"):
        go(flow(), tmp_path)
    assert h.count("started") == 1 and [r["state"] for r in rows(tmp_path, "select state from calls")] == ["open"]


def test_a_check_that_answers_nonsense_ends_the_run(tmp_path):
    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "done")

    async def flow():
        await Worker(principles=[Principle("Count.", lambda result: 7)]).build("door")

    with pytest.raises(TypeError, match="returned int"):
        go(flow(), tmp_path)


def test_an_agent_can_be_asked_inside_a_check(tmp_path):
    async def reviewed(result):
        return await Worker().merge([result]) == "good" or "the reviewer does not like it"

    @h.plays
    def brain(t):
        if "Merge the parts" in t.said:
            return "ok" if t.results else submit("merge", "good" if "nice" in t.said else "bad")
        if not t.results:
            return submit("build", "ugly")
        return submit("build", "nice") if "does not like" in t.results[-1] else "ok"

    async def flow():
        return await Worker(principles=[Principle("The reviewer decides.", reviewed)]).build("door")

    assert go(flow(), tmp_path, at_once=1) == "nice"
    settled(tmp_path)


def test_principles_come_from_scope_class_parent_and_instance(tmp_path):
    minds = []

    class Careful(Worker):
        principles = ["Rule of the parent."]

    class Child(Careful):
        principles = ["Rule of the class."]

    @h.plays
    def brain(t):
        minds.append(t.system)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        with scope(principles=["Rule of the scope."]):
            await Child(principles=["Rule of the instance."]).build("door")

    go(flow(), tmp_path)
    assert all(f"Rule of the {x}." in minds[0] for x in ("scope", "class", "parent", "instance"))


# settings


def test_the_harness_gets_model_and_tools(tmp_path):
    saw = []

    @h.plays
    def brain(t):
        saw.append((t.model, t.has("read"), t.has("shell")))
        return "ok" if t.results else submit("build", "done")

    async def flow():
        await Worker(model="p/m#high", tools=["read"]).build("door")

    go(flow(), tmp_path)
    assert saw[0] == ("p/m#high", True, False)


def test_a_run_opens_one_harness_of_each_class(tmp_path):
    class Another(Pretend): ...

    def brain(t):
        return "ok" if t.results else submit("build", "done")

    def flow(*harnesses):
        async def flow():
            return await gather(*(Worker(harness=x).build("door") for x in harnesses))
        return flow()

    same, equal, other = Pretend(brain), Pretend(brain), Another(brain)
    assert go(flow(same, equal, other), tmp_path / "1") == ["done"] * 3
    assert same.count("open") + equal.count("open") == 1 == other.count("open")
    with pytest.raises(Exception, match="Pretend"):
        go(flow(same, Pretend(brain, seed=1)), tmp_path / "2")


def test_an_unknown_tool_is_an_error(tmp_path):
    async def flow():
        await Worker(tools=["teleport"]).build("door")

    with pytest.raises(ValueError, match="teleport"):
        go(flow(), tmp_path)


def test_what_is_used_is_found_from_the_inside(tmp_path):
    @h.plays
    def brain(t):
        return submit("build", t.answers("box_look")[0]) if len(t.results) == 1 else "ok" if t.results else Call("teem_box_look")

    async def flow():
        with scope(Box("outer")), scope(Box("inner")):
            return await Packer().build("door")

    assert "box inner" in go(flow(), tmp_path)


def test_what_is_used_but_not_there_is_an_error(tmp_path):
    async def flow():
        await Packer().build("door")

    with pytest.raises(Exception, match="Box"):
        go(flow(), tmp_path)


def test_the_folder_is_named_after_flow_and_arguments(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "done")

    async def house(goal):
        return caller(), await Worker().build(goal)

    assert go(house("a")) == go(house("a")) == (Who("flow"), "done")
    assert h.count("started") == 1
    go(house("b"))
    assert h.count("started") == 2 and len(list(Path(".teem").glob("*-house-*"))) == 2


def misspelled():
    class W(Agent):
        modle = "x"


def no_docstring():
    class W(Agent):
        @task
        async def build(self) -> str: ...


def no_return_type():
    class W(Agent):
        @task
        async def build(self):
            "Build."


def with_code():
    class W(Agent):
        @task
        async def build(self) -> str:
            "Build."
            return "me"


def own_init():
    class W(Agent):
        def __init__(self, what): self.what = what


def forgotten_task():
    class W(Agent):
        async def build(self) -> str:
            "Build."


@pytest.mark.parametrize("define", [misspelled, no_docstring, no_return_type, with_code, own_init, forgotten_task])
def test_mistakes_in_a_class_are_raised_when_it_is_defined(define):
    with pytest.raises(TypeError):
        define()
    with pytest.raises(TypeError):
        Worker(modle="x")


def test_the_next_call_has_the_rules_of_its_own_scope(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "English" if "Only English" in t.system else "German" if "Only German" in t.system else "?"))

    async def flow():
        w = Worker()
        with scope(principles=["Only English."]):
            a = await w.build("one")
        with scope(principles=["Only German."]):
            return a, await w.build("two")
    assert go(flow(), tmp_path) == ("English", "German")
    settled(tmp_path)


def test_a_result_with_aliases_comes_back_from_the_store(tmp_path):
    class Mail(pydantic.BaseModel):
        sender: str = pydantic.Field(alias="from")

    class Clerk(Agent):
        harness = h

        @task
        async def write(self) -> Mail:
            "Write a mail."
    h.plays(lambda t: "ok" if t.results else submit("write", {"from": "me"}))

    async def flow():
        return (await Clerk().write()).sender
    assert go(flow(), tmp_path) == go(flow(), tmp_path) == "me"
    assert h.count("started") == 1


def test_a_set_names_the_same_folder_in_every_process(tmp_path):
    code = """if True:
        import dataclasses, pydantic
        from teem.values import plain
        class Model(pydantic.BaseModel):
            who: set[str]
        @dataclasses.dataclass(slots=True)
        class Data:
            who: set[str]
        who = {'ann', 'bob', 'cleo', 'dora'}
        print(plain([who, Model(who=who), {'x': Data(who)}]))"""
    assert len({subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONHASHSEED": str(i)}, capture_output=True, text=True, check=True).stdout
                for i in range(3)}) == 1


def chinese_task():
    class Writer(Agent):
        @task
        async def 写作(self) -> str:
            "Write."


def chinese_input():
    class Box(Shared):
        @tool
        def put(self, 什么: str):
            "Put something in."


def chinese_shared():
    class 投票箱(Shared):
        pass


@pytest.mark.parametrize("define", [chinese_task, chinese_input, chinese_shared])
def test_names_that_models_do_not_take(define):
    with pytest.raises(TypeError, match="models take only"):
        define()


def test_agents_may_have_any_name(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", caller_of(t)))

    def caller_of(t):
        return t.name

    class 工人(Worker):
        folder = "all"

    async def flow():
        return await 工人().build("x")
    assert go(flow(), tmp_path) == "工人-1"


@pytest.mark.parametrize(("wrong", "why"), [
    (lambda: scope(principles="Only Chinese."), "principles is a list"),
    (lambda: Worker(uses=[Shared()]), "uses lists classes"),
])
def test_slips(wrong, why):
    with pytest.raises(TypeError, match=why):
        wrong()


async def test_a_forgotten_await(tmp_path):
    forgotten = Worker().build("a")
    with pytest.raises(TypeError, match="Write await"):
        Worker.build.spec.bind([forgotten], {})
    forgotten.close()
