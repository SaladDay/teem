"What is said to agents, by each other, by the program and by humans."
import asyncio
import json
import re
from dataclasses import dataclass

import pytest
from pretend import Call, Pretend, go, rows, seen, settled, state, submit, until

from teem import Agent, File, Principle, Shared, Who, caller, scope, task, tell, tool

h = Pretend("test_talk")


class Phone(Shared):
    @tool
    def call(self, who: str, text: str) -> bool:
        "Tell somebody something."
        return tell(who, text)

    @tool
    def show(self, who: str, picture: File) -> bool:
        "Show somebody a picture."
        return tell(who, "look at this:", picture, {"stars": 5})

    @tool
    def listen(self) -> str:
        "Nothing happens."
        return "silence"


class Worker(Agent):
    harness = h
    uses = [Phone]

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Asker(Agent):
    harness = h
    tools = ["question"]

    @task
    async def paint(self) -> str:
        "Paint the door."


def reminders(folder) -> int:
    return len(rows(folder, "select id from messages where kind='remind'"))


def test_a_working_agent_hears_it_at_its_next_step(tmp_path):
    thinking, told = asyncio.Event(), asyncio.Event()

    @h.plays
    async def brain(t):
        if "psst" in t.said:
            return "ok" if t.results else submit("build", "heard")
        thinking.set()
        await told.wait()
        return await asyncio.sleep(.01, Call("phone_listen"))

    async def flow():
        phone = Phone()
        with scope(phone):
            call = asyncio.create_task(Worker().build("door"))
            await thinking.wait()
            assert phone.call("worker-1", "psst") is True
            told.set()
            return await call

    assert go(flow(), tmp_path) == "heard"
    assert h.count("started") == 1
    settled(tmp_path)


def test_an_agent_without_a_call_hears_it_at_its_next_one(tmp_path):
    heard = []

    @h.plays
    def brain(t):
        heard.append(t.heard)
        return "ok" if t.results else submit("build", "done")

    async def flow():
        phone = Phone()
        with scope(phone):
            w = Worker()
            await w.build("door")
            assert phone.call(w.name, "the paint is wet") is False
            await asyncio.sleep(.1)
            assert "the paint is wet" not in "".join(heard)
            await w.build("window")
        assert "the paint is wet" in heard[-1]

    go(flow(), tmp_path)
    settled(tmp_path)


def test_values_and_files_can_be_told(tmp_path):
    (tmp_path / "cat.png").write_bytes(b"\x89 meow")

    @h.plays
    def brain(t):
        if t.results:
            return "ok"
        if "look at this" not in t.said:
            return Call("wait", {"reason": "a picture"})
        assert "stars" in t.said
        return submit("build", (t.folder / re.search(r"in/\S+/cat\.png", t.said)[0]).read_bytes().decode("latin1"))

    async def flow():
        phone = Phone()
        with scope(phone):
            call = asyncio.create_task(Worker().build("door"))
            await until(lambda: state(tmp_path / "run", "worker-1") == "waiting")
            assert phone.show("worker-1", File(tmp_path / "cat.png")) is True
            return await call

    assert go(flow(), tmp_path / "run") == "\x89 meow"


def test_submitting_is_refused_while_something_said_is_not_read(tmp_path):
    thinking, told = asyncio.Event(), asyncio.Event()

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "one more thing" in t.said:
            return submit("build", "with the thing")
        thinking.set()
        await told.wait()
        return submit("build", "without the thing")

    async def flow():
        phone = Phone()
        with scope(phone):
            call = asyncio.create_task(Worker().build("door"))
            await thinking.wait()
            phone.call("worker-1", "one more thing")
            told.set()
            return await call

    assert go(flow(), tmp_path) == "with the thing"
    settled(tmp_path)


def test_something_said_during_the_checks_refuses_too(tmp_path):
    checking, told = asyncio.Event(), asyncio.Event()

    async def check(result):
        checking.set()
        await told.wait()

    @h.plays
    def brain(t):
        return "ok" if t.results else submit("build", "with the thing" if "one more thing" in t.said else "without the thing")

    async def flow():
        phone = Phone()
        with scope(phone):
            call = asyncio.create_task(Worker(principles=[Principle("Slowly.", check)]).build("door"))
            await checking.wait()
            phone.call("worker-1", "one more thing")
            told.set()
            return await call

    assert go(flow(), tmp_path) == "with the thing"


def test_two_results_in_one_step_count_once(tmp_path):
    answers = []

    @h.plays
    def brain(t):
        answers.extend(t.results)
        return "ok" if t.results else [submit("build", "one"), submit("build", "two")]

    async def flow():
        with scope(Phone()):
            return await Worker().build("door")

    assert go(flow(), tmp_path) in ("one", "two")
    assert len(answers) == 2 and answers[0] != answers[1]


