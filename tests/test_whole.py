"Whole runs with the real OpenCode; only the model is a pretend one. Set TEEM_OPENCODE to the binary."
import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import aiohttp
import psutil
import pytest
from fake import Call, FakeModel

from teem import OpenCode

pytestmark = pytest.mark.skipif(not shutil.which(os.environ.get("TEEM_OPENCODE") or "opencode"), reason="no OpenCode here")


class World:
    "The pretend model in a thread of its own, and the program beside it."

    def __init__(self, folder: Path):
        self.folder, self.run, self.hold, self.env = folder, folder / "run", threading.Event(), {}
        self.programs = []
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.model = FakeModel(self.brain)
        self.do(self.model.__aenter__())

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(30)

    def start(self, flow: str) -> subprocess.Popen:
        config = json.dumps({"model": "fake/m", "providers": self.model.providers})
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "WHOLE_CONFIG": config, **self.env}
        self.programs.append(subprocess.Popen([sys.executable, Path(__file__).with_name("whole.py"), flow, self.run], env=env, cwd=self.folder,
                                              stdout=subprocess.PIPE, stderr=(self.folder / "err").open("a"), text=True))
        return self.programs[-1]

    def alive(self) -> list[psutil.Process]:
        "What runs in the folder of the run."
        found = []
        for p in psutil.process_iter():
            with contextlib.suppress(psutil.Error, OSError):
                if Path(p.cwd()).is_relative_to(self.run):
                    found.append(p)
        return found

    def result(self, p: subprocess.Popen):
        out = p.communicate(timeout=60)[0]
        assert p.returncode == 0, (self.folder / "err").read_text()[-3000:]
        return json.loads(out.split("RESULT ")[1])

    def rows(self, sql: str) -> list[tuple]:
        db = sqlite3.connect(f"file:{self.run / 'run.db'}?mode=ro", uri=True)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def until(self, true, limit=60):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            try:
                if x := true():
                    return x
            except sqlite3.OperationalError:
                pass
            time.sleep(.05)
        raise TimeoutError((self.folder / "err").read_text()[-3000:])

    async def brain(self, t):
        everything = "\n".join(t.users)
        answers = [r for r in t.all_results]
        if answers and answers[-1].startswith("Accepted"):
            return "Bye."
        if "Pay the bill" in everything:
            return self.pay(t, everything)
        if "Sum up the parts" in everything:
            return Call("submit_sum_up", {"result": " + ".join(re.findall(r"built \w+", everything))})
        if "Build one part" in everything:
            if "part: emoji" in everything:
                return Call("submit_build", {"result": "half an emoji \ud83d"})
            if "part: long" in everything and "summary" in t.said:
                return "## Objective\n- work"
            if "part: long" in everything and "word for word" not in everything:
                return Call("shell", {"command": "seq 1 3000", "description": "count"})
            part = re.search(r"part: (\w+)", everything)[1]
            if part == "slow" and not self.hold.is_set():
                while not self.hold.is_set():
                    await asyncio.sleep(.02)
            return Call("submit_build", {"result": f"built {part}" + (" with a window" if "window" in everything else "") + (" NEEDLE" if "NEEDLE" in everything else "")})
        if "Split the goal" in everything:
            return self.plan(t, everything)
        if "Build this wall" in everything:
            return Call("submit_wall", {"result": "built " + re.search(r"name: wall (\w+)", everything)[1] + (", knows stone" if "You know stone." in t.system + everything else "")})
        if "words.txt" in everything:
            return self.code(re.search(r"word: (\w+)", everything)[1], answers)
        return "What?"

    def pay(self, t, everything):
        self.seen = t
        if told := re.findall(r"Your call of (\w+) with (.*) went through, do not repeat it. It returned:\n(\{[^}]*\})", everything):
            return Call("submit_settle", {"result": f"{told[0][:2]} {json.loads(told[0][2])}"})
        return Call("execute", {"code": """const {left} = await tools.teem_shared.ledger_pay({amount: 7})
                                           if (left === 93) await tools.teem_shared.ledger_bank({})"""})

    def plan(self, t, everything):
        def hire(kind, name):
            return Call("team_hire", {"kind": kind, "name": name, "role": "You know stone.", "boundary": "The roof.", "goal": "It stands.", "stop": "When it does."})
        name = re.search(r"name: (\w+)", everything)[1]
        if not t.all_results:
            return [hire("planner", "left"), hire("planner", "right")] if name == "top" else hire("mason", f"wall {name}")
        told = re.findall(r"^\S+-\d+, [\w ]+: done. The result:\s+(.*)", everything, re.MULTILINE)
        if len(told) == (2 if name == "top" else 1):
            return Call("submit_plan", {"result": " / ".join(told)})
        return "I wait."

    def code(self, word, answers):
        script = f"cd app && (grep -q '<<<<<<<' words.txt && grep -v '[<=>][<=>][<=>]' words.txt > t && mv t words.txt || echo {word} >> words.txt); cat words.txt"
        if answers and answers[-1].startswith("Landed"):
            return Call("submit_code", {"result": word})
        if len(answers) % 2 == 0:
            return Call("shell", {"command": script, "description": "write"})
        return Call("repo_submit", {"message": f"add {word}"})


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    for p in w.programs:
        p.kill()  # one that hangs would go on for ever
    w.do(w.model.__aexit__())
    w.loop.call_soon_threadsafe(w.loop.stop)


