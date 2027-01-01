"""What a run needs from the program its agents live in, and how OpenCode provides it. The only file that knows OpenCode."""
import asyncio
import contextlib
import fnmatch
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import urllib.request
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import psutil

from .values import digest, loads


@dataclass
class Seat:
    "An agent's place in the harness."
    name: str  # agent name, unique in the run
    folder: Path  # exists; the harness prepares it
    model: str  # "" = the harness default
    tools: list[str]  # the harness's own tools by its own names, ["*"] = all. Never questions
    skills: list[Path]
    rules: dict[str, str]  # texts the agent must always keep in mind; they survive compaction. The names are made of a-z 0-9 . _ -
    hand: str  # name of its MCP entry
    url: str  # and the address
    session: str = ""  # filled in by enter()


@dataclass
class Heard:
    "Something that happened in a session. The kinds are listed in DESIGN.md."
    session: str
    kind: str
    data: Any = None


class HarnessError(RuntimeError):
    "The harness or the way to it is in trouble. It may pass."


class Harness:
    "The program agents live in. A run opens one of each class; two whose `repr` differs are an error."

    def __getstate__(self):  # kept with an agent that has one of its own
        return {k: v for k, v in vars(self).items() if not k.startswith("_")}

    async def open(self, home: Path, mark: str, heard: Callable[[Heard], None]):
        "Kill what an earlier life of this run left behind and start. `heard` is called with everything that happens, in order."

    async def close(self):
        "Stop everything."

    async def enter(self, seat: Seat, fork: tuple[str, str] | None = None):
        """Make the session, or bring it back with today's settings. Returns when the agent's tools are there. Can be repeated.
        `fork=(session, message id)`: the session is a copy of that one, up to the message and without it, or up to the end if the id is ""."""

    async def say(self, seat: Seat, id: str, text: str):
        "Wakes a silent agent, reaches a working one at its next step. An id (`msg_...`) said before is dropped."

    async def stop(self, seat: Seat):
        "End the turn now."

    async def leave(self, seat: Seat):
        "End its background commands without waking it, kill what is left of its processes, free memory. The session stays."

    async def background(self, seat: Seat) -> bool:
        "Does a command or a helper that a silent agent has started still run? Its end wakes the agent."

    async def cut(self, seat: Seat) -> list[tuple[str, dict, float]]:
        "Tool calls at the end of the history that never got an answer: name without the hand, arguments, time."

    def door(self, home: Path, session: str, live: bool) -> tuple[list[str], dict[str, str]]:
        "Command and variables to walk into a session from a terminal, from another process. Also when the run is no longer alive."

    def speak(self, home: Path, session: str, text: str):
        "What a human says to a session of a run that is alive, from another process."

    def page(self, home: Path, session: str) -> tuple[str, str, dict[str, str]]:
        "The same for a browser: address of the server, path of the page, headers to send along."


# Laid over the user's settings. Denied is what waits for a human, moves an agent or speaks to others past the run, and what outlives it
OURS = {"share": "disabled", "update": "disable", "snapshots": False, "default_agent": "build",
        "experimental": {"location_idle_timeout": False, "todo": True},
        "permissions": [{"action": a, "resource": "*", "effect": "deny"} for a in ("question", "opencode_session_*", "automation_*")]}
EVENTS = ["mcp.status.changed", "skill.updated", "plugin.updated", "form.created", "permission.asked", *("session." + e for e in (
    "created", "execution.started", "execution.succeeded", "execution.failed", "execution.interrupted", "inbox.enqueued", "inbox.delivered",
    "inbox.cancelled", "compaction.ended", "deleted", "step.started", "tool.input.started", "tool.called", "tool.success", "tool.failed", "text.ended",
    "retry.scheduled", "usage.updated"))]
FINAL = {"provider.auth": "setup", "provider.no-route": "setup", "provider.invalid-request": "request", "provider.content-filter": "request"}
BROKEN = (aiohttp.ClientError, OSError)
NOBODY = "This needs the word of a human, and none is here. Go on without it."
PATIENCE = 180_000  # ms without a sound from a model before it is asked again; OpenCode's own limit is 15 minutes
WEEK = 7 * 86_400_000


