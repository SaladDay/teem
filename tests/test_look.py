"Looking at a run: the command line and the web page."
import asyncio
import fcntl
import json
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlencode

import aiohttp
import pretend
import pytest
from aiohttp import web
from pretend import Call, Pretend, TurnFailed, rows, state, submit, until

from teem import Agent, File, Principle, Shared, cli, gather, look, run, scope, start, task, tool, turns
from teem.look import at, past, person
from teem.store import Store
from teem.things import entries, things
from teem.web import Web

h = Pretend("test_look")


def go(flow, folder):
    return pretend.go(flow, folder, limit=15)


class Worker(Agent):
    harness = h
    tools = ["read", "question"]

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Checker(Agent):
    harness = h

    @task
    async def check(self, work: str) -> bool:
        "Check the work."


def brain(t):
    part = t.heard.split("part: ")[-1].split()[0]
    if t.name.startswith("checker"):
        return "ok" if t.results else submit("check", True)
    if part == "ask" and "blue" not in t.heard:
        return "I wait for you." if t.results else Call("ask", {"question": "Red or blue?"})
    if part == "bad":
        return "ok" if t.results else Call("give_up", {"reason": "no <b>wood</b>"})
    return "ok" if t.results else Call("read", {"path": "a.txt"}) if not t.all_results else submit("build", f"{part} was built")


async def flow():
    h.plays(brain)
    parts = await gather(*(Worker().build(p) for p in ("a", "b")))
    await Checker().check(parts[1])
    return await gather(Worker().build("ask"), Worker().build("bad"), return_exceptions=True)


def teem(folder, *a):
    r = subprocess.run([sys.executable, "-m", "teem.cli", "-r", str(folder), *a], capture_output=True, text=True, timeout=30, check=False)
    return r.stdout + r.stderr


def test_the_command_line_shows_a_run(tmp_path):
    seen = {}

    async def main():
        t = asyncio.create_task(flow())
        await until(lambda: state(tmp_path, "worker-3") == "asking" and state(tmp_path, "worker-4") == "idle")
        for name, *a in (("all",), ("ask", "show", "worker-3"), ("one", "show", "worker-1"), ("none", "show", "worker"), ("bad", "show", "worker-4")):
            seen[name] = await asyncio.to_thread(teem, tmp_path, *a)
        h.human("worker-3", "blue")
        return await t
    go(main(), tmp_path)
    assert "5 agents, 1 asking, 1 gave up, 3 done" in seen["all"] and re.search(r"worker-3 +asking .*Worker.build +Red or blue\?", seen["all"])
    assert f"Needs you: teem -r {tmp_path} enter worker-3" in seen["all"]
    assert "asks a human" in seen["ask"] and "Red or blue?" in seen["ask"]
    assert "part: a" in seen["one"] and "-> a was built" in seen["one"] and "told by the run" in seen["one"]
    assert "no agent called worker. Perhaps worker-1" in seen["none"]
    assert "gave up" in seen["bad"] and "no <b>wood</b>" in seen["bad"]
    after = teem(tmp_path)
    assert "  done  " in after and "Needs you" not in after
    assert "is not running, so worker-1 would not hear it" in teem(tmp_path, "tell", "worker-1", "hello")
    assert "teem: " in teem(tmp_path / "nothing") and "Traceback" not in teem(tmp_path / "nothing")


def test_what_is_shown_and_said_of_an_agent_that_has_delivered(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Pretend, "speak", lambda *a: None, raising=False)

    async def main():
        t = asyncio.create_task(flow())
        await until(lambda: state(tmp_path, "worker-3") == "asking" and rows(tmp_path, "select 1 from calls where agent='worker-4' and state='gaveup'"))
        for name in ("worker-3", "worker-4"):
            cli.speak(tmp_path, person(Store(tmp_path / "run.db"), name), "hello")
        h.human("worker-3", "blue")
        await t
        h.plays(lambda t: "ok" if t.results else submit("build", "long " * 100 + "end"))
        await Worker().build("roof")
    go(main(), tmp_path)
    assert re.findall(r"(\S+) has delivered already", capsys.readouterr().err) == ["worker-4"]
    assert "long end" in teem(tmp_path, "show", "worker-5")


def of(folder, *names):
    seen = {a.name: a for a in look(folder).agents}
    return [seen[n] for n in names] if names else seen


