"Things that come together badly, each found once by hand."
import asyncio
import os
import signal
from contextlib import suppress

import pytest
from pretend import Call, Pretend, TurnFailed, go, rows, settled, state, submit, until
from tasks import Tasks

from teem import Agent, File, GaveUp, Shared, caller, gather, look, run, scope, start, task, tell, tool
from teem.store import Store

h = Pretend("test_corners")


class Worker(Agent):
    harness = h

    @task
    async def build(self, part: str) -> str:
        "Build one part."

    @task
    async def compare(self, p1: str, p2: str) -> str:
        "Compare them."


class Queue(Shared):
    "Topics for everybody."

    def __init__(self, topics: list[str] = ()):
        self.topics, self.line, self.by = topics, [], {}

    @tool
    def take(self) -> str:
        "Take one."
        return self.topics.pop(0)

    @tool
    def assign(self, thing: str, owner: str, fn: str) -> str:
        "Say whose it is."
        self.by[thing] = owner + fn
        return "assigned"

    @tool
    async def stand(self) -> str:
        "Stand in line."
        line = self.line
        await asyncio.sleep(.2)
        line.append("me")
        return "in"

    @tool
    def push(self):
        "Fails."
        self.line.append("x")
        raise ValueError("no")

    @tool
    def tell(self, who: str, text: str) -> bool:
        "Tell somebody something."
        return tell(who, text)

    @tool
    def job(self, x: str) -> str:
        "Start something."
        return start(slow_end if x == "slow" else leader, x)

    @tool
    def tick(self) -> str:
        "Start the clock."
        return start(tick)

    def ended(self, job):
        if job.by != "flow":
            tell(job.by, "it failed" if job.error else str(job.result))


async def slow_end(x: str) -> str:
    try:
        await asyncio.sleep(.5)
        return "the job is done"
    finally:
        await asyncio.sleep(.3)


ticks = []


async def tick():
    while True:
        ticks.append(1)
        await asyncio.sleep(.01)


async def leader(x: str):
    with scope(q := Queue()):
        q.tick()
        await asyncio.sleep(60)


class Queued(Worker):
    uses = [Queue]


def test_the_list_of_the_flow_stays_as_it_is(tmp_path):
    h.plays(lambda t: "ok" if t.answers("submit_build") else submit("build", t.all_results[-1]) if t.all_results else Call("queue_take"))

    async def flow(topics):
        with scope(Queue(topics)):
            return await gather(*(Queued().build(f"number {i}") for i in range(len(topics))))
    first = go(flow(["a", "b", "c"]), tmp_path)
    assert sorted(first) == ["a", "b", "c"] and go(flow(["a", "b", "c"]), tmp_path) == first


def test_inputs_with_names_we_use_ourselves(tmp_path):
    @h.plays
    def brain(t):
        if "Compare" in t.said:
            return "ok" if t.results else submit("compare", t.said.splitlines()[2] + t.said.splitlines()[4])
        return [Call("queue_assign", {"thing": "door", "owner": "Ann", "fn": "!"}), submit("build", "x"), "ok"][len(t.all_results)]

    async def flow(first):
        with scope(q := Queue()):
            await Queued().build("x")
            return q.by, await Worker().compare(first, "blue")
    assert go(flow("red"), tmp_path) == ({"door": "Ann!"}, "p1: redp2: blue")
    assert go(flow("green"), tmp_path)[1] == "p1: greenp2: blue"


def test_a_failing_tool_leaves_a_new_list_in_the_hands_of_a_sleeping_one(tmp_path):
    h.plays(lambda t: [Call("queue_stand") if "a" in t.heard.split() else Call("queue_push"), submit("build", "x"), "ok"][len(t.all_results)])

    async def flow():
        with scope(q := Queue()):
            t = asyncio.create_task(Queued().build("a"))
            await asyncio.sleep(.1)
            await Queued().build("b")
            await t
            return q.line
    assert go(flow(), tmp_path) == ["me"]


@pytest.mark.parametrize("how", ["dies", "restart"])
def test_who_waits_for_its_own_command_hears_that_it_is_gone(tmp_path, how):
    class Cut(BaseException):
        pass

    @h.plays
    def brain(t):
        if "interrupted by a restart" in t.heard:
            return "ok" if "Accepted" in "".join(t.results) else submit("build", "x")
        return [Call("shell", {"seconds": 600}), Call("wait", {"reason": "my own test run"}), "waiting"][len(t.all_results)]

    async def flow(first):
        t = asyncio.create_task(Worker(tools=["shell"]).build("x"))
        if first:
            await until(lambda: state(tmp_path, "worker-1") == "waiting")
            if how == "restart":
                raise Cut
            h.server_dies()
        return await t
    if how == "restart":
        with pytest.raises(Cut):
            go(flow(True), tmp_path)
    assert go(flow(how == "dies"), tmp_path, limit=10) == "x"


