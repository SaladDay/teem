"The pretend harness by itself, with a small tool server instead of a run."
import asyncio
from contextlib import asynccontextmanager

import pytest
from aiohttp import web
from pretend import Call, Pretend, until

from teem.harness import HarnessError, Seat


@asynccontextmanager
async def tool_server(called: list):
    async def serve(req):
        b = await req.json()
        if b["method"] == "tools/list":
            names = ("echo", "slow", req.match_info["who"])
            result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in names]}
        elif b["method"] == "tools/call":
            called.append(b["params"])
            await asyncio.sleep(.2 if b["params"]["name"] == "slow" else 0)
            called.append("answered")
            result = {"content": [{"type": "text", "text": f"echo {b['params']['arguments']}"}]}
        else:
            result = {}
        return web.json_response({"jsonrpc": "2.0", "id": b["id"], "result": result})

    app = web.Application()
    app.router.add_post("/{who}", serve)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


@asynccontextmanager
async def opened(tmp_path, brain, **knobs):
    "The harness, a function that makes seats, what was heard as (kind, data), and the tool calls."
    heard, called, h = [], [], Pretend(brain, **knobs)
    async with tool_server(called) as url:
        def seat(name="a", folder="f", hand="teem", session=""):
            (tmp_path / folder).mkdir(exist_ok=True)
            return Seat(name, tmp_path / folder, "p/m", ["*"], [], {"r": "be kind"}, hand, f"{url}/{name}", session)

        await h.open(tmp_path / "home", "mark", lambda x: heard.append((x.kind, x.data)))
        try:
            yield h, seat, heard, called
        finally:
            await h.close()


async def test_a_fork_has_the_history_before_a_message(tmp_path):
    turns = []
    async with opened(tmp_path, lambda t: turns.append(t) or "fine") as (h, seat, heard, _):
        a, b = seat(), seat("b")
        await h.enter(a)
        for i in "123":
            await h.say(a, i, f"word {i}")
            await until(lambda i=i: heard.count(("silent", None)) == int(i))
        await h.enter(b, (a.session, "2"))
        with pytest.raises(HarnessError):
            await h.say(b, "2", "an id of another session")
        await h.say(b, "4", "word 4")
        await until(lambda: len(turns) == 4)
        assert turns[-1].users == ["word 1", "word 4"]


async def test_a_dead_server_forgets_who_was_seated(tmp_path):
    async def brain(t):
        await asyncio.sleep(0 if "go on" in t.said else 60)
        return "fine"

    async with opened(tmp_path, brain) as (h, seat, heard, _):
        a = seat()
        await h.enter(a)
        await h.say(a, "1", "hello")
        await until(lambda: ("took", "1") in heard)
        h.server_dies()
        with pytest.raises(HarnessError):
            await h.say(a, "2", "go on")
        await until(lambda: ("lost", None) in heard)
        with pytest.raises(HarnessError):
            await h.say(a, "2", "go on")
        await h.enter(a)
        await h.say(a, "2", "go on")
        await until(lambda: ("silent", None) in heard)
        assert not any(k == "stopped" for k, _ in heard)


async def test_a_command_in_the_background_wakes_the_agent_unless_it_left(tmp_path):
    def brain(t):
        return Call("shell", {"seconds": .1}) if "run" in t.said and not t.results else "fine"

    async with opened(tmp_path, brain) as (h, seat, heard, _):
        a = seat()
        await h.enter(a)
        await h.say(a, "1", "run")
        await until(lambda: ("silent", None) in heard)
        assert await h.background(a)
        await until(lambda: heard.count(("silent", None)) == 2)
        assert not await h.background(a)
        await h.say(a, "2", "run")
        await until(lambda: heard.count(("silent", None)) == 3)
        await h.leave(a)
        await asyncio.sleep(.15)
        assert heard.count(("started", None)) == 3


async def test_the_last_one_with_the_same_hand_decides_for_the_folder(tmp_path):
    tools = {}
    async with opened(tmp_path, lambda t: tools.update({t.name: t}) or "fine") as (h, seat, _, _):
        seats = [seat("a"), seat("b"), seat("c", hand="teem_c")]
        for s in seats:
            await h.enter(s)
        for s in seats:
            await h.say(s, s.name, "hello")
        await until(lambda: len(tools) == 3)
        assert tools["a"].has("teem_b") and not tools["a"].has("teem_a") and tools["c"].has("teem_c_c")