def test_two_at_the_same_time_and_a_third_sums_up(world):
    assert world.result(world.start("three")) == "built roof + built door"
    said = len(world.model.turns)
    assert world.result(world.start("three")) == "built roof + built door"
    assert len(world.model.turns) == said, "the second run asks no model"
    assert world.rows("select uses from calls where task='Writer.sum_up'") == [("[1, 2]",)]


def test_after_a_kill_it_goes_on_in_the_same_conversation(world):
    p = world.start("one")
    world.until(lambda: world.model.open)
    p.send_signal(signal.SIGKILL)
    p.wait()
    world.hold.set()
    assert world.result(world.start("one")) == "built slow"
    last = world.model.turns[-1].users
    assert "Build one part" in last[0] and "interrupted" in last[1]
    assert world.rows("select count(*) from agents") == [(1,)]


def test_ctrl_c_twice_leaves_nothing_behind(world):
    p = world.start("one")
    world.until(lambda: world.model.open)
    server = next(x for x in world.alive() if "serve" in x.cmdline())
    p.send_signal(signal.SIGINT)
    world.until(lambda: world.rows("select count(*) from agents") and "serve" in server.cmdline())
    server.suspend()  # it does not end by itself
    time.sleep(1)
    p.send_signal(signal.SIGINT)
    assert p.wait(30) != 0 and not world.alive()
    world.hold.set()
    assert world.result(world.start("one")) == "built slow"


def test_a_human_walks_in_interrupts_and_talks(world):
    p = world.start("one")
    world.until(lambda: world.model.open)
    session = world.rows("select session from agents")[0][0]
    command, env = OpenCode().door(world.run / "home" / "opencode", session, True)
    url = command[command.index("--server") + 1]

    async def human(path, **body):
        auth = {"Authorization": aiohttp.encode_basic_auth("opencode", env["OPENCODE_PASSWORD"])}
        async with aiohttp.ClientSession(headers=auth) as http, http.post(f"{url}/api/session/{session}/{path}", json=body) as r:
            assert r.ok, await r.text()

    world.do(human("interrupt"))
    world.until(lambda: world.rows("select state from agents") == [("held",)])
    time.sleep(1)
    assert p.poll() is None and world.rows("select state from calls") == [("open",)]
    world.hold.set()
    world.do(human("prompt", text="Add a window."))
    assert world.result(p) == "built slow with a window"
    assert world.rows("select json_extract(data, '$.text') from events where kind='human'") == [("Add a window.",)]


def test_shared_objects_are_used_from_a_script_and_what_it_has_done_is_known_after_a_kill(world):
    p = world.start("script")
    world.until(lambda: world.rows("select 1 from events where kind='tool'"))
    assert {n for n in world.seen.tools if "teem" in n} == {"teem_submit_settle", "teem_give_up", "teem_wait"}
    assert "- ledger_pay(amount): Pay it. Nobody gives it back.\n" in world.seen.system and "Every payment is in here." in world.seen.system
    p.kill()
    p.communicate()
    assert world.result(world.start("script")) == """('ledger_pay', '{"amount": 7}') {'payments': 1, 'left': 93}"""


def test_planners_hire_planners(world):
    result = world.result(world.start("deep"))
    assert sorted(result.split(" / ")) == ["built left, knows stone", "built right, knows stone"]
    assert world.rows("select count(*) from agents") == [(5,)]


def test_half_an_emoji_and_a_conversation_that_is_too_long(world):
    first, second = world.result(world.start("odd"))
    assert first.startswith("half an emoji ") and second == "built long NEEDLE"
    assert world.rows("select count(*) from events where kind='shortened'") == [(1,)]


def test_two_change_the_same_file(world):
    app = world.folder / "app"
    subprocess.run(["sh", "-c", """git init -q -b main "$0" && cd "$0" && echo first > words.txt && git add . &&
                                git -c user.name=a -c user.email=a@b commit -qm first""", str(app)], check=True)
    world.env["WHOLE_REPO"] = str(app)
    assert world.result(world.start("conflict")) == ["left", "right"]
    words = subprocess.run(["git", "show", "teem:words.txt"], cwd=app, capture_output=True, text=True, check=True).stdout.split()
    assert sorted(words) == ["first", "left", "right"]
    assert world.rows("select count(*) from events where kind='refused' and data like '%Conflict with%'")[0][0] >= 1
    assert (app / "words.txt").read_text() == "first\n", "the files of the user are not touched"
