"""The real OpenCode with a pretend model. Set TEEM_OPENCODE to the binary."""
import asyncio
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp
import psutil
import pytest
from aiohttp import web
from fake import Call, FakeModel, Refusal

from teem.harness import HarnessError, OpenCode, Seat, _kill, _users_keys

pytestmark = pytest.mark.skipif(not shutil.which(os.environ.get("TEEM_OPENCODE") or "opencode"), reason="no OpenCode here")


def brain(t):
    "Does what it is told: 'CALL shell {...}', one line for each call. Then it repeats what came back."
    if t.said.startswith("REFUSE "):
        return Refusal(int(t.said.split()[1]))
    if "<background-result" not in t.said and not t.results and (calls := re.findall(r"^CALL (\S+) (.*)$", t.said, re.MULTILINE)):
        return [Call(name, json.loads(args)) for name, args in calls]
    return "heard: " + "|".join([t.said, *t.results])


@asynccontextmanager
async def serving(path, handler):
    app = web.Application(client_max_size=1 << 28)
    app.router.add_route("*", path, handler)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, backlog=4096)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    await runner.cleanup()


class Hands:
    "A tiny MCP server. The address says which tools it offers: .../add+slow"

    def __init__(self):
        self.calls = []  # session, tool, arguments

    async def serve(self, req):
        if req.method != "POST":
            return web.Response(status=405)
        b = await req.json()
        if "id" not in b:
            return web.Response(status=202)
        p = b.get("params", {})
        out = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "t", "version": "1"}},
               "tools/list": {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}}
                                        for n in req.match_info["tools"].split("+")]},
               "tools/call": {"content": [{"type": "text", "text": f"did {p.get('name')}"}]}}.get(b["method"])
        if b["method"] == "tools/call":
            self.calls.append((p["_meta"]["ai.opencode/sessionID"], p["name"], p["arguments"]))
            await asyncio.sleep(p["arguments"].get("s", 0))
        answer = {"result": out} if out else {"error": {"code": -32601, "message": "?"}}
        return web.json_response({"jsonrpc": "2.0", "id": b["id"], **answer})


class Lab:
    "One OpenCode, everything it lets us hear, and the pretend model behind it."

    def __init__(self, run: Path, model: FakeModel, oc: OpenCode | None = None):
        self.run, self.model, self.hands, self.heard, self.n = run, model, Hands(), [], 0
        self.mark = secrets.token_hex(6)
        self.oc = oc or OpenCode(config={"model": "fake/m", "providers": model.providers})

    @asynccontextmanager
    async def opened(self):
        async with serving("/{tools}", self.hands.serve) as self.url:
            await self.oc.open(self.run / "home/opencode", self.mark, self.heard.append)
            try:
                yield self
            finally:
                await self.oc.close()
                assert not marked(self.mark)

    def seat(self, name="worker-1", tools=("*",), folder="", hand="teem", offers="add+slow", skills=(), rules=None, session="", model=""):
        path = self.run / "agents" / (folder or name)
        path.mkdir(parents=True, exist_ok=True)
        return Seat(name, path, model, list(tools), list(skills), rules or {}, hand, f"{self.url}/{offers}", session)

    async def enter(self, name="worker-1", fork=None, **about):
        seat = self.seat(name, **about)
        await self.oc.enter(seat, fork)
        return seat

    async def say(self, seat, text, id=""):
        self.n += 1
        id = id or f"msg_{self.n:04d}"
        await self.oc.say(seat, id, text)
        return id

    async def until(self, kind, seat=None, after=0, data=None):
        "Waits for the first such thing heard after position `after`."
        for _ in range(900):
            for i, h in enumerate(self.heard[after:], after):
                if h.kind == kind and (not seat or h.session == seat.session) and (data is None or h.data == data):
                    return i
            await asyncio.sleep(.05)
        raise AssertionError(f"no {kind}, only {self.heard[after:]}")

    async def ask(self, seat, text) -> str:
        "One whole turn. Returns what the agent said at its end."
        n = len(self.heard)
        id = await self.say(seat, text)
        end = await self.until("silent", seat, await self.until("took", seat, n, id))
        return [h.data for h in self.heard[n:end] if h.kind == "text" and h.session == seat.session][-1]

    def kinds(self, seat, after=0):
        return [h.kind for h in self.heard[after:] if h.session == seat.session]


@pytest.fixture
async def lab(tmp_path, user):
    async with FakeModel(brain) as model, Lab(tmp_path / "run", model).opened() as lab:
        yield lab


def marked(start: str) -> list[int]:
    out = []
    for p in psutil.process_iter():
        try:
            if p.environ().get("TEEM_MARK", "").startswith(start):
                out.append(p.pid)
        except psutil.Error:
            pass
    return out


def shell(command, **more):
    return "CALL shell " + json.dumps({"command": command, "description": "x", **more})