def test_the_last_task_of_an_agent_counts(tmp_path):
    async def main():
        h.plays(brain)
        w = Worker()
        assert await w.build("a") == "a was built"
        _, never = asyncio.create_task(w.build("ask")), asyncio.create_task(Worker().build("ask"))
        await until(lambda: state(tmp_path, "worker-1") == state(tmp_path, "worker-2") == "asking")
        one = of(tmp_path)["worker-1"]
        assert (one.state, one.note, one.given, one.ended) == ("asking", "Red or blue?", "ask", 0)
        never.cancel()  # nobody waits for him any more
        await until(lambda: state(tmp_path, "worker-2") == "idle")
        assert of(tmp_path)["worker-2"].state == "dropped"
        raise KeyError("the end")
    with pytest.raises(KeyError):
        go(main(), tmp_path)
    assert {n: a.state for n, a in of(tmp_path).items()} == {"worker-1": "paused", "worker-2": "paused"}
    assert "2 paused" in teem(tmp_path)


def test_a_copy_hangs_on_the_one_it_was_made_from(tmp_path):
    async def main():
        h.plays(brain)
        a = Worker()
        await a.build("a")
        await Worker(knows=a).build("b")
    go(main(), tmp_path)
    assert of(tmp_path)["worker-2"].sources == ["worker-1"]


def test_what_somebody_at_work_does(tmp_path):
    async def slow(t):
        if t.results or "part: b" in t.heard:
            await asyncio.sleep(60)
        return Call("read", {"path": "a.txt"})

    async def main():
        h.plays(slow)
        work = [asyncio.create_task(Worker().build(p)) for p in ("a", "b")]
        await until(lambda: h.count("usage") and state(tmp_path, "worker-2") == "working")
        assert [a.doing for a in of(tmp_path, "worker-1", "worker-2")] == ["read  a.txt", ""]
        for w in work:
            w.cancel()
    go(main(), tmp_path)


def test_trouble_is_counted_from_where_it_began(tmp_path, monkeypatch):
    monkeypatch.setattr(turns, "PAUSES", (.3,))
    tries = []

    def fails(t):
        tries.append(time.time())
        raise TurnFailed("429")

    async def main():
        h.plays(fails)
        work = asyncio.create_task(Worker().build("a"))
        await until(lambda: len(tries) == 3 and state(tmp_path, "worker-1") == "trouble")
        assert abs(of(tmp_path)["worker-1"].since - tries[0]) < .25 and tries[2] - tries[0] > .5
        work.cancel()
    go(main(), tmp_path)


def test_it_is_all_from_one_moment(tmp_path):
    s = Store(tmp_path / "run.db", write=True)

    def hire(name):
        with s.together():
            s.add("agents", name=name, cls="W", folder="/x")
            s.add("calls", agent=name, task="W.do", args="{}")
    hire("w-1")
    reader = Store(tmp_path / "run.db")
    reader.db.set_trace_callback(lambda sql: "from calls" in sql and hire(f"w-{s.one('select count(*) from agents')[0] + 1}"))
    assert [a.name for a in at(reader).agents] == ["w-1"]


class Page:
    "A web page server for a run, and a browser."

    def __init__(self, folder):
        self.web = Web(folder)

    async def __aenter__(self):
        self.http = aiohttp.ClientSession(f"http://127.0.0.1:{await self.web.open()}", cookie_jar=aiohttp.CookieJar(unsafe=True))
        return self

    async def __aexit__(self, *_):
        await self.http.close()
        await self.web.close()

    async def get(self, path, **kw):
        async with self.http.get(path, **kw) as r:
            return r.status, await r.text()

    async def news(self, n=1, event=b""):
        "The first parts of the feed: how things stand, or with `past` what has happened."
        got, kind = [], b""
        async with self.http.get("/teem/run") as r:
            async for line in r.content:
                if line.startswith(b"id: "):
                    self.time = float(line[4:])
                if line.startswith(b"event: "):
                    kind = line[7:].strip()
                if line == b"\n":
                    kind = b""
                if line.startswith(b"data: ") and kind == event:
                    got.append(json.loads(line[6:]))
                    if len(got) == n:
                        return got


async def test_only_who_has_the_key_gets_in(tmp_path):
    Store(tmp_path / "run.db", write=True).close()
    async with Page(tmp_path) as page:
        for path in ("/", "/teem/run", "/teem/agent/x", "/teem/enter/x", "/session/ses_1", "/?key=wrong", f"/teem/run?key={page.web.key}"):
            assert (await page.get(path))[0] == 403, path
        status, html = await page.get(f"/?key={page.web.key}")
        assert status == 200 and "<title>teem</title>" in html
        assert (await page.get("/teem/agent/x"))[0] == 404


