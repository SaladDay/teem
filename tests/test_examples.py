"Every program in examples/ runs, and a second time without asking anybody. Only the harness is a pretend one."
import ast
import asyncio
import inspect
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from board import Board
from compute import Compute
from pretend import Call, Pretend, go, rows, seen, settled, submit, until

import teem
from teem import Agent, scope, task

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples"
h = Pretend("test_examples")


@pytest.fixture
def limit():
    "One that hangs is an error."
    def late(*_):
        raise SystemExit("it hangs")
    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 20, 5)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, before)


@pytest.fixture
def play(tmp_path, monkeypatch, capsys, limit):
    def play(name: str, brain, *args: str) -> str:
        "What the program prints."
        monkeypatch.setattr(Agent, "harness", h)
        monkeypatch.setattr(sys, "argv", [name, *args])
        monkeypatch.chdir(tmp_path)
        h.plays(brain)
        out = []
        for _ in range(2):
            runpy.run_path(str(EXAMPLES / name), run_name="__main__")  # an absolute path stays what it is
            out.append(capsys.readouterr().out.strip())
            settled(teem.look().folder)
            asked = h.count("started")
            h.plays(lambda t: pytest.fail("nobody has to be asked again"))
        assert asked == 0 and out[1].endswith(out[0][-5:])
        return out[0]
    return play


def one_by_one(t, *calls):
    "Each of these, then silence."
    return calls[n] if (n := len(t.all_results)) < len(calls) else "ok"


def readme(t):
    "Uses the shared object it has, then delivers the smallest thing that fits."
    done = "".join(t.results)
    if "Accepted" in done:
        return "ok"
    if t.has("glossary_add") and not t.results:
        return Call("glossary_add", {"word": "brig", "translation": "brick"})  # the second is refused
    if t.has("team_hire"):
        if len(t.all_results) == 2 and t.heard.count("is over") < 2:
            return "I wait."
        return one_by_one(t, Call("team_hire", {"part": "roof"}), Call("team_more", {"name": "".join(t.all_results[:1]), "part": "door"}), submit("reach", t.heard))
    if t.has("submit_fix"):
        (t.folder / "test_it.py").write_text("def test_it():\n    assert " + ("True" if "Not accepted" in done else "False"))
    if t.name == "writer-2":
        return "ok" if t.results else Call("give_up", {"reason": "no idea"})
    (t.folder / "x.png").write_text("a picture")
    task = re.findall(r"teem_submit_(\w+)", t.heard)[-1]
    result = t.tools[f"teem_submit_{task}"]["inputSchema"]["properties"].get("result")
    if not result:
        return submit(task)
    text = "x.png" if "path" in result.get("description", "") else f"{t.name} did it"
    return submit(task, {"array": ["a bug"] if t.name == "reader-1" else [], "boolean": True, "string": text}[result["type"]])