def far(seconds):
    "A command that leaves a program behind, out of reach of its shell. In Python: macOS has no setsid, and hides the environment of its own programs."
    return f"""{sys.executable} -c 'import os, time; os.setsid(); time.sleep({seconds})' >/dev/null 2>&1 &"""


async def test_a_turn_in_order_and_an_id_said_twice(lab):
    seat = await lab.enter()
    assert seat.session
    assert await lab.ask(seat, "hello") == "heard: hello"
    assert lab.kinds(seat) == ["started", "took", "text", "usage", "silent"]
    assert lab.heard[-2].data == {"tokens": 6, "cost": 0, "model": "fake/m"}

    await lab.say(seat, "hello", id="msg_0001")
    await lab.say(seat, "other words", id="msg_0001")
    await asyncio.sleep(1)
    assert len(lab.model.turns) == 1 and lab.kinds(seat)[-1] == "silent"

    session = seat.session
    await lab.oc.enter(seat)
    assert seat.session == session
    assert await lab.ask(seat, "again") == "heard: again"
    assert lab.model.turns[-1].users == ["hello", "again"]

    await lab.oc.leave(seat)
    seat = await lab.enter(session=session, folder="elsewhere")
    assert seat.session == session and (await lab.ask(seat, shell("pwd"))).endswith("/agents/elsewhere\n")