class OpenCode(Harness):
    """OpenCode 2.7 or newer: $TEEM_OPENCODE, or the `opencode` on the PATH.
    Agents have what the user has there: models, API keys, MCP servers, skills, plugins, instructions, permissions. It is read, never changed.
    `config` is laid over it, for example {"providers": {...}}. `ask` means no: nobody is there to answer.
    A login that OpenCode has to renew now and then ends in the run as it is: use OpenCode yourself, which renews it, and start the run again.
    """

    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def __repr__(self):  # the config may hold keys
        return f"OpenCode({digest(self.config)[:12]})"

    def door(self, home, session, live):
        d = _door(home)
        there = ["--server", d["url"]] if live else ["--standalone"]
        return [d["binary"], *there, "--session", session], {**_own(home), **d["env"], "OPENCODE_PASSWORD": d["password"]}

    def speak(self, home, session, text):
        d = _door(home)
        req = urllib.request.Request(f"{d['url']}/api/session/{session}/prompt", json.dumps({"text": text, "delivery": "steer"}).encode(),
                                     {"Authorization": aiohttp.encode_basic_auth("opencode", d["password"]), "Content-Type": "application/json"})
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30).close()

    def page(self, home, session):
        d = _door(home)
        return d["url"], f"/?session={session}", {"Authorization": aiohttp.encode_basic_auth("opencode", d["password"])}

    async def open(self, home, mark, heard):
        self._home, self._mark, self._heard = home.resolve(), mark, heard
        self._skills = self._home.parent.parent / "skills"
        self._seats: dict[str, Seat] = {}  # agent -> where it sits
        self._busy: set[str] = set()  # sessions in a turn
        self._said: dict[str, str] = {}  # message not read yet -> session
        self._calls: dict[tuple[str, str], str] = {}  # own tool calls going on: session, id -> tool
        self._boss: dict[str, str] = {}  # session of a helper -> that of the agent it works for
        self._spent: dict[str, tuple[int, float]] = {}  # session -> tokens, cost as last heard
        self._models: dict[str, str] = {}  # session -> the model that answers it
        self._chores: set[asyncio.Task] = set()
        self._locks, self._bells = defaultdict(asyncio.Lock), defaultdict(asyncio.Event)  # per folder
        self._doomed, self._broom = set(), asyncio.Lock()
        self._up, self._port, self._password = asyncio.Event(), 0, secrets.token_urlsafe(24)
        self._server = self._follower = None
        self._http = aiohttp.ClientSession(headers={"Authorization": aiohttp.encode_basic_auth("opencode", self._password)},
                                           connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=600))
        try:
            await asyncio.to_thread(_kill, {mark})
            for d in (self._home, self._home / "tmp", self._skills):
                d.mkdir(parents=True, exist_ok=True)
            self._home.chmod(0o700)
            await asyncio.to_thread(_users_plugins, self._home)
            self._binary = await asyncio.to_thread(self._find)
            (self._home / "defaults.json").unlink(missing_ok=True)  # from the last start: below it would be taken for what the user says
            await self._start()
            self._up.set()
            keys, search = await asyncio.to_thread(_users_keys, self._home)
            await self._give_keys(keys)
            while not (await self._api("GET", "/plugin"))["data"]:  # it has not read everything yet
                await asyncio.sleep(.1)
            said = [e.get("info", {}) for e in await self._api("GET", "/config")]
            slow = [p["id"] for p in (await self._api("GET", "/provider"))["data"] if "chunkTimeout" not in p.get("settings", {})]
            (self._home / "defaults.json").write_text(json.dumps({  # what the user leaves open. Read by every folder opened from now on
                "providers": {p: {"settings": {"chunkTimeout": PATIENCE, "headerTimeout": PATIENCE}} for p in slow},
                **({} if any("websearch" in i for i in said) else {"websearch": search})}))  # else a human is asked
            self._follower = asyncio.create_task(self._follow())
            self._follower.add_done_callback(lambda t: t.cancelled() or heard(Heard("", "broken", t.exception())))
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self._follower:
            self._follower.cancel()
            await asyncio.wait([self._follower])
        if self._server and self._server.returncode is None:
            self._server.stdin.close()  # so it takes its files in /tmp with it
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):  # Ctrl-C cuts only this short
                async with asyncio.timeout(3):
                    await self._server.wait()
        if self._server and self._server.returncode is None:
            self._server.kill()  # it alone, if the system does not let us look for the marks
        await asyncio.to_thread(_kill, {self._mark})
        if self._server:
            await self._server.wait()
        await self._http.close()

    async def enter(self, seat, fork=None):
        folder = str(seat.folder.resolve())
        skills = [self._link(s) for s in seat.skills]
        self._seats[seat.name] = seat  # from now on `leave` of somebody else keeps the folder loaded
        async with self._locks[folder]:
            if not Path(folder, ".git").exists():  # otherwise git and ignore rules of the folders above reach the agent
                await asyncio.to_thread(subprocess.run, ["git", "init", "-q", folder], check=True, capture_output=True)
            await self._api("PUT", f"/experimental/mcp/{seat.hand}", {"config": {
                "type": "remote", "url": seat.url, "oauth": False, "codemode": False,
                "timeout": {"startup": 120_000, "catalog": 120_000, "execution": WEEK}}}, **_at(folder))
            await self._equipped(seat, folder, skills)

        settings = {"title": seat.name, "permissions": await self._permissions(seat, folder, skills), "metadata": {"teem": seat.name}}
        model, new = _model(seat.model), not seat.session
        if fork:
            answer = await self._api("POST", f"/session/{fork[0]}/fork", {"before": fork[1] or None})
        else:  # with the id of a session that exists, this only returns it
            answer = await self._api("POST", "/session", {
                "id": seat.session or None, "location": {"directory": folder}, "model": model, **settings})
        session = answer["data"]
        seat.session, path = session["id"], f"/session/{session['id']}"
        self._spent.setdefault(seat.session, _spent(session))
        if session["location"]["directory"] != folder:  # the run's folder has moved
            await self._api("POST", f"{path}/move", {"directory": folder})
        if any(session.get(k) != v for k, v in settings.items()):
            await self._api("PATCH", path, settings)
        if model and session.get("model") != model:
            await self._api("POST", f"{path}/model", {"model": model})
        await self._give_environment(seat.session, seat.name)
        for helper in () if new else (await self._api("GET", "/session", parentID=seat.session, limit="1000"))["data"]:  # it may speak to them again
            self._boss[helper["id"]] = seat.session
            self._spent.setdefault(helper["id"], _spent(helper))
            await self._give_environment(helper["id"], seat.name)
        if new and "*" not in seat.tools:
            await self._know(seat.tools, seat.session, folder)
        entries = f"/experimental{path}/instructions/entries"
        old = {e["key"]: e["value"] for e in (await self._api("GET", entries))["data"]}
        for k, v in seat.rules.items():
            if old.pop(k, None) != v:
                await self._api("PUT", f"{entries}/{k}", {"value": v})
        for k in old:
            await self._api("DELETE", f"{entries}/{k}")
        self._seated(seat)

    async def say(self, seat, id, text):
        self._seated(seat)
        self._said[id] = seat.session
        await self._api("POST", f"/session/{seat.session}/prompt", {
            "id": id, "text": text, "delivery": "steer", "metadata": {"teem": True}})

    async def stop(self, seat):
        await self._api("POST", f"/session/{seat.session}/interrupt")

    async def leave(self, seat):
        folder = str(seat.folder.resolve())
        try:
            jobs = await self._jobs(seat)
            for j in jobs:
                await self._api("POST", f"/experimental/job/{j['id']}/cancel", quiet="true")
            if any(j["kind"] != "shell" for j in jobs):  # whatever `quiet` says, the end of these wakes the agent
                await asyncio.sleep(1)
                await self.stop(seat)
        finally:
            await self._sweep(f"{self._mark}/{seat.name}")
        async with self._locks[folder]:
            self._seats.pop(seat.name, None)
            if not any(s.folder == seat.folder for s in self._seats.values()):
                await self._api("DELETE", "/debug/location", **_at(folder))

    async def background(self, seat):
        return bool(await self._jobs(seat))

    async def cut(self, seat):
        last = (await self._api("GET", f"/session/{seat.session}/message", type="assistant", order="desc", limit="1"))["data"]
        return [(c["name"].removeprefix(seat.hand + "_"), c["state"]["input"], c["time"]["created"] / 1000)
                for m in last for c in m["content"] if c["type"] == "tool"
                and (c["state"]["status"] == "running" or c["state"].get("error", {}).get("type") == "aborted")]

    # Bringing an agent in

    def _seated(self, seat: Seat):
        if seat.name not in self._seats:
            raise HarnessError(f"{seat.name} has to enter again, the server is a new one")

    def _link(self, skill: Path) -> str:
        "Put a skill where the server looks, under a name of its own."
        skill = skill.expanduser().resolve()
        if not (skill / "SKILL.md").is_file():
            raise FileNotFoundError(f"{skill} is not a skill, it has no SKILL.md")
        name = f"teem-{skill.name}-{digest(str(skill))[:6]}"
        if not (self._skills / name).is_symlink():
            (self._skills / name).symlink_to(skill)
        return name

    async def _equipped(self, seat: Seat, folder: str, skills: list[str]):
        "Wait until the tools and skills are there: a turn that starts before would do without them."
        since = time.monotonic()
        for _ in range(60):
            self._bells[folder].clear()
            servers = {s["name"]: s["status"] for s in (await self._api("GET", "/mcp", **_at(folder)))["data"]}
            status = servers.get(seat.hand, {"status": "failed", "error": "the server was started again"})
            if status["status"] == "failed":  # saying the same address again would not try it again
                await self._api("DELETE", f"/experimental/mcp/{seat.hand}", **_at(folder))
                raise HarnessError(f"OpenCode cannot reach the tools of {seat.name}: {status['error']}")
            missing = set(skills)
            if skills:
                missing -= {s["id"] for s in (await self._api("GET", "/skill", **_at(folder)))["data"]}
            late = any(s["status"] == "pending" for s in servers.values()) and time.monotonic() < since + 20  # an MCP server of the user that hangs
            if status["status"] == "connected" and not missing and not late and (await self._api("GET", "/plugin", **_at(folder)))["data"]:
                return
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1):
                    await self._bells[folder].wait()
        if missing:
            raise ValueError(f"OpenCode does not accept these skills: {', '.join(missing)}. Is there a name and a description in SKILL.md?")
        raise HarnessError(f"the tools of {seat.name} do not get connected")

    async def _permissions(self, seat: Seat, folder: str, skills: list[str]) -> list[dict]:
        "On top of what OpenCode, the user and OURS say. The last rule that fits counts."
        rules = []
        if "*" not in seat.tools:
            said = [r for a in (await self._api("GET", "/agent", **_at(folder)))["data"] if a["id"] == "build" for r in a["permissions"]]
            rules += [("*", "*", "deny")]
            for t in (*seat.tools, "external_directory"):  # what is said about a tool stays true
                rules += [(t if whole else r["action"], r["resource"], r["effect"]) for r in said
                          if (whole := fnmatch.fnmatch(t, r["action"])) or fnmatch.fnmatch(r["action"], t)]
        rules += [("teem_*", "*", "deny"), (f"{seat.hand}_*", "*", "allow"), ("skill", "teem-*", "deny"), *(("skill", s, "allow") for s in skills)]
        return [{"action": a, "resource": r, "effect": e} for a, r, e in rules]

    async def _know(self, names: list[str], session: str, folder: str):
        "ValueError for a name that gives the agent nothing."
        parts = (await self._api("GET", f"/experimental/session/{session}/context/raw", includePrompt="true"))["data"]["parts"]
        there = [t["name"] for p in parts if p["slot"] == "tools" for t in json.loads(p["text"])]
        if odd := [n for n in names if not fnmatch.filter(there, n) and (n, "execute" in there) != ("webfetch", True)]:  # that is `fetch` inside of `execute`
            raise ValueError(f"OpenCode has no tool {', '.join(odd)} here. The names are the actions in https://opencode.ai/docs/permissions: "
                             "edit writes files too, and webfetch needs execute beside it")

    async def _give_environment(self, session: str, name: str):
        env = {k: v.encode(errors="replace").decode() for k, v in os.environ.items()}  # with a byte that is not UTF-8 there would be no shell at all
        await self._api("PUT", f"/session/{session}/environment", {"variables": {**env, "TEEM_MARK": f"{self._mark}/{name}"}})

    # Letting it go

    async def _jobs(self, seat: Seat) -> list[dict]:
        "Commands and helpers that still run, also those of its helpers. What died with an earlier server stays in this list for ever."
        jobs = (await self._api("GET", "/experimental/job", sessionID=seat.session, descendants="true", status="running"))["data"]
        return [j for j in jobs if j["time"]["started"] >= self._since]

    async def _sweep(self, mark: str):
        "Kill what carries this mark. Looking at all processes takes a while, so whoever comes meanwhile shares the next look."
        self._doomed.add(mark)
        async with self._broom:
            if mark in self._doomed:
                marks, self._doomed = self._doomed, set()
                await asyncio.to_thread(_kill, marks)

    # The server

    def _find(self) -> str:
        name = os.environ.get("TEEM_OPENCODE") or "opencode"
        if not (path := shutil.which(os.path.expanduser(name))):
            raise HarnessError(f"There is no OpenCode at {name}. Get it from https://opencode.ai or set TEEM_OPENCODE")
        env = {**os.environ, **_own(self._home)}
        p = subprocess.run([path, "--version"], check=False, env=env, capture_output=True, text=True)
        found = re.search(r"(\d+)\.(\d+)", p.stdout)
        if not found:
            raise HarnessError(f"`{path} --version` does not say its version: {(p.stderr or p.stdout).strip()[-600:] or p.returncode}")
        if (int(found[1]), int(found[2])) < (2, 7):
            raise HarnessError(f"OpenCode 2.7 or newer is needed, {path} is {p.stdout.strip()}. Try `opencode upgrade`")
        return path

    async def _start(self):
        log = self._home / "server.log"
        env = {k: v for k, v in os.environ.items() if k != "OPENCODE_DB"}
        settings = {"OPENCODE_CONFIG": os.environ.get("OPENCODE_CONFIG") or str(self._home / "defaults.json"),
                    "OPENCODE_CONFIG_CONTENT": json.dumps(_merge({**OURS, "skills": [str(self._skills)]}, self.config))}
        self._since = time.time() * 1000
        with open(log, "ab") as out:  # noqa: ASYNC230
            before = out.tell()
            self._server = await asyncio.create_subprocess_exec(
                self._binary, "serve", "--hostname", "127.0.0.1", "--port", str(self._port), "--stdio", cwd=self._home, start_new_session=True,
                stdin=subprocess.PIPE, stdout=out, stderr=out, env={  # with --stdio it ends when this pipe does, so also when this program is killed
                    **env, **_own(self._home), **settings, "TEEM_MARK": self._mark, "OPENCODE_PASSWORD": self._password,
                    "TMPDIR": str(self._home / "tmp"), "BUN_CONFIG_MAX_HTTP_REQUESTS": "20000"})
        until = time.monotonic() + 60
        # It says itself where it listens. On a port chosen by us somebody else on this machine could be first, and would be sent the keys
        while not (said := re.search(rb'"url": ?"http://127\.0\.0\.1:(\d+)"', _tail(log, before))):
            if self._server.returncode is not None or time.monotonic() > until:
                with contextlib.suppress(ProcessLookupError):
                    self._server.kill()
                self._port = 0  # the old one is taken
                raise HarnessError(f"OpenCode does not start, see {log}")
            await asyncio.sleep(.1)
        self._port = int(said[1])  # kept when it is started again, so that those who look at a session find it there
        door = self._home / "door.json"
        door.touch(mode=0o600)
        door.write_text(json.dumps({"url": f"http://127.0.0.1:{self._port}", "password": self._password, "binary": self._binary, "env": settings}))  # also keys may be in there
        await self._listen()

    async def _api(self, method: str, path: str, body: dict | None = None, **query) -> Any:
        try:
            async with asyncio.timeout(60):
                await self._up.wait()
            async with self._http.request(method, f"http://127.0.0.1:{self._port}/api{path}", json=body, params=query) as r:
                text = await r.text()
        except BROKEN as e:
            raise HarnessError(f"OpenCode does not answer ({type(e).__name__}), see {self._home / 'server.log'}") from None
        if r.status >= 300:
            raise HarnessError(f"OpenCode refused {method} {path}: {r.status} {text[:300]}")
        return json.loads(text) if text else None

    async def _give_keys(self, keys: dict[str, dict]):
        for c in (await self._api("GET", "/credential"))["data"]:  # from an earlier life
            await self._api("DELETE", f"/credential/{c['id']}")
        for name, value in keys.items():
            with contextlib.suppress(HarnessError):  # one it does not know. Whoever needs it will be told by the model's name
                await self._api("POST", "/credential", {"integrationID": name, "value": value})

    # What happens there

    async def _listen(self):
        "What happens from here on will be heard."
        self._events = await self._http.get(f"http://127.0.0.1:{self._port}/api/event", params=[("types", t) for t in EVENTS],
                                            timeout=aiohttp.ClientTimeout(total=None), read_bufsize=1 << 28)
        async for line in self._events.content:
            if line.startswith(b"data:"):  # server.connected
                return
        raise HarnessError("OpenCode tells no events")

    async def _follow(self):
        while True:
            try:
                line = await self._events.content.readline()
            except BROKEN:
                line = b""
            if line.startswith(b"data:"):
                self._hear(loads(line[5:]))
            elif not line:
                await self._again()

    async def _again(self):
        "The stream broke. Usually that means the server died: start it again."
        while True:
            try:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(1):
                        await self._server.wait()
                if self._server.returncode is None:
                    await self._listen()
                    return await self._catch_up()
                self._up.clear()
                for x in (self._seats, self._busy, self._said, self._calls):
                    x.clear()
                await self._start()
                break
            except (HarnessError, *BROKEN):
                await asyncio.sleep(1)
        self._up.set()
        self._heard(Heard("", "lost"))

    async def _catch_up(self):
        "Tell what was missed while nobody listened: messages read, turns begun and ended."
        for s in set(self._said.values()):
            waiting = {m["id"] for m in (await self._api("GET", f"/session/{s}/inbox"))["data"]}
            for id in [i for i, x in self._said.items() if x == s and i not in waiting]:
                self._took(s, id)
        active = (await self._api("GET", "/session/active"))["data"]
        for s in active.keys() - self._busy:
            self._began(s)
        for s in self._busy - active.keys():
            how = (await self._api("GET", f"/session/{s}"))["data"].get("outcome")
            self._ended(s, {"failed": "failed", "interrupted": "stopped"}.get(how, "silent"),
                        {"message": "the turn failed", "final": ""} if how == "failed" else None)

    def _later(self, work):
        "A small answer to something heard. If it fails, the session is gone or tells it itself."
        self._chores.add(t := asyncio.create_task(work))
        t.add_done_callback(lambda t: self._chores.discard(t) or t.cancelled() or t.exception())

    def _began(self, session: str):
        self._busy.add(session)
        self._heard(Heard(session, "started"))

    def _took(self, session: str, id: str):
        self._said.pop(id, None)
        self._heard(Heard(session, "took", id))

    def _ended(self, session: str, how: str, data: dict | None = None):
        if session in self._busy:  # otherwise it was told already
            self._busy.discard(session)
            self._calls = {k: v for k, v in self._calls.items() if k[0] != session}
            self._heard(Heard(session, how, data))

    def _hear(self, event: dict):
        d = event["data"]
        s = d.get("sessionID", "")
        agent = self._boss.get(s, s)  # what helpers do and cost is told as the agent's own
        match event["type"].removeprefix("session."):
            case "mcp.status.changed" | "skill.updated" | "plugin.updated":
                self._bells[event["location"]["directory"]].set()
            case "created" if "parentID" in d:
                self._boss[s], self._spent[s] = self._boss.get(d["parentID"], d["parentID"]), (0, 0)
                self._later(self._give_environment(s, d.get("metadata", {}).get("teem", "")))
            case "form.created":
                self._later(self._api("DELETE", f"/session/{d['form']['sessionID']}/form/{d['form']['id']}", message=NOBODY, **_at(event["location"]["directory"])))
            case "permission.asked":
                self._later(self._api("POST", f"/session/{s}/permission/{d['id']}/reply", {"decision": "reject", "message": NOBODY}))
            case "execution.started":
                self._began(s)
            case "execution.succeeded":
                self._ended(s, "silent")
            case "execution.interrupted" if d["reason"] == "user":
                self._ended(s, "stopped")
            case "execution.interrupted":
                self._ended(s, "failed", {"message": f"OpenCode ended the turn: {d['reason']}", "final": ""})
            case "execution.failed":
                e = d["error"]
                self._ended(s, "failed", {"message": e["message"],
                                         "final": "request" if e.get("status") == 403 else FINAL.get(e["type"], "")})
            case "inbox.enqueued":
                said = d["item"].get("payload", {})
                if d["item"]["type"] == "user" and not said.get("metadata", {}).get("teem"):
                    self._said[d["inboxID"]] = s
                    self._heard(Heard(s, "human", {"id": d["inboxID"], "text": said["text"]}))
            case "inbox.delivered" | "inbox.cancelled":
                self._took(s, d["inboxID"])
            case "compaction.ended":
                self._heard(Heard(s, "shortened"))
            case "deleted":
                self._busy.discard(s)
                self._said = {id: x for id, x in self._said.items() if x != s}
                self._heard(Heard(s, "lost"))
            case "step.started":
                m = d["model"]
                self._models[s] = f"{m['providerID']}/{m['id']}" + (f"#{m['variant']}" if m.get("variant") else "")
            case "tool.input.started":
                if not d["name"].startswith("teem_"):
                    self._calls[s, d["id"]] = d["name"]
            case "tool.called":
                if name := self._calls.get((s, d["id"])):
                    self._heard(Heard(agent, "tool", {"name": name, "input": d["input"]}))
            case "tool.success" | "tool.failed" as how:
                if name := self._calls.pop((s, d["id"]), ""):
                    self._heard(Heard(agent, "tool_done", {"name": name, "error": d["error"]["message"] if how == "tool.failed" else ""}))
            case "text.ended":
                self._heard(Heard(s, "text", d["text"]))
            case "retry.scheduled":
                self._heard(Heard(agent, "retry", d["error"]["message"]))
            case "usage.updated":
                tokens, cost = _spent(d)
                before, self._spent[s] = self._spent.get(s, (tokens, cost)), (tokens, cost)
                self._heard(Heard(agent, "usage", {"tokens": tokens - before[0], "cost": cost - before[1], "model": self._models.get(agent, "")}))