async def test_by_its_name_every_conversation_has_a_name_of_its_own(tmp_path, monkeypatch):
    s = Store(tmp_path / "run.db", write=True)
    s.add("agents", name="写手-1", cls="写手", folder="/x")
    monkeypatch.setattr(Web, "door", lambda self, a: ("http://x", "/?session=ses_1", {}))
    async with Page(tmp_path) as page:
        for host in (f"{page.web.host}:1234", "127.0.0.1:1234"):
            async with page.http.get(f"/?key={page.web.key}", headers={"Host": host}, allow_redirects=False) as r:
                cookie = r.cookies[page.web.host]
            assert (cookie["domain"], cookie.value) == (page.web.host if "teem" in host else "", page.web.key)
            async with page.http.get("/teem/enter/写手-1", headers={"Host": host, "Cookie": f"{page.web.host}={page.web.key}"}, allow_redirects=False) as r:
                to = r.headers["Location"]
            assert to == "/?session=ses_1" or re.fullmatch(rf"http://[0-9a-f]+\.{page.web.host}:1234/\?session=ses_1", to) and "teem" in host


async def test_nobody_else_gets_the_key(tmp_path):
    Store(tmp_path / "run.db", write=True).close()
    async with Page(tmp_path) as one, Page(tmp_path) as two:
        with pytest.raises(OSError), socket.socket(socket.AF_INET6) as s:  # browsers ask there first for a name like *.localhost
            s.bind(("::1", one.http._base_url.port))
        jar = one.http.cookie_jar  # that of the browser, which gives all cookies of 127.0.0.1 to all its ports
        await one.get(f"/?key={one.web.key}")
        async with aiohttp.ClientSession(two.http._base_url, cookie_jar=jar) as http, http.get(f"/?key={two.web.key}") as r:
            assert r.status == 200
        assert (await one.get("/"))[0] == 200


def test_the_page_gets_the_graph_and_what_changes(tmp_path):
    seen = {}

    async def main():
        t = asyncio.create_task(flow())
        await until(lambda: state(tmp_path, "worker-3") == "asking" and state(tmp_path, "worker-4") == "idle")
        async with Page(tmp_path) as page:
            await page.get(f"/?key={page.web.key}")
            feed = asyncio.gather(page.news(2), page.news(2, b"past"))
            await asyncio.sleep(.5)
            h.human("worker-3", "blue")
            seen["feed"], seen["past"] = await feed
            assert abs(page.time - time.time()) < 5  # by this the page tells how long something takes, also on another computer
            seen["one"] = json.loads((await page.get("/teem/agent/worker-4"))[1])
        return await t
    go(main(), tmp_path)
    first, then = seen["feed"]
    assert first["run"]["state"] == "running" and first["run"]["asked"] == {} and "things" not in first
    assert [(p["kind"], p["task"]) for p in first["run"]["plan"]["steps"]][:2] == [("Worker", "Worker.build"), ("Checker", "Checker.check")]
    assert then.keys() <= {"run", "agents", "tasks"} and "asked" not in then.get("run", {})  # only what has changed
    assert [(t["who"], t["about"], t["state"]) for t in first["tasks"].values()] == [
        ("worker-1", "a", "done"), ("worker-2", "b", "done"), ("checker-1", "", "done"), ("worker-3", "ask", "open"), ("worker-4", "bad", "gaveup")]
    task = {t["who"]: {**t, "after": first["sets"].get(str(t["after"])) or t["after"]} for t in first["tasks"].values()}
    assert {who: t["after"] for who, t in task.items()} == {"worker-1": [], "worker-2": [], "checker-1": ["1", "2"], "worker-3": ["3"], "worker-4": ["3"]}
    assert task["checker-1"]["parts"] == ["2"] and task["worker-1"]["result"] == '"a was built"' and task["worker-4"]["result"] == '"no <b>wood</b>"'
    first, then = first["agents"], then["agents"]
    assert first["worker-3"]["note"] == "Red or blue?" and first["worker-4"]["state"] == "gaveup"
    assert [k for k in first if k.startswith("worker")] == [f"worker-{i}" for i in (1, 2, 3, 4)]
    assert "worker-3" in then and "worker-1" not in then
    first, then = ([[what, *more] for _, what, *more in rows] for rows in seen["past"])
    assert first[:3] == [["anew"], ["begins", ""], ["asked", "worker-1"]] and ["asked", "checker-1"] in first
    assert ["does", "worker-1", "read  a.txt"] in first and ["gaveup", "worker-4"] in first and ["state", "worker-3", "asking"] in first
    assert then and {who for _, who, *_ in then} == {"worker-3"}  # only what is new
    assert seen["one"]["calls"][0]["args"] == {"part": "bad"} and seen["one"]["calls"][0]["result"] == "no <b>wood</b>"
    assert seen["one"]["story"][-1]["kind"] in ("gaveup", "text")