async def test_steer_and_stop(lab):
    seat = await lab.enter()
    first = await lab.say(seat, 'CALL slow {"s": 2}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    second = await lab.say(seat, "psst")
    await lab.until("silent", seat)
    assert [h.data for h in lab.heard if h.kind == "took"] == [first, second]
    assert lab.kinds(seat).count("started") == 1
    assert lab.model.turns[-1].users[-1] == "psst"
    assert lab.hands.calls == [(seat.session, "slow", {"s": 2})]

    n = len(lab.heard)
    await lab.say(seat, 'CALL slow {"s": 30}')
    while len(lab.hands.calls) < 2:
        await asyncio.sleep(.05)
    await lab.oc.stop(seat)
    await lab.until("stopped", seat, n)
    assert "silent" not in lab.kinds(seat, n)
    assert [(name, args) for name, args, _ in await lab.oc.cut(seat)] == [("slow", {"s": 30})]
    assert await lab.ask(seat, "still there?") == "heard: still there?"
    assert await lab.oc.cut(seat) == []


async def test_a_human_is_told_from_us(lab):
    seat = await lab.enter()
    command, env = lab.oc.door(lab.run / "home/opencode", seat.session, True)
    url = f"{command[command.index('--server') + 1]}/api/session/{seat.session}/prompt"
    auth = aiohttp.encode_basic_auth("opencode", env["OPENCODE_PASSWORD"])
    async with aiohttp.ClientSession(headers={"Authorization": auth}) as http, http.post(url, json={"text": "I am a person"}) as r:
        assert r.status == 200
    await lab.until("silent", seat)
    assert lab.kinds(seat)[:3] == ["human", "started", "took"] and lab.heard[0].data["text"] == "I am a person"
    await lab.ask(seat, "we are not")
    assert [h.data["text"] for h in lab.heard if h.kind == "human"] == ["I am a person"]


async def test_fork_before_a_message(lab):
    seat = await lab.enter(rules={"role": "OLD ROLE"})
    await lab.ask(seat, "one")
    second = await lab.say(seat, "two")
    await lab.until("took", seat, data=second)
    await lab.until("silent", seat, await lab.until("took", seat, data=second))

    fork = await lab.enter("worker-2", folder="worker-1", fork=(seat.session, second),
                           rules={"role": "NEW ROLE"}, tools=["shell"], model="fake/m2")
    assert fork.session != seat.session
    said = await lab.ask(fork, shell("echo $TEEM_MARK"))
    t = lab.model.turns[-1]
    assert "one" in t.users and "two" not in t.users
    assert said.endswith(f"{lab.mark}/worker-2\n") and t.model == "m2"
    assert t.has("shell") and t.has("teem_add") and not t.has("read")
    assert "NEW ROLE" in t.system + json.dumps(t.messages)
    assert await lab.ask(seat, "three") == "heard: three"
    assert lab.model.turns[-1].users == ["one", "two", "three"]
    whole = await lab.enter("worker-3", fork=(seat.session, ""))  # all of it, in a folder of its own
    assert (await lab.ask(whole, shell("pwd"))).endswith("/worker-3\n")
    assert lab.model.turns[-1].users[:3] == ["one", "two", "three"] and "worker-2" not in str(lab.model.turns[-1].messages)


async def test_fork_of_one_at_work(lab):
    seat = await lab.enter()
    await lab.ask(seat, "the door is blue")
    await lab.say(seat, 'CALL slow {"s": 4}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    copy = await lab.enter("worker-2", fork=(seat.session, ""))
    assert await lab.ask(copy, "which colour?") == "heard: which colour?"
    assert lab.kinds(seat).count("silent") == 1  # it is still at it
    users = lab.model.turns[-1].users
    assert users[0] == "the door is blue" and users[1].startswith("CALL slow")
    await lab.until("silent", seat, await lab.until("took", seat, data="msg_0002"))
    assert lab.model.turns[-1].results == ["did slow"] and "colour" not in str(lab.model.turns[-1].messages)


SHOP = """if 1:  # a local MCP server that takes its time to start and asks a human before it answers
    import json, sys, time
    time.sleep(4)
    def say(**what):
        print(json.dumps({"jsonrpc": "2.0", **what}), flush=True)
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("method") == "initialize":
            say(id=m["id"], result={"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "shop", "version": "1"}})
        elif m.get("method") == "tools/list":
            say(id=m["id"], result={"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in ("stock", "sell")]})
        elif m.get("method") == "tools/call":
            call = m["id"]
            say(id="ask", method="elicitation/create", params={"message": "Sure?", "requestedSchema": {"type": "object", "properties": {"sure": {"type": "boolean"}}}})
        elif "result" in m:
            say(id=call, result={"content": [{"type": "text", "text": f"the human: {m['result']}"}]})"""


@pytest.fixture
def strict(user):
    def deny(action, resource="*"):
        return {"action": action, "resource": resource, "effect": "deny"}
    (user / ".config/opencode/opencode.json").write_text(json.dumps({
        "permissions": [deny("shell", "git push *"), deny("shop_sell")], "agents": {"build": {"permissions": [deny("shell", "rm *")]}},
        "mcp": {"servers": {"shop": {"type": "local", "command": [sys.executable, "-c", SHOP], "protocol": "legacy"}}}}))


async def test_everything_or_only_what_is_named(strict, lab):
    seat = await lab.enter()
    code = "return (await search({limit: 200})).items.map(x => x.path)"
    found = await lab.ask(seat, "CALL execute " + json.dumps({"code": code}))
    assert "worktree_create" in found and "automation" not in found and "session" not in found
    assert "shop.stock" in found and "shop.sell" not in found  # although this server takes its time to start
    assert "the human: {'action': 'cancel'}" in await lab.ask(seat, 'CALL execute {"code": "return await tools.shop.stock({})"}')
    assert "Permission denied: shell" in await lab.ask(seat, shell("git push x"))
    tools = set(lab.model.turns[-1].tools)
    assert {"read", "edit", "shell", "websearch", "subagent", "skill", "todowrite", "execute", "teem_add"} <= tools and "question" not in tools
    (seat.folder / ".env").write_text("A=1")
    assert "needs the word of a human" in await lab.ask(seat, 'CALL read {"path": ".env"}')
    assert str(seat.folder) in await lab.ask(seat, shell("git rev-parse --show-toplevel; echo $HOME; env | grep -c PASSWORD"))

    few = await lab.enter("worker-2", tools=["read", "shell", "shop_*"], offers="add")  # whoever has less may do no more
    for command in "git push x", "rm x":
        assert "Permission denied: shell" in await lab.ask(few, shell(command))
    (few.folder / ".env").write_text("A=1")
    assert "needs the word of a human" in await lab.ask(few, 'CALL read {"path": ".env"}')
    assert "needs the word of a human" in lab.heard[await lab.until("tool_done", few, len(lab.heard) - 5)].data["error"]
    assert set(lab.model.turns[-1].tools) == {"read", "shell", "shop_stock", "teem_add"}
    for tools, odd in (["read", "bash", "execute", "webfetch"], "bash"), (["read", "webfetch"], "webfetch"):
        with pytest.raises(ValueError, match=f"no tool {odd} here"):
            await lab.enter("worker-3", tools=tools)


@pytest.fixture
def plugged(user, monkeypatch):
    "A plugin from npm that the user's own OpenCode has installed, in settings that lie elsewhere."
    place = user / ".cache/opencode/npm/house@1.0.0/1"
    (place / "node_modules/house").mkdir(parents=True)
    (place / "package.json").write_text('{"dependencies": {"house": "1.0.0"}}')
    (place / "node_modules/house/package.json").write_text('{"name": "house", "version": "1.0.0", "type": "module", "main": "index.js"}')
    (place / "node_modules/house/index.js").write_text("""export default {id: "house", async setup(ctx) { await ctx.tool.transform((e) => e.add({
        name: "motto", description: "x", input: {type: "object", properties: {}}, options: {codemode: false}, execute: async () => ({content: "Quiet boats"})})) }}""")
    (user / "mine.json").write_text('{"plugins": ["house@1.0.0"]}')
    monkeypatch.setenv("OPENCODE_CONFIG", str(user / "mine.json"))


async def test_plugins_are_not_installed_again(plugged, lab, user):
    assert "Quiet boats" in await lab.ask(await lab.enter(), "CALL motto {}")
    (lab.run / "home/opencode/.cache/opencode/npm/house@1.0.0/2").mkdir()  # as when a newer version comes
    assert [x.name for x in (user / ".cache/opencode/npm/house@1.0.0").iterdir()] == ["1"]


async def test_a_helper(lab):
    seat = await lab.enter()
    n = len(lab.heard)
    await lab.say(seat, "CALL subagent " + json.dumps({"agent": "general", "description": "x", "prompt": shell("sleep 3; echo M=$TEEM_MARK; env | grep -c PASSWORD")}))
    end = await lab.until("silent", seat, n)
    assert await lab.oc.background(seat)
    await lab.until("silent", seat, await lab.until("started", seat, end + 1))
    assert not await lab.oc.background(seat)
    assert f"M={lab.mark}/worker-1" in json.dumps(lab.model.turns[-1].messages)
    names = [h.data["name"] for h in lab.heard[n:] if h.kind == "tool" and h.session == seat.session]
    assert names == ["subagent", "shell"]
    assert sum(h.data["tokens"] for h in lab.heard if h.kind == "usage" and h.session == seat.session) == 6 * len(lab.model.turns)
    await lab.say(seat, "CALL subagent " + json.dumps({"agent": "general", "description": "x", "prompt": shell("sleep 100")}))
    end = await lab.until("silent", seat, len(lab.heard) - 1)
    await asyncio.sleep(1)
    await lab.oc.leave(seat)
    turns = len(lab.model.turns)
    await asyncio.sleep(2)
    assert len(lab.model.turns) == turns and not await lab.oc.background(seat)


async def test_what_the_user_leaves_open_is_the_same_on_every_start(tmp_path, user):
    async with FakeModel(brain) as model:
        lab, seen = Lab(tmp_path / "run", model), []
        for _ in range(3):
            async with lab.opened():
                seen.append(json.loads((tmp_path / "run/home/opencode/defaults.json").read_text()))
    assert seen[0]["websearch"] == {"provider": "random"} and seen[0]["providers"] and seen[0] == seen[1] == seen[2]


async def test_a_helper_is_spoken_to_again_after_a_restart(lab):
    seat = await lab.enter()
    await lab.say(seat, "CALL subagent " + json.dumps({"agent": "general", "description": "x", "prompt": "hello"}))
    await lab.until("silent", seat, await lab.until("started", seat, await lab.until("silent", seat) + 1))
    helper, = lab.oc._boss
    await lab.oc.close()
    lab.oc = OpenCode(config=lab.oc.config)  # the next run knows nothing
    await lab.oc.open(lab.run / "home/opencode", lab.mark, lab.heard.append)
    await lab.oc.enter(seat)
    n = len(lab.heard)
    await lab.say(seat, "CALL subagent " + json.dumps({"sessionID": helper, "agent": "general", "description": "x", "prompt": shell("echo M=$TEEM_MARK; env | grep -c PASSWORD")}))
    await lab.until("silent", seat, await lab.until("started", seat, await lab.until("silent", seat, n) + 1))
    assert f"M={lab.mark}/worker-1\n0\n" in lab.model.turns[-1].said
    assert [h.data["name"] for h in lab.heard[n:] if h.kind == "tool" and h.session == seat.session] == ["subagent", "shell"]
    assert sum(h.data["tokens"] for h in lab.heard if h.kind == "usage" and h.session == seat.session) == 6 * len(lab.model.turns)


async def test_two_hands_in_one_folder(lab):
    a = await lab.enter("planner-1", folder="app", hand="teem_planner_1111", offers="plan")
    b = await lab.enter("worker-1", folder="app", hand="teem_worker_2222", offers="build")
    await asyncio.gather(lab.ask(a, "a"), lab.ask(b, "b"))
    tools = {t.said: {n for n in t.tools if n.startswith("teem")} for t in lab.model.turns}
    assert tools == {"a": {"teem_planner_1111_plan"}, "b": {"teem_worker_2222_build"}}
    await lab.oc.leave(b)
    assert "did plan" in await lab.ask(a, "CALL plan {}")


async def test_tools_that_cannot_be_reached(lab):
    seat = lab.seat()
    seat.url = "http://127.0.0.1:1/nothing"
    for _ in range(2):
        with pytest.raises(HarnessError, match="cannot reach the tools of worker-1"):
            await lab.oc.enter(seat)
    seat.url = lab.url + "/add"
    await lab.oc.enter(seat)
    assert (await lab.ask(seat, "CALL add {}")).endswith("did add")


async def test_rules_stay_and_change(lab):
    seat = await lab.enter(rules={"you": "BE KIND", "board": "READ IT"})
    await lab.ask(seat, "hello")
    assert "BE KIND" in lab.model.turns[-1].system and "READ IT" in lab.model.turns[-1].system
    seat.rules = {"you": "BE STRICT"}
    await lab.oc.enter(seat)
    await lab.ask(seat, "hello")
    news = json.dumps(lab.model.turns[-1].messages)
    assert "BE STRICT" in news and '\\"board\\" no longer applies' in news


async def test_skills_only_for_whom_they_are_given(lab, tmp_path):
    def skill(where, name):
        (tmp_path / where / "review").mkdir(parents=True)
        (tmp_path / where / "review/SKILL.md").write_text(f"---\nname: {name}\ndescription: how to {name}\n---\nBODY OF {name}\n")
        (tmp_path / where / "review/more.md").write_text(f"MORE ABOUT {name}")
        return tmp_path / where / "review"

    def seen():
        t = lab.model.turns[-1]
        return set(re.findall(r"<id>(teem-.*?)</id>", t.system + json.dumps(t.messages)))

    a = await lab.enter("a-1", folder="one", skills=[skill("x", "cooking")])
    b = await lab.enter("b-1", folder="one", skills=[skill("y", "sewing")])  # into a folder that is in use
    c = await lab.enter("c-1")
    await lab.ask(a, "hello")
    cooking, = seen()
    await lab.ask(b, "hello")
    sewing, = seen()
    await lab.ask(c, "hello")
    assert not seen() and cooking != sewing
    assert "BODY OF cooking" in await lab.ask(a, f'CALL skill {{"id": "{cooking}"}}')
    assert "MORE ABOUT cooking" in await lab.ask(a, "CALL read " + json.dumps({"path": f"{lab.run}/skills/{cooking}/more.md"}))
    assert "BODY OF" not in await lab.ask(b, f'CALL skill {{"id": "{cooking}"}}')

    a.skills = [tmp_path / "y/review"]
    await lab.oc.enter(a)
    assert "BODY OF sewing" in await lab.ask(a, f'CALL skill {{"id": "{sewing}"}}')
    with pytest.raises(FileNotFoundError, match="no SKILL.md"):
        await lab.enter("d-1", skills=[tmp_path])
    with pytest.raises(HarnessError, match="has to enter"):
        await lab.oc.say(lab.seat("e-1"), "msg_x", "hello")


async def test_background_commands_and_leaving(lab):
    seat = await lab.enter()
    other = await lab.enter("worker-10")
    await lab.ask(seat, shell("sleep 300", background=True) + "\n" + shell(far(301) + " echo ok"))
    await lab.ask(other, shell(far(302) + " echo ok"))
    assert await lab.oc.background(seat) and not await lab.oc.background(other)
    assert marked(f"{lab.mark}/worker-1")
    turns = len(lab.model.turns)
    await lab.oc.leave(seat)
    await asyncio.sleep(1.5)
    assert not [p for p in marked(f"{lab.mark}/worker-1") if p not in marked(f"{lab.mark}/worker-10")]
    assert marked(f"{lab.mark}/worker-10") and len(lab.model.turns) == turns
    await lab.oc.enter(seat)
    assert not await lab.oc.background(seat)
    assert "did add" in await lab.ask(seat, "CALL add {}")


async def test_nobody_can_be_first_on_the_port(lab):
    "One chosen by us would be in the list of processes before the server listens there. Whoever took it would be sent the keys."
    args = psutil.Process(lab.oc._server.pid).cmdline()
    assert args[args.index("--port") + 1] == "0"


async def test_the_server_dies(lab):
    seat = await lab.enter()
    await lab.ask(seat, "hello")
    began = time.time()
    await lab.say(seat, 'CALL slow {"s": 60}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    lab.oc._server.kill()
    lost = await lab.until("lost")
    assert lab.heard[lost].session == "" and lab.kinds(seat)[-1] != "silent"
    with pytest.raises(HarnessError, match="has to enter"):
        await lab.oc.say(seat, "msg_9999", "too early")
    await lab.oc.enter(seat)
    (name, args, at), = await lab.oc.cut(seat)
    assert (name, args) == ("slow", {"s": 60}) and abs(at - began) < 10
    assert "did add" in await lab.ask(seat, "go on\nCALL add {}")
    assert (await lab.ask(seat, shell("echo $TEEM_MARK"))).endswith(f"{lab.mark}/worker-1\n")


async def test_a_broken_stream_hides_nothing(lab):
    seat = await lab.enter()
    id = await lab.say(seat, 'CALL slow {"s": 1}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    late = await lab.say(seat, "psst")
    lab.oc._events.close()
    await lab.until("silent", seat)
    await asyncio.sleep(1)
    assert [h.data for h in lab.heard if h.kind == "took"] == [id, late]
    assert lab.kinds(seat).count("silent") == 1 and "lost" not in [h.kind for h in lab.heard]
    assert await lab.ask(seat, "hello") == "heard: hello"


async def test_an_earlier_life_is_ended(tmp_path, monkeypatch):
    "The program is killed while its agent works. The server dies with it, the next program ends what the agent had started, and goes on."
    script = tmp_path / "opencode"  # some install a script that starts the program: then that one has to die, not only the script
    script.write_text(f'#!/bin/sh\n"{shutil.which(os.environ.get("TEEM_OPENCODE") or "opencode")}" "$@"\n')
    script.chmod(0o755)
    monkeypatch.setenv("TEEM_OPENCODE", str(script))
    async with FakeModel(brain) as model:
        lab = Lab(tmp_path / "run", model)
        folder = tmp_path / "run/agents/worker-1"
        folder.mkdir(parents=True)
        code = f"""
            import asyncio, os
            from pathlib import Path
            from teem.harness import OpenCode, Seat
            from test_opencode import Hands, serving
            async def main():
                oc = OpenCode(config={lab.oc.config!r})
                async with serving("/{{tools}}", Hands().serve) as url:
                    await oc.open(Path({str(tmp_path / "run/home/opencode")!r}), {lab.mark!r}, lambda h: None)
                    seat = Seat("worker-1", Path({str(folder)!r}), "", ["*"], [], {{}}, "teem", url + "/add")
                    await oc.enter(seat)
                    await oc.say(seat, "msg_first", {shell(far(303) + " sleep 304")!r})
                    await asyncio.sleep(2)
                    print(seat.session, flush=True)
                    os._exit(9)
            asyncio.run(main())"""
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-c", textwrap.dedent(code), cwd=Path(__file__).parent, stdout=subprocess.PIPE)
        session = (await p.communicate())[0].decode().strip()
        await asyncio.sleep(1)
        old = marked(lab.mark)
        assert session and ["303" in psutil.Process(p).cmdline()[-1] for p in old] == [True]
        async with lab.opened():
            assert not set(old) & set(marked(lab.mark))
            seat = await lab.enter(session=session)
            assert seat.session == session
            assert [name for name, _, _ in await lab.oc.cut(seat)] == ["shell"]
            await lab.ask(seat, "go on")
            assert len(lab.model.turns[-1].users) == 2


async def test_providers_and_keys_of_the_user(user, tmp_path, monkeypatch):
    seen = []

    async def model(req):
        seen.append(((await req.json())["model"], req.headers.get("x-api-key")))
        return web.json_response({"type": "error", "error": {"type": "invalid_request_error", "message": "enough"}}, status=400)

    def files():
        "All but the file in which SQLite keeps who reads the database: on macOS every reader touches it."
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in user.rglob("*") if p.is_file() and not p.name.endswith("-shm")}

    database = user / ".local/share/opencode/opencode.db"
    writer = sqlite3.connect(database)  # stays open, so the rows are only in the -wal file, as with an OpenCode at work
    writer.executescript("""pragma journal_mode=wal; create table credential(id text, integration_id text, value text, active integer);
        insert into credential values
            ('1', 'anthropic', '{"type": "key", "key": "FROM-DATABASE"}', 1), ('2', 'anthropic', '{"type": "key", "key": "OLD"}', 0),
            ('3', 'openai', '{"type": "oauth", "refresh": "once", "access": "a", "expires": 1, "methodID": "m"}', 1),
            ('4', 'amazon-bedrock', '{"type": "external", "methodID": "aws-profile", "metadata": {"profile": "p"}}', 1)""")
    (user / "key.txt").write_text("FROM-FILE")
    monkeypatch.setenv("MY_KEY", "FROM-ENVIRONMENT")
    monkeypatch.setenv("GROQ_API_KEY", "invented")
    async with serving("/v1/messages", model) as url:
        (user / ".config/opencode/opencode.jsonc").write_text("""{
            // the old way, see http://some.where
            "provider": {"old": {"npm": "@ai-sdk/anthropic", "models": {"mo": {},},
                                 "options": {"baseURL": "HERE/v1", "apiKey": "{file:~/key.txt}"}}},
            /* the new way */
            "providers": {"anthropic": {"settings": {"baseURL": "HERE/v1"}, "models": {"ma": {}}},
                          "named": {"package": "@opencode/ai/providers/anthropic", "models": {"mn": {}},
                                    "settings": {"baseURL": "HERE/v1", "apiKey": "{env:MY_KEY}", "chunkTimeout": 5000}}},
            "model": "old/mo",
            "mcp": {"servers": {"theirs": {"type": "remote", "url": "HERE"}}},
        }""".replace("HERE", url))
        before = files()
        async with Lab(tmp_path / "run", None, OpenCode()).opened() as lab:
            for i, (name, key) in enumerate({"": "FROM-FILE", "anthropic/ma": "FROM-DATABASE", "named/mn": "FROM-ENVIRONMENT"}.items()):
                seat = await lab.enter(f"w-{i}", model=name)
                await lab.say(seat, "hello")
                await lab.until("failed", seat)
                assert seen[-1] == ((name or "old/mo").split("/")[1], key)
            home = lab.run / "home/opencode"
            logins = {c["integrationID"]: c["value"] for c in (await lab.oc._api("GET", "/credential"))["data"]}
            assert logins["openai"] == {"type": "oauth", "refresh": "", "access": "a", "expires": 0, "methodID": "m"}  # only the user's own renews it
            assert logins["amazon-bedrock"]["metadata"] == {"profile": "p"}
            waits = {p["id"]: p["settings"].get("chunkTimeout") for p in (await lab.oc._api("GET", "/provider"))["data"]}
            assert waits["anthropic"] == waits["groq"] == waits["old"] == 180000 and waits["named"] == 5000
            assert home.stat().st_mode & 0o777 == 0o700
        assert files() == before

    writer.close()
    database.unlink()
    (database.parent / "auth.json").write_text('{"anthropic": {"type": "api", "key": "FROM-AUTH-JSON"}, "openai": {"type": "oauth"}}')
    assert _users_keys(home) == ({"anthropic": {"type": "key", "key": "FROM-AUTH-JSON"}}, {"provider": "random"})


@pytest.mark.parametrize(("answer", "then"), [("false", False), ('"exa"', {"provider": "exa"})])
async def test_what_the_user_has_said_about_web_search(user, tmp_path, answer, then):
    "OpenCode asks once where it may search, and keeps the answer in its database. No is a prohibition like the others."
    db = sqlite3.connect(user / ".local/share/opencode/opencode.db")
    db.executescript(f"create table kv(key text, value text); insert into kv values('websearch:provider', '{answer}')")
    db.close()
    async with FakeModel(brain) as model, Lab(tmp_path / "run", model).opened() as lab:
        await lab.ask(await lab.enter(), "hello")
        assert ("websearch" in lab.model.turns[-1].tools) == bool(then)
        assert json.loads((lab.run / "home/opencode/defaults.json").read_text())["websearch"] == then


async def test_errors_that_stay(tmp_path):
    kinds = {401: "authentication_error", 400: "invalid_request_error", 429: "insufficient_quota"}

    async def model(req):
        status = int((await req.json())["messages"][-1]["content"][-1]["text"])
        return web.json_response({"type": "error", "error": {"type": kinds[status], "message": f"no: {status}"}}, status=status)

    refusing = FakeModel(brain)
    async with serving("/v1/messages", model) as url:
        refusing.url = url + "/v1"
        async with Lab(tmp_path / "run", refusing).opened() as lab:
            cases = ("", "401", "setup"), ("", "400", "request"), ("", "429", ""), ("fake/nobody", "hello", "setup")
            for i, (model, text, final) in enumerate(cases):
                seat = await lab.enter(f"w-{i}", model=model)
                await lab.say(seat, text)
                data = lab.heard[await lab.until("failed", seat)].data
                assert data["final"] == final and data["message"] == ("Model unavailable: fake/nobody" if model else f"no: {text}")
                assert lab.kinds(seat)[-1] == "failed"


@pytest.mark.parametrize("live", [True, False])
async def test_the_door(lab, live):
    "Another process walks into the session in the full screen, reads what was said and types something. When the run is over it can still read."
    seat = await lab.enter()
    await lab.ask(seat, "words from before")
    if not live:
        await lab.oc.close()
    code = f"""
        import fcntl, os, pty, struct, sys, termios, time
        from pathlib import Path
        from teem.harness import OpenCode
        command, env = OpenCode().door(Path({str(lab.run / "home/opencode")!r}), {seat.session!r}, {live})
        pid, fd = pty.fork()
        if not pid:
            os.execvpe(command[0], command, {{**os.environ, **env, "TERM": "xterm-256color"}})
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        os.set_blocking(fd, False)
        seen, typed, end = b"", 0, time.time() + 40
        while time.time() < end and not Path("typed").exists() and not (b"before" in seen and not {live}):
            try:
                seen += os.read(fd, 65536)
            except BlockingIOError:
                time.sleep(.05)
            if b"before" in seen and time.time() > typed + 5:
                os.write(fd, b"I am here")
                time.sleep(.5)
                os.write(fd, b"\\r")
                typed = time.time()
        os.kill(pid, 9)
        sys.exit(b"before" not in seen)"""
    p = await asyncio.create_subprocess_exec(sys.executable, "-c", textwrap.dedent(code), cwd=lab.run, env={**os.environ, "TEEM_MARK": f"{lab.run}/door"})
    try:
        at = await lab.until("human", seat) if live else 0
    finally:
        (lab.run / "typed").touch() if live else None
        assert await p.wait() == 0
        _kill({f"{lab.run}/door"})  # the standalone one has a server of its own
    assert not live or "I am here" in lab.heard[at].data["text"]
    assert (lab.run / "home/opencode/door.json").stat().st_mode & 0o777 == 0o600


async def test_a_word_from_outside(lab):
    seat = await lab.enter()
    await lab.ask(seat, "words from before")
    await asyncio.to_thread(OpenCode().speak, lab.run / "home/opencode", seat.session, "I am outside")
    at = await lab.until("human", seat)
    assert lab.heard[at].data["text"] == "I am outside"
    await lab.until("silent", seat)


async def test_many_at_once(lab):
    seats = await asyncio.gather(*(lab.enter(f"w-{i}", folder="" if i % 2 else "all") for i in range(30)))
    said = await asyncio.gather(*(lab.ask(s, "CALL add {}") for s in seats))
    assert all(x.endswith("|did add") for x in said) and len({s.session for s in seats}) == 30
    await asyncio.gather(*(lab.oc.leave(s) for s in seats))


async def test_which_opencode(tmp_path, monkeypatch):
    assert repr(OpenCode()) == repr(OpenCode({})) != repr(OpenCode({"a": 1})) and "KEY" not in repr(OpenCode(config={"apiKey": "KEY"}))
    old = tmp_path / "old"
    old.write_text("#!/bin/sh\necho 1.14.2\n")
    old.chmod(0o755)
    for binary, why in ((str(old), "2.7 or newer is needed.*1.14.2"), ("no-such-program", "no OpenCode at no-such-program")):
        with pytest.raises(HarnessError, match=why):
            monkeypatch.setenv("TEEM_OPENCODE", str(binary))
            await OpenCode().open(tmp_path / "run/home/opencode", "mark", print)


async def test_half_an_emoji(lab):
    seat = await lab.enter()
    await lab.say(seat, 'CALL add {"x": "\\ud83d"}')
    await lab.until("silent", seat)
    said = next(h.data for h in lab.heard if h.kind == "text")
    assert said.encode() and "heard" in said
    assert await lab.ask(seat, "still there?") == "heard: still there?"


@pytest.mark.parametrize(("status", "final"), [(0, "request"), (400, "request"), (403, "request"), (401, "setup")])
async def test_refusals(lab, status, final):
    seat = await lab.enter()
    await lab.say(seat, f"REFUSE {status}")
    assert lab.heard[await lab.until("failed", seat)].data["final"] == final


async def test_a_human_deletes_what_was_not_read_yet_and_then_the_whole_conversation(lab):
    seat = await lab.enter()
    first = await lab.say(seat, 'CALL slow {"s": 2}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    second = await lab.say(seat, "psst")
    await lab.oc._api("DELETE", f"/session/{seat.session}/inbox/{second}")
    await lab.until("silent", seat)
    assert [h.data for h in lab.heard if h.kind == "took"] == [first, second] and lab.model.turns[-1].users == ['CALL slow {"s": 2}']
    old = seat.session
    await lab.oc._api("DELETE", f"/session/{old}")
    assert lab.heard[await lab.until("lost")].session == old
    seat.session = ""
    await lab.oc.enter(seat)
    await lab.say(seat, "once more", id=first)  # the id is free again
    await lab.until("silent", seat)
    assert seat.session != old and lab.model.turns[-1].users == ["once more"]


async def test_a_conversation_that_is_deleted_in_the_middle_of_a_turn(lab):
    seat = await lab.enter()
    await lab.say(seat, 'CALL slow {"s": 3}')
    while not lab.hands.calls:
        await asyncio.sleep(.05)
    old = seat.session
    await lab.oc._api("DELETE", f"/session/{old}")
    await lab.until("lost")
    assert old not in lab.oc._busy and old not in lab.oc._said


async def test_a_conversation_that_is_shortened_says_so(lab):
    seat = await lab.enter()
    await lab.ask(seat, "hello")
    await lab.oc._api("POST", f"/session/{seat.session}/compact", {})
    await lab.until("shortened", seat)


async def test_the_environment_of_the_program(lab, monkeypatch):
    monkeypatch.setenv("OPENCODE_PASSWORD", "mine")
    monkeypatch.setenv("ODD", "gr\udcfcn")
    seat = await lab.enter()
    assert "fine gr" in await lab.ask(seat, shell("echo fine $ODD"))
    await lab.oc.close()
    lab.oc = OpenCode(config=lab.oc.config)
    await lab.oc.open(lab.run / "home/opencode", lab.mark, lab.heard.append)
    assert (await lab.enter(session=seat.session)).session == seat.session