def _door(home: Path) -> dict[str, str]:
    try:
        return json.loads((home / "door.json").read_text())
    except FileNotFoundError:
        raise HarnessError("OpenCode has never run here") from None


def _at(folder: str) -> dict[str, str]:
    return {"location[directory]": folder}


def _model(name: str) -> dict | None:
    "provider/model#variant"
    provider, _, rest = name.partition("/")
    model, _, variant = rest.partition("#")
    return {"id": model, "providerID": provider, "variant": variant or "default"} if name else None


def _tail(file: Path, start: int) -> bytes:
    with open(file, "rb") as f:
        f.seek(start)
        return f.read()


def _spent(d: dict) -> tuple[int, float]:
    t = d["tokens"]
    return t["input"] + t["output"] + t["reasoning"] + t["cache"]["write"], d["cost"]


def _merge(a, b):
    "The way OpenCode does it with its files: lists are put together."
    if isinstance(a, dict) and isinstance(b, dict):
        return {**a, **{k: _merge(a[k], v) if k in a else v for k, v in b.items()}}
    return [*a, *b] if isinstance(a, list) and isinstance(b, list) else b


def _own(home: Path) -> dict[str, str]:
    "Variables that keep the sessions of a run away from the user's. The settings are the user's."
    return {"XDG_DATA_HOME": f"{home}/.local/share", "XDG_STATE_HOME": f"{home}/.local/state", "XDG_CACHE_HOME": f"{home}/.cache",
            "OPENCODE_DISABLE_AUTOUPDATE": "1"}