def test_the_end_of_an_old_turn_that_is_heard_late_is_not_taken_for_silence(tmp_path):
    @h.plays
    async def brain(t):
        if "please" not in t.said:
            return "ok" if t.results else Call("wait", {"reason": "a call"})
        await asyncio.sleep(.2)
        return "ok" if t.results else submit("build", "done")

    late = Pretend(h.brain, lag=.1)

    async def flow():
        phone = Phone()
        with scope(phone):
            for i in range(1, 6):
                call = asyncio.create_task(Worker(harness=late).build(f"{i}"))
                await until(lambda i=i: late.count("say") == 2 * i - 1 and late.working)
                await until(lambda: not late.working)
                phone.call(f"worker-{i}", "please hand it in")
                assert await call == "done"

    go(flow(), tmp_path)
    assert reminders(tmp_path) == 0
    settled(tmp_path)


def test_a_question_waits_for_a_human(tmp_path):
    @h.plays
    def brain(t):
        if t.results:
            return "ok"
        return submit("paint", t.said) if "blue" in t.said else Call("ask", {"question": "Red or blue?"})

    async def flow():
        call = asyncio.create_task(Asker().paint())
        await until(lambda: state(tmp_path, "asker-1") == "asking" and not h.working)
        await asyncio.sleep(.1)
        assert reminders(tmp_path) == 0
        h.human("asker-1", "blue")
        return await call

    assert go(flow(), tmp_path) == "blue"
    settled(tmp_path)


def test_only_who_may_ask_can_ask(tmp_path):
    can = {}

    @h.plays
    def brain(t):
        can[t.name] = t.has("teem_ask")
        return "ok" if t.results else submit("paint" if t.has("submit_paint") else "build", "done")

    async def flow():
        with scope(Phone()):
            await Asker().paint()
            await Worker().build("door")

    go(flow(), tmp_path)
    assert can == {"asker-1": True, "worker-1": False}


def test_who_was_stopped_by_a_human_is_held_until_it_submits(tmp_path):
    @h.plays
    async def brain(t):
        if "hand it in" in t.said:
            return "ok" if t.results else submit("build", "done")
        if "explain" not in t.said:
            await asyncio.sleep(60)
        return "I was just thinking"

    async def flow():
        with scope(Phone()):
            call = asyncio.create_task(Worker().build("door"))
            await until(lambda: h.working)
            h.human_stop("worker-1")
            await until(lambda: state(tmp_path, "worker-1") == "held")
            h.human("worker-1", "explain")
            await until(lambda: h.count("silent") == 1)
            await asyncio.sleep(.2)
            assert state(tmp_path, "worker-1") == "held" and reminders(tmp_path) == 0
            h.human("worker-1", "hand it in")
            return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


def test_a_human_word_in_between_does_not_disturb(tmp_path):
    thinking = asyncio.Event()

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        if "how is it going" in t.said:
            return "fine"
        thinking.set()
        await asyncio.sleep(.1 if len(t.users) == 1 else 0)
        return submit("build", "done")

    async def flow():
        with scope(Phone()):
            call = asyncio.create_task(Worker().build("door"))
            await thinking.wait()
            h.human("worker-1", "how is it going?")
            return await call

    assert go(flow(), tmp_path) == "done"
    settled(tmp_path)


@dataclass
class Card:
    job: str
    boss: Who


class Desk(Shared):
    "Who works for whom."

    @tool
    def card(self, job: str) -> Card:
        "Yours."
        return Card(job, caller())

    @tool
    def boss(self, card: Card) -> str:
        "Whose card it is, and where that one works."
        return f"{card.boss} in {card.boss.folder.name}"


class Clerk(Agent):
    harness = h
    uses = [Desk]

    @task
    async def check(self, card: Card) -> Card:
        "Is it right?"


def test_who_it_was_can_stand_in_a_record(tmp_path):
    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if not t.results:
            return Call("desk_card", {"job": "sums"})
        card = json.loads(t.all_results[0])
        return submit("check", card) if len(t.all_results) > 1 else Call("desk_boss", {"card": card})

    async def flow():
        with scope(Desk()):
            return await Clerk().check(Card("sums", Who("flow")))
    for _ in range(2):  # and out of the record
        out = go(flow(), tmp_path)
        assert out == Card("sums", "clerk-1") and type(out.boss) is Who
    assert "clerk-1 in clerk-1" in seen(tmp_path)["clerk-1"][0].all_results