def test_a_paused_task_is_not_said_in_the_next_one(tmp_path):
    heard = []

    @h.plays
    def brain(t):
        heard.append(t.heard)
        return "ok" if t.results else submit("build", "pear")

    async def flow():
        w = Worker()
        h.bad_says += ["before"]
        with suppress(TimeoutError):
            async with asyncio.timeout(.3):
                await w.build("apple")
        return await w.build("pear")
    assert go(flow(), tmp_path) == "pear" and "apple" not in "".join(heard)


def test_a_job_that_is_taken_up_while_it_still_cleans_up(tmp_path):
    h.plays(lambda t: "ok" if "Accepted" in "".join(t.results) else submit("build", t.said) if "the job" in t.said or "failed" in t.said
            else "waiting" if t.all_results else Call("queue_job", {"x": "slow"}))

    async def flow():
        with scope(Queue()):
            w = Queued()
            with suppress(TimeoutError):
                async with asyncio.timeout(.3):
                    await w.build("x")
            return await w.build("x")
    assert go(flow(), tmp_path) == "the job is done"
    settled(tmp_path)


def test_what_a_job_has_started_ends_with_it(tmp_path):
    h.plays(lambda t: "waiting" if t.all_results else Call("queue_job", {"x": "lead"}))
    ticks.clear()

    async def flow():
        with scope(Queue()):
            with suppress(TimeoutError):
                async with asyncio.timeout(1):
                    await Queued().build("x")
            await asyncio.sleep(.1)
            n = len(ticks)
            await asyncio.sleep(.2)
            return n, len(ticks)
    n, later = go(flow(), tmp_path)
    assert n == later > 0


def test_an_object_inside_another_one_has_to_be_in_a_scope(tmp_path):
    class Outer(Shared):
        def __init__(self):
            self._inner = Queue()

        @tool
        def begin(self) -> str:
            "Begin."
            return self._inner.job("slow")

    async def flow():
        with scope(o := Outer()):
            o.begin()
    with pytest.raises(RuntimeError, match="Queue is used for the first time inside a tool"):
        go(flow(), tmp_path)


def test_a_deleted_conversation_is_told_again_what_others_had_said(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "red") if "the colour is red" in t.heard and h.count("lost") else "hm")

    async def flow():
        with scope(q := Queue()):
            t = asyncio.create_task(Queued().build("x"))
            await until(lambda: h.count("silent"))
            q.tell("queued-1", "the colour is red")
            await until(lambda: rows(tmp_path, "select 1 from messages where kind='tell' and state='sent'"))
            h.human_deletes("queued-1")
            return await t
    assert go(flow(), tmp_path) == "red"


def test_the_flow_can_clean_up_behind_itself(tmp_path):
    done = []

    async def flow():
        for after in (.2, .3):  # a terminal that is closed says it twice, with SIGHUP
            asyncio.get_running_loop().call_later(after, os.kill, os.getpid(), signal.SIGTERM)
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(.2)
            done.append("cleaned up")
    with pytest.raises(asyncio.CancelledError):
        go(flow(), tmp_path)
    assert done


def test_a_flow_that_awaits_what_it_has_cancelled_was_not_stopped(tmp_path, capsys):
    async def flow():
        t = asyncio.ensure_future(asyncio.sleep(60))
        await asyncio.sleep(0)
        t.cancel()
        await t
    with pytest.raises(asyncio.CancelledError) as e:
        go(flow(), tmp_path)
    assert "stopped" not in capsys.readouterr().err and "flow" in [f.name for f in e.traceback]  # the line that has to be put right


def test_what_the_program_does_at_a_signal_is_left_to_it(tmp_path):
    def mine(*_):
        raise SystemExit(3)

    async def flow():
        asyncio.get_running_loop().call_later(.2, os.kill, os.getpid(), signal.SIGTERM)
        await asyncio.sleep(60)
    before = signal.signal(signal.SIGTERM, mine)
    try:
        with pytest.raises(SystemExit):
            go(flow(), tmp_path)
        assert signal.getsignal(signal.SIGTERM) is mine
    finally:
        signal.signal(signal.SIGTERM, before)
    assert look(tmp_path).state == "stopped"


@pytest.mark.parametrize("notes", [0, 1])
def test_nobody_else_can_read_a_run_in_a_folder_that_was_there(tmp_path, notes):
    folder = tmp_path / "mine"
    folder.mkdir()
    for i in range(notes):
        (folder / f"{i}.txt").touch()

    async def flow():
        return 1

    run(flow(), folder)
    assert not any((folder / x).stat().st_mode & 0o77 for x in ("run.db", "files", "agents", "home"))
    assert (folder / ".gitignore").exists() == (not notes)  # what else is in there may belong into a repository