def _users_keys(home: Path) -> tuple[dict[str, dict], Any]:
    """The user's stored API keys and logins, and what they have answered to where OpenCode may search the web, or not at all.
    The token that renews a login may be good for one use only, and that one is for the user's own OpenCode."""
    folder = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").absolute() / "opencode"
    there, copy = folder / "opencode.db", home / "user.db"
    try:
        if (wal := folder / "opencode.db-wal").is_file() and wal.stat().st_size:  # OpenCode is open. To read beside it would change its files
            shutil.copyfile(there, copy)
            shutil.copyfile(wal, home / "user.db-wal")
            at = copy.as_uri()
        else:
            at = f"{there.as_uri()}?mode=ro&immutable=1" if there.is_file() else "file::memory:"
        with contextlib.closing(sqlite3.connect(at, uri=True)) as db:
            search: Any = {"provider": "random"}
            with contextlib.suppress(sqlite3.Error):
                for v, in db.execute("select value from kv where key='websearch:provider'"):
                    search = json.loads(v) and {"provider": json.loads(v)}
            try:
                found = {name: json.loads(v) for name, v in db.execute("select integration_id, value from credential where active")}
                return {name: {**v, "refresh": "", "expires": 0} if v["type"] == "oauth" else v for name, v in found.items()}, search
            except sqlite3.Error:  # an older OpenCode, which kept them in a file
                old = json.loads((folder / "auth.json").read_text()) if (folder / "auth.json").is_file() else {}
                return {name: {"type": "key", "key": v["key"]} for name, v in old.items() if v.get("type") == "api"}, search
    finally:
        for f in home.glob("user.db*"):
            f.unlink()


def _users_plugins(home: Path):
    """What the user has installed is not installed again by every run. A copy, because the server puts newer versions beside the old ones.
    It takes no space: files are linked, and nobody writes into one that is installed."""
    def link(a, b):
        try:
            os.link(a, b)
        except OSError:  # on another disk
            shutil.copy2(a, b)

    theirs = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "opencode/npm"
    ours = home / ".cache/opencode/npm"
    if theirs.is_dir() and not ours.exists():
        shutil.rmtree(new := ours.with_name("npm.new"), ignore_errors=True)
        with contextlib.suppress(shutil.Error):  # the user's OpenCode may be at work in there
            shutil.copytree(theirs, new, symlinks=True, copy_function=link)
        new.rename(ours)


def _kill(marks: set[str]):
    "Kill every process that carries one of these marks, or one below it, until a look finds none."
    for _ in range(100):
        found = False
        for p in psutil.process_iter():
            with contextlib.suppress(psutil.Error, OSError):  # gone, or somebody else's
                mark = p.environ().get("TEEM_MARK", "")
                if mark in marks or mark.split("/")[0] in marks:
                    p.kill()
                    found = True
        if not found:
            return
        time.sleep(.05)