def test_other_paths_go_to_the_pages_of_the_harness(tmp_path, monkeypatch):
    async def echo(req):
        return web.json_response({"path": req.raw_path, "got": dict(req.headers), "body": (await req.read()).decode()}, headers={"Set-Cookie": "a=b", "x-own": "1"})

    async def main():
        t = asyncio.create_task(flow())
        await until(lambda: state(tmp_path, "worker-3") == "asking")
        async def talk(req):
            s = web.WebSocketResponse(protocols=["tty"])
            await s.prepare(req)
            await s.send_str(req.headers["Authorization"])
            async for m in s:
                await (s.send_str if m.type is aiohttp.WSMsgType.TEXT else s.send_bytes)(m.data * 2)
            return s

        app = web.Application()
        app.router.add_route("GET", "/api/pty/connect", talk)
        app.router.add_route("*", "/{path:.*}", echo)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        monkeypatch.setattr(Pretend, "page", lambda self, home, session: (url, f"/?session={session}", {"Authorization": "Basic secret"}), raising=False)
        async with Page(tmp_path) as page:
            await page.get(f"/?key={page.web.key}")
            assert (await page.get("/teem/enter/nobody"))[0] == 404
            async with page.http.get("/teem/enter/worker-3") as r:
                assert r.url.query["session"].startswith("ses_") and (await r.json())["got"]["Authorization"] == "Basic secret"
            async with page.http.post("/api/a%2Fb?x=1", data="hello", headers={"Authorization": "mine", "Origin": "http://elsewhere"}) as r:
                got = await r.json()
                assert got["path"] == "/api/a%2Fb?x=1" and got["body"] == "hello" and got["got"]["Authorization"] == "Basic secret"
                assert "Cookie" not in got["got"] and "Origin" not in got["got"] and "Set-Cookie" not in r.headers and r.headers["x-own"] == "1"
            assert (await page.get("/sw.js"))[0] == 404
            async with page.http.ws_connect("/api/pty/connect?ticket=1") as s:
                assert await s.receive_str() == "Basic secret"
                await s.send_str("ab")
                assert await s.receive_str() == "abab"
                await s.send_bytes(b"\0")
                assert await s.receive_bytes() == b"\0\0"
            await runner.cleanup()
            assert (await page.get("/api/x"))[0] == 502
        h.human("worker-3", "blue")
        await t
    go(main(), tmp_path)


async def test_a_folder_that_was_deleted_and_run_again(tmp_path):
    "Every page that is open learns who is gone, not only the first one."
    folder = tmp_path / "run"

    def made(name):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        s = Store(folder / "run.db", write=True)
        s.meta(started=1)
        s.add("agents", name=name, cls="W", folder="/x", heard=2)
        s.add("calls", place="flow", agent=name, task="W.do", args="{}", made=1)
        s.close()
    made("old-1")
    async with Page(folder) as page:
        await page.get(f"/?key={page.web.key}")
        feeds = [asyncio.create_task(page.news(2)) for _ in range(2)]
        await asyncio.sleep(.3)
        made("new-1")
        for first, then in await asyncio.gather(*feeds):
            assert "old-1" in first["agents"] and then["agents"]["new-1"]["name"] == "new-1" and then["agents"]["old-1"] is None


async def test_numbers_that_are_none_and_a_long_story(tmp_path):
    s = Store(tmp_path / "run.db", write=True)
    s.meta(started=1, result={"accuracy": float("nan")}, state="done")
    s.add("agents", name="w-1", cls="W", folder="/x", session="s")
    s.add("calls", place="flow", agent="w-1", task="W.do", args=json.dumps({"rate": float("inf")}), state="done", result="NaN")
    async with Page(tmp_path) as page:
        await page.get(f"/?key={page.web.key}")
        assert (await page.news())[0]["run"]["result"] == {"accuracy": "NaN"}
        one = json.loads((await page.get("/teem/agent/w-1"))[1], parse_constant=pytest.fail)
        assert (one["calls"][0]["args"], one["calls"][0]["result"], one["cut"]) == ({"rate": "Infinity"}, "NaN", False)
        for i in range(401):
            s.event("text", "w-1", text=str(i))
        one = json.loads((await page.get("/teem/agent/w-1"))[1])
        assert one["cut"] and [one["story"][i]["text"] for i in (0, -1)] == ["1", "400"]


def test_pictures_are_pictures_and_all_else_is_text(tmp_path):
    async def files():
        return [File(n, data="<script>") for n in ("a.PNG", "a.html", "a.svg", "a")]
    kinds = []

    async def main():
        async with Page(tmp_path) as page:
            await page.get(f"/?key={page.web.key}")
            for f in look(tmp_path).result:
                async with page.http.get(f"/teem/file/{f['$file']}/{f['name']}") as r:
                    kinds.append((r.headers["Content-Type"], r.headers["X-Content-Type-Options"]))
    run(files(), folder=tmp_path)
    asyncio.run(main())
    assert kinds == [("image/png", "nosniff")] + [("text/plain; charset=utf-8", "nosniff")] * 3