def test_after_a_run_of_another_version_a_new_one_can_be_started(tmp_path):
    async def flow():
        return "x"
    go(flow(), tmp_path / "a")
    s = Store(tmp_path / "a" / "run.db", write=True)
    s.db.execute("pragma user_version=1")
    s.close()
    with pytest.raises(ValueError, match="another version"):
        go(flow(), tmp_path / "a")
    assert go(flow(), tmp_path / "b") == "x"


@pytest.mark.parametrize("folder", ["/home/me/project", "../x", ".."])
def test_a_folder_is_a_name(folder):
    with pytest.raises(ValueError, match="folder is a name, not a path"):
        Worker(folder=folder)


def test_what_people_see(tmp_path):
    class Painter(Agent):
        harness = h
        uses = [Queue]

        @task
        async def paint(self) -> File:
            "Paint."

    @h.plays
    def brain(t):
        (t.folder / "a.png").write_text("x")
        if t.said == "note":
            return "ok" if t.results else submit("paint", "a.png")
        return [submit("paint", "b.png"), Call("queue_tell", {"who": t.name, "text": "note"}), "hm"][len(t.all_results)]

    async def flow():
        with scope(Queue()):
            await Painter().paint()
    go(flow(), tmp_path)
    assert "there is no file b.png" in rows(tmp_path, "select data from events where kind='refused'")[0]["data"]
    assert [r["sender"] for r in rows(tmp_path, "select sender from messages where kind='tell'")] == [""]
    assert str(caller()) == "flow"


def test_a_file_can_be_read_after_the_run(tmp_path):
    class Painter(Agent):
        harness = h

        @task
        async def paint(self) -> File:
            "Paint."

    @h.plays
    def brain(t):
        (t.folder / "a.md").write_text("red")
        return "ok" if t.results else submit("paint", "a.md")

    async def flow(given=None):
        return given.text() if given else await Painter().paint()
    f = go(flow(), tmp_path / "a")
    assert f.text() == "red" and go(flow(f), tmp_path / "b") == "red" and go(flow(), tmp_path / "a").text() == "red"


@pytest.mark.parametrize("how", ["gather", "create_task", "TaskGroup", "as_completed"])
def test_async_tools_side_by_side_in_the_flow(tmp_path, how):
    async def flow():
        with scope(q := Queue()):
            if how == "gather":
                out = await gather(q.stand(), q.stand())
            elif how == "create_task":
                out = [await t for t in [asyncio.create_task(q.stand()), asyncio.create_task(q.stand())]]
            elif how == "TaskGroup":
                async with asyncio.TaskGroup() as g:
                    ts = [g.create_task(q.stand()), g.create_task(q.stand())]
                out = [t.result() for t in ts]
            else:
                out = [await t for t in asyncio.as_completed([q.stand(), q.stand()])]
            return out, q.line
    for _ in range(3):
        assert go(flow(), tmp_path) == (["in", "in"], ["me", "me"])


def test_what_can_be_read_only_once_is_refused(tmp_path):
    async def flow(x):
        return list(x)
    with pytest.raises(TypeError, match="x is not plain data"):
        run(flow(c for c in "abc"))

    async def two():
        return await gather(flow(c for c in "abc"), flow(iter("de")))
    assert go(two(), tmp_path) == [["a", "b", "c"], ["d", "e"]]


def test_no_agents_while_leaving(tmp_path):
    class Diary(Shared):
        async def left(self, who):
            await Worker().build("a summary")

    class Writer(Worker):
        uses = [Diary]
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))

    async def flow():
        with scope(Diary()):
            return await Writer().build("x")
    with pytest.raises(RuntimeError, match=r"no agents in left\(\)"):
        go(flow(), tmp_path)


def test_a_folder_of_another_version_can_be_tried_twice(tmp_path):
    async def flow():
        return "x"
    go(flow(), tmp_path)
    s = Store(tmp_path / "run.db", write=True)
    s.db.execute("pragma user_version=1")
    s.close()
    for _ in range(2):
        with pytest.raises(ValueError, match="another version"):
            go(flow(), tmp_path)


def test_a_planner_that_was_refused_with_work_still_out(tmp_path):
    class Planner(Worker):
        uses = [Tasks]

    @h.plays
    async def brain(t):
        if t.name.startswith("worker"):
            await asyncio.sleep(60)
        if "again" not in t.heard:
            if t.answers("tasks_worker_build"):
                raise TurnFailed("no", final="request")
            return Call("tasks_worker_build", {"part": "roof"})
        done = t.answers("tasks_stop")
        return submit("build", done[0]) if done and not t.answers("submit_build") else "ok" if done else Call("tasks_stop", {"task": 1})

    async def flow():
        with scope(Tasks(Worker)):
            p = Planner()
            with pytest.raises(GaveUp, match="refuses"):
                await p.build("x")
            return await p.build("again")
    assert go(flow(), tmp_path) == "Stopped: 1"