def blocks(name: str) -> list[str]:
    return re.findall(r"```python\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.DOTALL)


@pytest.mark.parametrize("name", ["README.md", "README.zh.md", "skills/teem/SKILL.md"])
def test_the_first_program_of_the_readme(name, play, tmp_path, capsys):
    (tmp_path / "bugs.py").write_text(blocks(name)[0], encoding="utf-8")
    (tmp_path / "shop.py").write_text("bad")
    assert play(tmp_path / "bugs.py", readme, "shop.py") == "shop.py: a bug"
    (tmp_path / "shop.py").write_text("good")
    h.plays(readme)
    runpy.run_path(str(tmp_path / "bugs.py"), run_name="__main__")
    assert capsys.readouterr().out == "\n" and h.count("started") == 1  # the reader of the new content


@pytest.mark.parametrize("name", ["README.md", "README.zh.md"])
def test_more_files_cost_only_the_new_ones(name, play, tmp_path, capsys):
    (tmp_path / "bugs.py").write_text(blocks(name)[0], encoding="utf-8")
    for file in ("shop.py", "cart.py"):
        (tmp_path / file).write_text(file)
    play(tmp_path / "bugs.py", readme, "shop.py")
    h.plays(readme)
    sys.argv.append("cart.py")
    runpy.run_path(str(tmp_path / "bugs.py"), run_name="__main__")
    assert capsys.readouterr().out == "shop.py: a bug\n" and h.count("started") == 1


FORMS = """
class Board(Shared):
    def __init__(self, topic): ...
class Team(Shared):
    @tool
    def hire(self, part: str):
        "Somebody new does it."
        start(Worker.build, part)
class Writer(Agent):
    @task
    async def draft(self, topic: str) -> str: "Write."
    @task
    async def revise(self, problem: str) -> str: "Change it."
class Editor(Agent):
    @task
    async def edit(self, text: str) -> str: "Edit."
class Critic(Agent):
    @task
    async def review(self, text: str) -> str | None: "What is wrong?"
class Worker(Agent):
    @task
    async def build(self, way: str) -> str: "Build."
class Member(Agent):
    uses = [Board]
    @task
    async def look_into(self, part: str) -> str: "Look."
class Lead(Agent):
    uses = [Team]
    @task
    async def reach(self, goal: str) -> str: "Reach it."
topic, goal, bug, ways, parts, writer, scout = "tides", "a house", "a bug", ("a", "b"), ("roof", "door"), Writer(), Worker()
"""


def forms(t):
    "The first review finds something, the second nothing."
    if t.results:
        return "ok"
    task = re.findall(r"teem_submit_(\w+)", t.heard)[-1]
    return submit(task, {"happens": True, "find": [], "review": "too long" if t.name == "critic-1" else None}.get(task, f"{t.name} did it"))


@pytest.mark.parametrize("name", ["README.md", "README.zh.md"])
def test_the_ways_of_working_in_the_readme(name, tmp_path, monkeypatch):
    rows = re.findall(r"^\| [^|]+ \| `(.+)` \|$", (ROOT / name).read_text(encoding="utf-8"), re.MULTILINE)
    space = types.ModuleType("forms")
    monkeypatch.setitem(sys.modules, "forms", space)
    monkeypatch.setattr(Agent, "harness", h)
    monkeypatch.chdir(tmp_path)
    Path("shop.py").write_text("good")
    first = blocks(name)[0]
    exec(first[:first.index("\n\nprint(")] + "\nfrom teem import *\n" + FORMS, vars(space))

    async def flow():
        space.file, space.text = teem.File("shop.py"), await space.writer.draft("tides")
        space.files = [space.file]
        await space.scout.build("look around")
        for row in rows:
            waits = eval(compile(row, row, "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), vars(space))
            if inspect.isawaitable(waits):
                await waits
        return space.text
    h.plays(forms)
    assert len(rows) == 7 and go(flow(), tmp_path / "run") == "writer-1 did it"
    assert sorted(a.kind for a in teem.look(tmp_path / "run").agents) == [
        *["Critic"] * 2, "Editor", "Lead", *["Member"] * 2, "Reader", *["Skeptic"] * 3, *["Worker"] * 3, *["Writer"] * 2]


@pytest.mark.parametrize("name", ["docs/guide.md", "docs/guide.zh.md"])
def test_every_snippet_of_the_guide(name, tmp_path, monkeypatch):
    space = types.ModuleType("readme")
    monkeypatch.setitem(sys.modules, "readme", space)
    monkeypatch.setattr(Agent, "harness", h)
    monkeypatch.chdir(tmp_path)
    subprocess.run("git init -q; echo 1 > numbers.csv; echo bad > shop.py; git add .; git -c user.name=a -c user.email=a@example.invalid commit -qm x; "
                   "echo 2 > numbers.csv", shell=True, check=True)
    exec("import asyncio, subprocess, sys\nfrom collections import Counter\nfrom contextlib import suppress\nfrom pathlib import Path\nfrom teem import *", vars(space))
    first, others = blocks("README.md")[0], blocks(name)
    exec(first[:first.index("\n\nprint(")], vars(space))

    async def flow():
        for n, block in enumerate(others):
            waits = eval(compile(block, f"{name}, snippet {n + 1}", "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT), vars(space))
            if inspect.isawaitable(waits):
                await waits
        return [*space.words], space.changed("HEAD"), space.ready, await space.lead("a house")
    h.plays(readme)
    out = go(flow(), tmp_path / "run")
    assert out[:3] == (["brig"], ["numbers.csv"], ["worker-1 did it", "worker-2 did it"])
    assert out[3].count("worker-3 did it") == 2
    assert (tmp_path / "numbers.png").read_text() == "a picture"
    assert {a.name: a.state for a in teem.look(tmp_path / "run").agents}["writer-2"] == "gaveup"
    turns = h.count("started")
    assert go(flow(), tmp_path / "run") == out and h.count("started") == turns


def test_review(play):
    def brain(t):
        if t.has("submit_draft"):
            return "ok" if t.results else submit("draft", "long") if "topic" in t.said else submit("revise", "short")
        return "ok" if t.results else submit("review", ["too long"] if "draft: long" in t.said else [])
    assert play("review.py", brain, "the sky") == "short"
    assert [a.name for a in teem.look().agents] == ["reviewer-1", "reviewer-2", "writer-1"]


def test_report(play):
    def brain(t):
        if t.results:
            return "ok"
        if "Which four to six" in t.said:
            return submit("split", ["cells", "prices"])
        if t.has("submit_finish"):
            (t.folder / "report.md").write_text("\n".join(re.findall(r"about \w+", t.said)))
            return submit("finish", "report.md")
        if t.has("submit_wrong"):
            return submit("wrong", ["not said there"] if "prices" in t.said else [])
        part = re.search(r"^part: (\w+)", t.heard, re.MULTILINE)[1]
        if "Write the chapter" in t.said:
            return submit("write", f"about {part}" + (" corrected" if "not said there" in t.said else ""))
        return submit("find", [{"claim": f"{part} are cheap", "source": "https://example.org", "words": "cheap"}])
    assert play("report.py", brain, "What is new in batteries?") == "about cells\nabout prices"


def test_search(play):
    def brain(t):
        if t.results:
            return "ok"
        if t.has("submit_holds"):
            return submit("holds", "wrong" not in t.said)
        way = "file by file" in t.said, "called" in t.said
        found = [{"file": "a.py", "line": 1, "what": "both see this"}, {"file": "a.py", "line": 2 + way[0], "what": "wrong" if way[0] else "right"}]
        return submit("find", found if "known: []" in t.said else [])
    assert sorted(play("search.py", brain, ".", "bugs").splitlines()) == ["a.py:1  both see this", "a.py:2  right"]
    assert sum(a.kind == "Finder" for a in teem.look().agents) == 6 and sum(a.kind == "Skeptic" for a in teem.look().agents) == 9


def test_pool(play):
    def brain(t):
        if not t.all_results:
            (t.folder / "bad.py").write_text("f = lambda n: 1")
            (t.folder / "good.py").write_text("f = lambda n: 224737")
        if t.name == "solver-4" and t.all_results:
            return asyncio.sleep(60, "")  # until the time is over
        return one_by_one(t, Call("pool_add", {"code": "bad.py"}), Call("pool_add", {"code": "good.py"}), Call("pool_best"),
                          submit("improve", "\n".join(t.all_results)))
    assert play("pool.py", brain, "0.05").endswith("f = lambda n: 224737")
    said = rows(teem.look().folder, "select result from calls where agent='solver-1'")[0]["result"]
    assert "wrong answer" in said and "in/" in said


def test_team(play, tmp_path):
    git = ["git", "-C", tmp_path / "app", "-c", "user.name=a", "-c", "user.email=a@example.invalid"]
    subprocess.run(["git", "init", "-q", tmp_path / "app"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)

    def brain(t):
        if t.name == "planner-1":
            if len(t.all_results) == 1 and "done. The result" not in t.heard or len(t.all_results) == 3 and t.heard.count("done. The result") < 2:
                return "I wait."
            about = {"goal": "There is a file.", "stop": "When it has landed."}
            seen = [f.name for f in (t.folder / "app").glob("*.txt")]
            return one_by_one(t, Call("team_hire", {"kind": "worker", "name": "one", "role": "You write.", "boundary": "Other files.", **about}),
                              Call("repo_submit", {"message": "read"}), Call("team_assign", {"who": "worker-1", "name": "two", **about}), submit("plan", " ".join(seen)))
        part = re.findall("^name: (.*)", t.heard, re.MULTILINE)[-1]
        (t.folder / "app" / f"{part}.txt").write_text("x")
        return [Call("repo_submit", {"message": part}), submit("build", "built"), "ok"][len(t.results)]
    assert play("team.py", brain, "app", "a goal", "test -f one.txt") == "one.txt"
    assert {"one.txt", "two.txt"} == {*subprocess.check_output([*git, "ls-tree", "--name-only", "teem"], text=True).split()}
    assert sorted(a.name for a in teem.look().agents) == ["planner-1", "worker-1"]


def test_script(play):
    code = "a = Worker()\nfirst = await a.do('first')\nrest = await gather(a.do('second'), Worker().do('third'))\nreturn [first, *rest]"

    def brain(t):
        if t.name.startswith("worker"):
            return "ok" if t.results else submit("do", re.findall("what: (.*)", t.said)[-1].upper())
        if len(t.all_results) == 2 and "is over" not in t.heard:
            return "I wait."
        return one_by_one(t, Call("scripts_run", {"code": "return ("}), Call("scripts_run", {"code": code}),
                          submit("reach", "\n".join([t.said, *t.all_results])))
    said = play("script.py", brain, "a goal")
    assert "['FIRST', 'SECOND', 'THIRD']" in said and "never closed" in said and len(teem.look().agents) == 3


def test_ask(play, monkeypatch):
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if "wish: shorter" in t.said:
            os.write(here, b"\n")
            return submit("revise", "Come!")
        if "on the 5th" in t.said:
            os.write(here, b"shorter\n")
            return submit("draft", f"Dear all, {t.said}")
        if t.results:
            return "I wait."
        asyncio.get_running_loop().call_later(.3, h.human, "writer-1", "on the 5th")
        return Call("ask", {"question": "When?"})
    there, here = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(there))
    said = play("ask.py", brain, "the party")
    assert "Dear all, on the 5th" in said and said.endswith("Come!") and said.count("What should be different?") == 2


def test_board(play):
    def brain(t):
        if n := len(t.all_results):
            return "ok" if "Accepted" in t.all_results[n - 1] else submit("discuss", "No.") if "says no" in t.heard or "notes on the board" in t.heard else "I wait."
        return Call("board_post", {"text": f"{t.name} says no", "to": ["all"]})
    assert play("board.py", brain, "Shall we?") == "No."


def test_what_the_board_shows(tmp_path):
    class Writer(Agent):
        harness = h
        uses = [Board]

        @task
        async def write(self) -> str:
            "Write."
    h.plays(lambda t: one_by_one(t, Call("board_post", {"text": "Who knows about ice?\nI need it."}), Call("board_post", {"text": "It melts.", "reply_to": 1}),
                                 Call("board_search", {"text": "ICE"}), Call("board_read", {"number": 1}), Call("board_read", {"number": 7}),
                                 submit("write", json.dumps(t.all_results))))

    async def flow():
        with scope(Board()):
            return await Writer().write()
    _, _, found, whole, none = json.loads(go(flow(), tmp_path))
    assert "writer-1: Who knows about ice?" in found and "I need it" not in found
    assert json.loads(whole)["replies"][0]["text"] == "It melts." and "there is no note 7" in none


# the hunt


def hunter(t):
    if t.has("submit_scout"):
        return one_by_one(t, submit("scout", ["a", "b", "c"]))
    if t.has("submit_report"):
        results = re.findall(r'"result": "(\w+)"', "".join(t.all_results))
        return one_by_one(t, Call("leads_show"), submit("report", " ".join(sorted(results))))
    lead = re.search("lead: (.*)", t.heard)[1]
    more = [Call("leads_add", {"what": "d"}), Call("compute_run", {"command": "echo 6 x 7 = $((6 * 7))"})] if lead == "a" else []
    if len(t.all_results) == 2 == len(more) and "is over" not in t.heard:
        return "I wait."
    return one_by_one(t, *more, submit("follow", f"{lead}42" if "= 42" in t.heard else lead))


def test_hunt(play):
    assert play("hunt.py", hunter, "a goal") == "a42 b c d"


def test_a_hunt_goes_on_after_its_program_was_changed(tmp_path, monkeypatch):
    import hunt
    monkeypatch.setattr(Agent, "harness", h)
    busy = [1]

    class Cut(BaseException):
        pass

    async def brain(t):
        if t.has("submit_follow") and busy and "lead: a" not in t.heard:
            await asyncio.sleep(60)
        return hunter(t)

    async def flow():
        t = asyncio.create_task(hunt.main("a goal", hunters=2))
        if busy:
            await until(lambda: len(rows(tmp_path, "select 1 from calls where task='Hunter.follow' and state='open'")) == 2)
            raise Cut
        return await t
    h.plays(brain)
    with pytest.raises(Cut):
        go(flow(), tmp_path)
    busy.clear()

    class Hunter(hunt.Hunter):
        @task
        async def follow(self, goal: str, lead: str) -> str:
            """Follow this lead, better."""
    monkeypatch.setattr(hunt, "Hunter", Hunter)
    assert go(flow(), tmp_path) == "a42 b c d"
    settled(tmp_path)


# computations


class Counter(Agent):
    harness = h
    uses = [Compute]

    @task
    async def count(self, how: str) -> str:
        "Count."


def counts(t):
    commands = re.search(r"how:\s+(.*)", t.heard)[1].split(" ;; ")
    said = "\n".join([t.heard, *t.all_results])  # after a kill it is told what went through
    made = len({*re.findall(r"This is computation \d+", said)}) + said.count("Done.")
    if "Accepted" in said:
        return "ok"
    if made < len(commands):
        return Call("compute_run", {"command": commands[made], "minutes": 1}) if commands[made] != "stop" else Call("compute_stop", {"number": 1})
    if t.heard.count("is over") < len(commands) - 2 * commands.count("stop"):
        return "I wait."
    return submit("count", "\n".join(t.users[1:]))


async def counted(*commands, **settings):
    with scope(Compute(**settings)):
        return await Counter().count(" ;; ".join(commands))


def test_one_after_the_other_and_one_on_each_gpu(tmp_path):
    h.plays(counts)
    look = "echo $CUDA_VISIBLE_DEVICES >> ../../seen && mkdir ../../on-$CUDA_VISIBLE_DEVICES && sleep 1.2 && rmdir ../../on-$CUDA_VISIBLE_DEVICES"
    said = go(counted(look, look, look, gpus=[3, 5]), tmp_path)
    assert said.count("Exit code: 0") == 3 and {*(tmp_path / "seen").read_text().split()} == {"3", "5"}


def test_a_computation_is_stopped_with_all_it_has_started(tmp_path):
    h.plays(counts)
    said = go(counted("sleep 77 & sleep 78", "stop", "echo free"), tmp_path)
    assert "Computation 2 is over. Exit code: 0\nfree" in said and "Computation 1" not in said
    assert not subprocess.run(["pgrep", "-f", "sleep 7[78]"], check=False, capture_output=True, text=True).stdout


def test_a_computation_goes_on_when_the_program_is_killed(tmp_path):
    program = tmp_path / "program.py"
    program.write_text(f"""
import sys
sys.path[:0] = {[str(Path(__file__).parent), str(EXAMPLES), str(EXAMPLES.parent)]!r}
import pretend, test_examples as t
t.h.plays(t.counts)
print(pretend.go(t.counted("echo begin >> ../../log; sleep 3; echo end >> ../../log; echo 42", "echo 43"), {str(tmp_path / "run")!r}))
""")
    first = subprocess.Popen([sys.executable, program], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    end = time.monotonic() + 20
    while not (tmp_path / "run" / "log").exists() and time.monotonic() < end:
        time.sleep(.05)
    first.send_signal(signal.SIGKILL)
    first.wait()
    second = subprocess.run([sys.executable, program], check=False, capture_output=True, text=True, timeout=40)
    assert second.stdout.count("Exit code: 0") == 2 and "42" in second.stdout, second.stderr
    assert (tmp_path / "run" / "log").read_text() == "begin\nend\n"
    assert seen(tmp_path / "run")