def test_the_page_outlives_a_tab_that_is_closed(tmp_path):
    async def big():
        return File("big.txt", data=b"x" * 50_000_000)
    sha = run(big(), folder=tmp_path).sha
    p = subprocess.Popen([sys.executable, "-m", "teem.cli", "-r", str(tmp_path), "web"], stdout=subprocess.PIPE, text=True)
    try:
        host, port, key = re.search(r"http://([^:]+):(\d+)/\?key=(\S+)", p.stdout.readline()).groups()
        for _ in range(3):
            with socket.create_connection(("127.0.0.1", int(port))) as tab:
                tab.sendall(f"GET /teem/file/{sha}/big.txt HTTP/1.1\r\nHost: {host}:{port}\r\nCookie: {host}={key}\r\n\r\n".encode())
                assert tab.recv(100).startswith(b"HTTP/1.1 200")
            time.sleep(.3)
        assert p.poll() is None
    finally:
        p.kill()
        p.wait()


def test_a_run_of_another_version(tmp_path):
    sqlite3.connect(tmp_path / "run.db").execute("create table agents(name text)")
    assert "made by another version" in teem(tmp_path)
    with pytest.raises(ValueError, match="another version"):
        Web(tmp_path)


def test_the_newest_run_is_the_one_that_was_started_last(tmp_path):
    for name in ("one", "two"):
        go(asyncio.sleep(0, name), tmp_path / ".teem" / name)
    subprocess.run([sys.executable, "-m", "teem.cli", "-r", ".teem/one"], cwd=tmp_path, check=True, capture_output=True)
    said = subprocess.run([sys.executable, "-m", "teem.cli"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    assert ".teem/two" in said
    git = subprocess.run("git init -q . && git add -A && git status --porcelain", shell=True, cwd=tmp_path, check=True, capture_output=True, text=True)
    assert git.stdout == ""  # nothing of a run gets into the repository around it


async def test_two_thousand_agents_are_read_quickly(tmp_path):
    s = Store(tmp_path / "run.db", write=True)
    s.meta(started=0)
    with s.together():
        for i in range(2000):
            s.add("agents", name=f"w-{i}", cls="W", folder="/x", session="s", parent="")
            s.add("calls", key=str(i), root="flow", place=str(i), agent=f"w-{i}", task="W.do", args=json.dumps({"part": "x" * 5000}), state="done",
                  result=json.dumps("y" * 5000), uses=json.dumps([i] if i else []), made=1)
    page = Web(tmp_path)
    loop = asyncio.get_running_loop()
    t = loop.time()
    out = page.look()
    assert loop.time() - t < 1 and len(out["agents"]) == 2000 and out["tasks"]["8"]["parts"] == ["7"] and len(json.dumps(out)) < 2_500_000


@pytest.mark.parametrize(("inputs", "titles"), [
    ([{"part": "a \" b\\n c"}], ["a \" b\\n c"]), ([{}], [""]), ([{"n": 3}], ["3"]), ([{"x": None, "l": ["a", "b"]}], ['["a","b"]']),
    ([{"goal": "Win", "known": "x"}], ["Win"]),
    ([{"goal": "Win", "n": 1, "how": "by day"}, {"goal": "Win", "n": 2, "how": "by night"}], ["by day", "by night"]),
    ([{"goal": "Win", "n": 1, "known": ""}, {"goal": "Win", "n": 2, "known": []}], ["Win", "Win"]),
    ([{"file": f, "bug": b} for f, b in ("ax", "ax", "ay", "ay", "bz", "bz")], [*"xxyyzz"])])
def test_the_title_is_the_input_that_tells_most(tmp_path, inputs, titles):
    s = Store(tmp_path / "run.db", write=True)
    s.meta(started=0)
    for i, args in enumerate([*inputs, {"goal": "Win"}]):
        s.add("agents", name=f"w-{i}", cls="W", folder="/x")
        s.add("calls", agent=f"w-{i}", task="W.do" if i < len(inputs) else "W.other", args=json.dumps(args))
    assert [a.given for a in look(tmp_path).agents][:-1] == titles


def test_the_state_of_an_agent_is_that_of_his_last_task(tmp_path):
    h.plays(lambda t: "I wait for you." if t.results else submit("build", "x") if "part: a" in t.said else Call("ask", {"question": "What?"}))

    async def main():
        w = Worker()
        await w.build("a")
        second = asyncio.create_task(w.build("b"))
        await until(lambda: state(tmp_path, "worker-1") == "asking")
        assert [(a.state, a.given) for a in look(tmp_path).agents] == [("asking", "b")]
        raise KeyError(second)
    with pytest.raises(KeyError):
        go(main(), tmp_path)
    assert look(tmp_path).agents[0].state == "paused"


def test_whoever_a_check_had_asked_when_the_run_was_cut(tmp_path):
    "The check asks somebody new after the restart. The one before would never be taken up again, so he is no part of the run."
    async def good(result):
        return await Checker().check(result)

    async def main(cut):
        work = asyncio.create_task(Worker(principles=[Principle("Good work.", good)]).build("a"))
        if cut:
            await until(lambda: state(tmp_path, "checker-1") == "working")
            raise KeyError("cut")
        return await work
    h.plays(lambda t: "ok" if t.results else submit("build", "x") if "worker" in t.name else submit("check", True) if t.name[-1] == "2" else asyncio.sleep(60))
    with pytest.raises(KeyError):
        go(main(True), tmp_path)
    assert go(main(False), tmp_path) == "x"
    assert {a.name: a.state for a in look(tmp_path).agents} == {"worker-1": "done", "checker-2": "done"}


async def test_a_look_from_beside_a_run_in_a_thread(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "red") if "blue" in t.heard else Call("ask", {"question": "What?"}))

    async def main():
        return await Worker().build("a")
    work = asyncio.create_task(asyncio.to_thread(run, main(), tmp_path))
    await until(lambda: h.count("started") and look().agents[0].state == "asking")
    h._loop.call_soon_threadsafe(h.human, "worker-1", "blue")
    assert await work == "red"


def test_a_run_that_was_killed_before_anything_happened(tmp_path):
    s = Store(tmp_path / "run.db", write=True)
    s.event("state")
    s.meta(started=s.one("select max(at) from events")[0] + 100, stopped=None, state="running")
    run = look(tmp_path)
    assert run.ended == run.started and run.state == "killed"


def test_what_the_flow_no_longer_asks_for_is_left_out_when_it_is_over(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))

    async def main(parts):
        return await gather(*[Worker().build(p) for p in parts])
    go(main(["a", "b"]), tmp_path)
    go(main(["b", "c"]), tmp_path)
    assert [a.given for a in look(tmp_path).agents] == ["b", "c"]