def test_in_a_shared_folder_each_class_keeps_its_own_tools(tmp_path):
    both = asyncio.Barrier(2)

    class Writer(Agent):
        harness, folder = h, "app"

        @task
        async def write(self) -> str:
            "Write the app."

    class Tester(Agent):
        harness, folder = h, "app"

        @task
        async def test(self) -> str:
            "Test the app."

    @h.plays
    async def brain(t):
        if t.results:
            return "ok"
        await both.wait()
        (t.folder / t.name).touch()
        await both.wait()
        return submit("write" if "Write the app" in t.said else "test", str(sorted(p.name for p in t.folder.glob("*-1"))))

    async def flow():
        return await asyncio.gather(Writer().write(), Tester().test())

    assert go(flow(), tmp_path) == ["['tester-1', 'writer-1']"] * 2
    settled(tmp_path)


def test_the_flow_can_tell(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", t.heard))

    async def flow():
        w = Worker()
        with scope(Phone()):
            await w.build("one")
            assert tell(w.name, "psst") is False
            return await w.build("two")
    assert "psst" in go(flow(), tmp_path)
    settled(tmp_path)


def test_a_human_word_in_the_middle_of_a_turn_is_read_before_the_result_counts(tmp_path):
    thinking, told = asyncio.Event(), asyncio.Event()

    @h.plays
    async def brain(t):
        if t.answers("submit_paint")[-1:] == ["Accepted. Your task is done; end your turn."]:
            return "ok"
        if "window" in t.heard:
            return submit("paint", "with a window")
        thinking.set()
        await told.wait()
        return submit("paint", "without a window")

    async def flow():
        t = asyncio.create_task(Asker().paint())
        await thinking.wait()
        h.human("asker-1", "Add a window.")
        told.set()
        return await t
    assert go(flow(), tmp_path) == "with a window"


def test_a_question_stays_when_something_else_is_said(tmp_path):
    @h.plays
    async def brain(t):
        if "blue" in t.heard:
            return "ok" if t.answers("submit_paint") else submit("paint", "blue")
        if t.results:
            return await asyncio.sleep(.2, "I wait for the human.")
        return Call("ask", {"question": "Red or blue?"})

    async def flow():
        t = asyncio.create_task(Asker().paint())
        await until(lambda: state(tmp_path, "asker-1") == "asking")
        tell("asker-1", "the paint is wet")
        await until(lambda: h.count("silent") and not h.working)
        await asyncio.sleep(.1)
        assert rows(tmp_path, "select state, note from agents") == [{"state": "asking", "note": "Red or blue?"}]
        h.human("asker-1", "blue")
        return await t
    assert go(flow(), tmp_path) == "blue"
    assert reminders(tmp_path) == 0


@pytest.mark.parametrize("stop", [False, True])
def test_a_human_talks_to_somebody_whose_next_task_waits_in_line(tmp_path, stop):
    free = asyncio.Event()

    @h.plays
    async def brain(t):
        if t.name == "worker-2":
            await free.wait()
        if "chat" in t.said and stop:
            await asyncio.sleep(60)
        return "ok" if t.results else submit("build", "two" if "part: two" in t.heard else "one")

    async def flow():
        w = Worker()
        with scope(Phone()):
            one = await w.build("one")
            other = asyncio.create_task(Worker().build("other"))
            two = asyncio.create_task(w.build("two"))
            await until(lambda: h.working == ["worker-2"])
            h.human("worker-1", "a chat")
            if stop:
                await until(lambda: "worker-1" in h.working)
                h.human_stop("worker-1")
            await until(lambda: h.count("stopped" if stop else "silent", "worker-1") >= 1)
            free.set()
            await other
            return one, await two
    assert go(flow(), tmp_path, at_once=1) == ("one", "two")


def test_a_shortened_conversation_hears_its_task_again(tmp_path):
    thinking, told = asyncio.Event(), asyncio.Event()

    @h.plays
    async def brain(t):
        if "summed up" not in t.heard:
            thinking.set()
            await told.wait()
            return Call("phone_listen")
        return "ok" if t.answers("submit_build") else submit("build", t.said)

    async def flow():
        with scope(Phone()):
            t = asyncio.create_task(Worker().build("the exact words"))
            await thinking.wait()
            for _ in range(3):  # nothing done in between: once is enough
                h._hear(h._find("worker-1"), "shortened")
            await until(lambda: h.count("shortened") == 3)
            told.set()
            return await t
    out = go(flow(), tmp_path)
    assert "word for word" in out and "part: the exact words" in out
    assert len(rows(tmp_path, "select id from messages where kind='again'")) == 1