class Desk(Shared):
    "Work to hand out."

    def __init__(self, goal: str):
        self._goal = goal

    @tool
    def hire(self, part: str) -> str:
        "Somebody builds this part."
        return start(Worker.build, part)


class Lead(Agent):
    harness = h
    uses = [Desk]
    folder = "one"

    @task
    async def lead(self, goal: str) -> str:
        "Lead."


def test_whom_somebody_had_hired_goes_with_him(tmp_path):
    "The second lead is asked anew because the first one was, so the one before and his worker are no longer a part of the run."
    def brain(t):
        if "worker" in t.name:
            return "ok" if t.results else submit("build", "x")
        if not t.all_results:
            return Call("desk_hire", {"part": f"for {t.name}"})
        return "ok" if t.answers("submit_lead") else submit("lead", "x") if "is over" in t.heard else "I wait."

    async def main(goal):
        with scope(Desk("a")):
            return [await Lead().lead(g) for g in (goal, "same")]
    h.plays(brain)
    go(main("one"), tmp_path)
    go(main("two"), tmp_path)
    assert [(a.name, a.given) for a in look(tmp_path).agents if a.kind == "Worker"] == [("worker-3", "for lead-3"), ("worker-4", "for lead-4")]


def test_whom_a_step_has_asked_is_still_there_in_the_next_run(tmp_path):
    @tool
    async def ask(parts: list[str]) -> list[str]:
        "Ask somebody."
        return [await Worker().build(parts[0]), *await gather(*(Worker().build(p) for p in parts[1:]))]

    async def main():
        return await ask(["a", "b", "c"])
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))
    for _ in range(3):
        go(main(), tmp_path)
        assert [(a.given, a.state) for a in look(tmp_path).agents] == [("a", "done"), ("b", "done"), ("c", "done")]


def test_an_error_comes_with_its_place(tmp_path):
    async def part():
        raise KeyError("x")

    async def main():
        async with asyncio.TaskGroup() as g:
            g.create_task(part())
    with pytest.raises(BaseExceptionGroup):
        go(main(), tmp_path)
    line = part.__code__.co_firstlineno + 1
    assert look(tmp_path).error == f"KeyError: 'x'\ntest_look.py, line {line}, in part"


def test_what_an_agent_did_last(tmp_path):
    "Also when it has thought since. What it did for its task before is no news, and the way to its own folder tells nothing."
    here = f"{tmp_path.resolve()}/agents/w-1"
    s = Store(tmp_path / "run.db", write=True)
    s.meta(state="running", started=1)
    s.add("agents", name="w-1", cls="W", folder="agents/w-1", state="working", heard=time.time() + 5)
    s.add("calls", agent="w-1", task="W.one", args="{}", state="done", made=2)
    s.event("does", "w-1", name="read", input={"path": "a.py"})
    with open(tmp_path / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert look(tmp_path).agents[0].doing == ""
        s.add("calls", agent="w-1", task="W.two", args="{}", made=time.time())
        assert look(tmp_path).agents[0].doing == ""
        s.event("does", "w-1", name="shell", input={"command": f"cd {here} && python {here}/b.py"})
        assert look(tmp_path).agents[0].doing == "shell  python b.py"


def test_a_title_stays_while_the_subject_does(tmp_path):
    s = Store(tmp_path / "run.db", write=True)
    s.meta(started=0)
    s.add("agents", name="w-1", cls="W", folder="/x")
    titles = []
    for args, uses in (({"topic": "tides"}, "[]"), ({"problems": ["too long"]}, "[1]"), ({"topic": "wind"}, "[]")):
        s.add("calls", agent="w-1", task=f"W.{next(iter(args))}", args=json.dumps(args), uses=uses)
        titles += [a.given for a in look(tmp_path).agents]
    assert titles == ["tides", "tides", "wind"]


def test_the_time_in_the_queue_is_not_work(tmp_path):
    h.plays(lambda t: "ok" if t.results else submit("build", "x"))

    async def main():
        w = Worker()
        await w.build("a")
        await asyncio.sleep(.5)
        await w.build("b")
    go(main(), tmp_path)
    a = look(tmp_path).agents[0]
    assert 0 < a.took < .4 and a.ended - a.began > .5


def test_the_time_between_two_starts_is_nobodys_work(tmp_path):
    async def slow(t):
        await asyncio.sleep(.4)
        return "ok" if t.results else submit("build", "built")

    async def flow(patience):
        async with asyncio.timeout(patience):
            return await Worker().build("roof")
    h.plays(slow)
    with pytest.raises(TimeoutError):
        go(flow(.3), tmp_path)
    time.sleep(1)
    go(flow(9), tmp_path)
    run = look(tmp_path)
    assert .5 < run.ended - run.started < 1.4 and run.agents[0].took < 1.1
    go(flow(9), tmp_path)
    assert look(tmp_path).ended - look(tmp_path).started >= run.ended - run.started


def test_what_has_happened_is_told_in_order_and_once(tmp_path):
    async def flow():
        return await Checker().check(await Worker().build("roof"))

    def told(after=(0, 0, 0)):
        store = Store(tmp_path / "run.db")
        rows, known = past(store, after)
        store.close()
        assert [r[0] for r in rows] == sorted(r[0] for r in rows)
        return [r[1:] for r in rows], known
    h.plays(brain)
    go(flow(), tmp_path)
    rows, known = told()
    assert rows[0] == ["begins", ""] and rows[-1] == ["ends", ""]
    assert [r for r in rows if r[0] in ("asked", "done")] == [["asked", "worker-1"], ["done", "worker-1"], ["asked", "checker-1"], ["done", "checker-1"]]
    for a in look(tmp_path).agents:
        assert sum(r[2] for r in rows if r[:2] == ["spent", a.name]) == a.tokens > 0
    go(flow(), tmp_path)
    assert told(known)[0] == [["begins", ""], ["ends", ""]]  # nobody was asked


def test_a_break_is_not_counted_twice_if_a_start_was_killed_at_once(tmp_path, monkeypatch):
    h.plays(lambda t: "ok" if t.results else submit("build", "built"))
    go(Worker().build("roof"), tmp_path)
    t = time.time()
    with sqlite3.connect(tmp_path / "run.db") as db:  # what a start writes first, and then a kill
        db.executemany("update meta set v=? where k=?", [('"running"', "state"), ("null", "stopped"), (t + 1000, "started"), (t + 1000, "began")])
    monkeypatch.setattr(time, "time", lambda: t + 2000)
    go(Worker().build("roof"), tmp_path)
    assert 0 <= look(tmp_path).ended - look(tmp_path).started < 10


class Shelf(Shared):
    """Statements and proofs. A statement rests on others. Who proves one has its name as an input."""

    def __init__(self):
        self.stated, self.proofs, self.tries = {"goal": {"needs": ["left", "right"]}, "left": {"needs": []}, "right": {"needs": []}}, {}, []

    @tool
    def prove(self, name: str, proof: str) -> str:
        """Hand in a proof."""
        self.tries.append({"of": name, "state": "failed" if proof == "no" else "won"})
        if proof != "no":
            self.proofs[name] = proof * 50
        return "no" if proof == "no" else "ok"


class Prover(Agent):
    harness = h
    uses = [Shelf]

    @task
    async def go(self, name: str, hint: str) -> str:
        "Prove it."


def test_what_they_share_is_told_to_the_page(tmp_path):
    def brain(t):
        name, n = t.said.split("name: ")[-1].split()[0], len(t.results)
        if n < 2:
            return Call("shelf_prove", {"name": name, "proof": "no" if not n and name == "left" else "ok"})
        return submit("go", "over") if n == 2 else "ok"

    async def flow():
        with scope(Shelf()):
            await Prover().go("left", "a long hint for the left one")
            return await Prover().go("right", "a long hint for the right one")
    h.plays(brain)
    go(flow(), tmp_path)
    store = Store(tmp_path / "run.db")
    [(id, shelf)], rows = things(store).items(), past(store)[0]
    assert (id, shelf.kind, shelf.branch) == ("flow/Shelf:4f53cd#0", "Shelf", "")
    assert {k: (e.state, e.who, e.ups, e.lost) for k, e in shelf.entries.items()} == {
        "goal": ("queued", [], ["left", "right"], 0), "left": ("done", ["prover-1"], [], 1), "right": ("done", ["prover-2"], [], 0)}
    assert shelf.entries["left"].said["tries"] == [{"of": "left", "state": "failed"}, {"of": "left", "state": "won"}]
    assert [a.given for a in look(tmp_path).agents] == ["left", "right"]  # the short one of two that tell them apart
    assert {r[4] for r in rows if r[1] == "does" and r[3].startswith("shelf_prove")} == {id}  # a tool says whose it was

    async def asked():
        async with Page(tmp_path) as page:
            await page.get(f"/?key={page.web.key}")
            [shown] = await page.news()
            whole = [await page.get(f"/teem/entry?{urlencode({'of': id, 'key': k})}") for k in ("left", "nothing")]
            return shown["things"][id]["entries"]["left"], whole
    shown, [(_, text), (status, _)] = asyncio.run(asked())
    assert shown == {"title": "", "state": "done", "who": ["prover-1"], "ups": [], "lost": 1} and status == 404
    assert json.loads(text) == {"stated": {"needs": []}, "proofs": "ok" * 50, "tries": [{"of": "left", "state": "failed"}, {"of": "left", "state": "won"}]}


@pytest.mark.parametrize(("attrs", "seen"), [
    ({"words": {"a": "proved", "b": "open"}}, {"a": "done", "b": "queued"}),
    ({"jobs": [{"id": 1, "state": "running", "after": 0}, {"id": 2, "state": "waiting", "after": 1}]}, {"1": "working", "2": ("queued", "1")}),
    ({"notes": [{"by": "w-1", "text": "# One\nmore"}, {"by": "w-2", "text": "Two", "reply_to": 1}], "here": ["w-1"]}, {"1": ("", "w-1", "One"), "2": ("", "1", "w-2", "Two")}),
    ({"mail": [{"to": "w-2", "sender": "w-1", "text": "Mind the gap"}]}, {"1": ("", "w-1", "w-2", "Mind the gap")}),  # first who wrote it
    ({"drafts": {"w-1": "text", "w-2": "text"}}, {}), ({"notes": [], "here": ["w-1", "w-2"]}, {}),
    ({"items": [[0.01234567, "w-2", {"$file": "0" * 64, "name": "best.py"}]]}, {"1": ("", "w-2", "0.01235 · best.py")}), ({"n": 3, "x": "text"}, {}), ({"items": ["red", "blue"]}, {"1": ("", "red"), "2": ("", "blue")})])
def test_what_an_object_holds_is_understood_by_its_form(attrs, seen):
    got = {k: [e.state, *e.ups, *e.who, *([e.title] if e.title else [])] for k, e in entries(attrs, {"w-1": "idle", "w-2": "idle"}, {}).items()}
    assert got == {k: [v] if isinstance(v, str) else list(v) for k, v in seen.items()}


def test_an_object_can_say_itself_what_is_shown_of_it(tmp_path):
    class Box(Shared):
        def __init__(self):
            self.secret = [1, 2, 3]

        def shown(self):
            return [{"name": "one", "state": "done"}, {"name": "two", "state": "open", "after": "one"}]

    class Bad(Shared):
        def shown(self):
            raise ValueError("no")

    async def flow():
        with scope(Box(), Bad()):
            return 1
    go(flow(), tmp_path)
    box, bad = sorted(things(Store(tmp_path / "run.db")).values(), key=lambda t: t.kind, reverse=True)
    assert {k: (e.state, e.ups) for k, e in box.entries.items()} == {"one": ("done", []), "two": ("queued", ["one"])} and bad.entries == {}
