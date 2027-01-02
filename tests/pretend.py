"""A pretend harness: no server and no model, but the rules of the real one.

Tests write `brain(turn) -> str | Call | list[Call]`, sync or async. Sessions are JSON files under home, so they are still there
after a kill. The tools of the run are really called, over HTTP.
"""
import asyncio
import contextvars
import copy
import inspect
import json
import os
import random
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import fake
from fake import Call

import teem
from teem import look
from teem.harness import Harness, HarnessError, Heard
from teem.store import Store

OWN = ["read", "glob", "grep", "edit", "shell", "websearch", "skill"]
brains: dict[str, Callable] = {}  # by name, so that a restarted process finds them again


class TurnFailed(Exception):
    "Raised by a brain: the turn ends like this instead of with an answer."

    def __init__(self, message: str, type: str = "provider.transport", final: str = ""):
        super().__init__(message)
        self.data = {"type": type, "message": message, "final": final}


@dataclass
class Turn(fake.Turn):
    name: str = ""
    folder: Path = Path()

    @property
    def heard(self) -> str:
        "Everything that was ever said to the agent."
        return "\n".join(self.users)

    def answers(self, tool: str) -> list[str]:
        "What the calls of this tool were answered in the whole session, oldest first."
        blocks = [b for m in self.messages for b in m["content"]]
        got = {b["tool_use_id"]: b["content"] for b in blocks if b["type"] == "tool_result"}
        return [got[b["id"]] for b in blocks if b["type"] == "tool_use" and b["id"] in got and f"_{b['name']}".endswith(f"_{tool}")]


@dataclass
class Session:
    id: str
    name: str
    folder: str
    messages: list = field(default_factory=list)
    inbox: list = field(default_factory=list)  # (id, text) not read yet
    seen: list = field(default_factory=list)
    uses: int = 0

    @property
    def unanswered(self) -> list[dict]:
        "Tool calls at the end of the history. The message that collects the answers is always there."
        if len(self.messages) < 2:
            return []
        asked, got = self.messages[-2:]
        done = {b.get("tool_use_id") for b in got["content"]}
        return [b for b in asked["content"] if b["type"] == "tool_use" and b["id"] not in done]

    def answer(self, use: dict, text: str):
        self.messages[-1]["content"].append({"type": "tool_result", "tool_use_id": use["id"], "content": text})


@dataclass
class Pretend(Harness):
    """`think` and `lag` are the longest time a step takes and an event is late, in seconds.
    `happened` is everything that went to and fro: (kind, agent, data)."""

    brain: Callable | str = ""
    seed: int = 0
    think: float = .005
    lag: float = .005
    happened: list = field(default_factory=list, init=False, repr=False)
    bad_says: list = field(default_factory=list, init=False, repr=False)  # "before", "after": how the next ones fail
    peak: int = field(default=0, init=False, repr=False)  # most agents thinking at once, those inside a tool left out

    def __post_init__(self):
        if callable(self.brain):
            name = f"{self.brain.__module__}.{self.brain.__qualname__}"
            brains[name], self.brain = self.brain, name
        self._seats, self._turns = {}, {}  # by session: seat, task

    def plays(self, brain: Callable) -> Callable:
        "A new story: this brain from now on, and an empty record."
        brains[self.brain], self.peak = brain, 0
        self.happened.clear()
        self.bad_says.clear()
        return brain

    def count(self, kind: str, name: str = "") -> int:
        return sum(k == kind and name in ("", n) for k, n, _ in self.happened)

    @property
    def working(self) -> list[str]:
        "Agents in a turn."
        return [self._sessions[i].name for i in self._turns]

    @property
    def seated(self) -> list[str]:
        return [self._sessions[i].name for i in self._seats]

    # what the run asks for

    async def open(self, home, mark, heard):
        self._note("open")
        self._loop, self._context, self._heard = asyncio.get_running_loop(), contextvars.copy_context(), heard
        self._random, self._due, self._down, self._thinking = random.Random(self.seed), 0.0, False, 0
        self._kept = home / "sessions"
        self._kept.mkdir(parents=True, exist_ok=True)
        self._sessions = {f.stem: Session(**json.loads(f.read_text())) for f in sorted(self._kept.glob("*.json"))}
        self._owner = {id: s.id for s in self._sessions.values() for id in s.seen}
        self._behind, self._calls = {}, set()  # session -> tasks of its background commands, tool calls under way
        self._hands, self._lists = {}, {}  # (folder, hand) -> url, url -> tools
        no_limit = {"connector": aiohttp.TCPConnector(limit=0, force_close=True), "timeout": aiohttp.ClientTimeout(total=None)}
        self._http = aiohttp.ClientSession(**no_limit)

    async def close(self):
        self._heard = None
        doomed = [*self._turns.values(), *self._calls, *(t for ts in self._behind.values() for t in ts)]
        for t in doomed:
            t.cancel()
        self._turns, self._seats = {}, {}
        await asyncio.gather(*doomed, return_exceptions=True)
        await self._http.close()

    async def enter(self, seat, fork=None):
        self._note("enter", seat.name, fork)
        await self._way()
        assert seat.folder.is_dir(), f"{seat.folder} does not exist"
        if odd := set(seat.tools) - {*OWN, "write", "*"}:
            raise ValueError(f"no such tool: {', '.join(sorted(odd))}")
        if seat.url not in self._lists:  # remembered by address, also when the server dies: a list that changes behind it is not noticed
            who = {"name": "pretend", "version": "1"}
            await self._ask(seat.url, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=who)
            listed = await self._ask(seat.url, "tools/list")
            self._lists[seat.url] = {t["name"]: t for t in listed["tools"]}
        await self._way()
        if not seat.session:
            past = self._before(*fork) if fork else ()
            s = Session(f"ses_{len(self._sessions) + 1:05d}_{seat.name}", seat.name, str(seat.folder), *past)
            self._sessions[s.id], seat.session = s, s.id
            self._save(s)
        self._session(seat)
        self._hands[seat.folder, seat.hand] = seat.url  # belongs to the folder: whoever comes last decides
        self._seats[seat.session] = seat

    async def say(self, seat, id, text):
        self._note("say", seat.name, text)
        await self._way()
        bad = self.bad_says.pop(0) if self.bad_says else ""
        if bad == "before":
            raise HarnessError("the message did not arrive")
        if seat.session not in self._seats:
            raise HarnessError(f"{seat.name} is not seated")
        self._put(self._session(seat), id, text)
        await self._way()
        if bad == "after":
            raise HarnessError("the message arrived, the answer to it did not")

    async def stop(self, seat):
        self._note("stop", seat.name)
        await self._way()
        self._halt(self._session(seat))

    async def leave(self, seat):
        self._note("leave", seat.name)
        await self._way()
        if self._seats.pop(seat.session, None):
            self._halt(self._session(seat))
            for t in self._behind.pop(seat.session, ()):
                t.cancel()

    async def background(self, seat) -> bool:
        await self._way()
        return bool(self._behind.get(seat.session))

    async def cut(self, seat):
        await self._way()
        return [(u["name"].removeprefix(f"{seat.hand}_"), u["input"], u["at"]) for u in self._session(seat).unanswered]

    # what a human or bad luck does

    def human(self, who: str, text: str):
        "A human speaks to an agent, given by name or session."
        s = self._find(who)
        assert s.id in self._seats, f"{who} is not there"
        id = f"human_{s.id}_{len(s.seen)}"
        self._hear(s, "human", {"id": id, "text": text})
        self._put(s, id, text)

    def human_stop(self, who: str):
        self._halt(self._find(who))

    def human_deletes(self, who: str):
        "The whole conversation. Its message ids are free again."
        s = self._find(who)
        self._halt(s)
        self._seats.pop(s.id)
        self._sessions.pop(s.id)
        self._owner = {k: v for k, v in self._owner.items() if v != s.id}
        self._hear(s, "lost")

    def server_dies(self):
        "The server is gone and comes back at once. Nobody is seated any more and nothing goes on by itself."
        self._note("dies")
        self._down = True
        for t in [*self._turns.values(), *(t for ts in self._behind.values() for t in ts)]:
            t.cancel()
        for d in (self._turns, self._behind, self._seats, self._hands):
            d.clear()
        self._loop.call_later(.02, self._revive)

    def _revive(self):
        self._down = False
        self._hear(None, "lost")

    # inside

    def _find(self, who) -> Session:
        return next(s for s in reversed(self._sessions.values()) if who in (s.name, s.id))

    def _session(self, seat) -> Session:
        if seat.session not in self._sessions:
            raise HarnessError(f"there is no session {seat.session}")
        return self._sessions[seat.session]

    def _before(self, session, id):
        old = self._sessions[session]
        messages = copy.deepcopy(old.messages)  # the other one may be in the middle of a tool
        if not id:
            return messages, [], [], old.uses
        if id not in old.seen:
            raise HarnessError(f"there is no message {id} in {session}")
        upto = next((i for i, m in enumerate(messages) if m.get("id") == id), len(messages))
        return messages[:upto], [], [], old.uses

    async def _way(self):
        "To the server or back."
        await asyncio.sleep(self._random.uniform(0, self.lag))
        if self._down:
            raise HarnessError("the server is down")

    def _task(self, coro) -> asyncio.Task:
        "Not create_task(): what goes on in a server is no branch of the flow."
        return asyncio.Task(coro, loop=self._loop)

    def _note(self, kind, name="", data=None):
        self.happened.append((kind, name, data))

    def _hear(self, s, kind, data=None):
        "Events come in order, but late."
        self._due = max(self._due + 1e-6, self._loop.time() + self._random.uniform(0, self.lag))
        self._loop.call_at(self._due, self._deliver, s, kind, data, context=self._context)

    def _deliver(self, s, kind, data):
        if self._heard:
            self._note(kind, s.name if s else "", data)
            self._heard(Heard(s.id if s else "", kind, data))

    def _save(self, s):
        new = self._kept / f"{s.id}.new"
        new.write_text(json.dumps(vars(s)))
        os.replace(new, self._kept / f"{s.id}.json")

    def _put(self, s, id, text):
        "An id is good for one message on the whole server. Coming again it is dropped and wakes nobody."
        if self._owner.setdefault(id, s.id) != s.id:
            raise HarnessError(f"the message {id} is already in another session")
        if id not in s.seen:
            s.seen.append(id)
            s.inbox.append((id, text))
            self._save(s)
            self._wake(s)

    def _wake(self, s):
        if s.id not in self._turns:
            self._turns[s.id] = self._task(self._turn(s))

    def _halt(self, s):
        if t := self._turns.pop(s.id, None):
            t.cancel()
            self._hear(s, "stopped")

    async def _turn(self, s):
        self._hear(s, "started")
        for use in s.unanswered:
            s.answer(use, f"Tool execution interrupted: {use['name']}")
        end, data = "silent", None
        try:
            while await self._step(s):
                pass
        except TurnFailed as e:
            end, data = "failed", e.data
        except Exception as e:
            end, data = "failed", {"type": "test", "message": f"the brain of the test broke: {e!r}", "final": "setup"}
        del self._turns[s.id]
        self._hear(s, end, data)

    async def _step(self, s) -> bool:
        "One answer of the model with the tool calls in it. True if the turn goes on."
        for id, text in s.inbox:
            s.messages.append({"role": "user", "id": id, "content": [{"type": "text", "text": text}]})
            self._hear(s, "took", id)
        s.inbox.clear()
        self._save(s)
        seat = self._seats[s.id]
        url = self._hands[seat.folder, seat.hand]
        tools = {n: {} for n in (OWN if "*" in seat.tools else seat.tools)} | {f"{seat.hand}_{n}": t for n, t in self._lists[url].items()}
        self._thinking += 1
        self.peak = max(self.peak, self._thinking)
        try:
            # No model answers before the news that it has read something has arrived.
            await asyncio.sleep(1.1 * self.lag + self._random.uniform(0, self.think))
            said = brains[self.brain](Turn(seat.model, "\n\n".join(seat.rules.values()), list(s.messages), tools, s.name, seat.folder))
            if inspect.isawaitable(said):
                said = await said
        finally:
            self._thinking -= 1
        calls = [said] if isinstance(said, Call) else said if isinstance(said, list) else []
        if not calls:
            s.messages.append({"role": "assistant", "content": [{"type": "text", "text": str(said or "ok")}]})
            self._hear(s, "text", str(said or "ok"))
            self._hear(s, "usage", {"tokens": 10, "cost": .01, "model": seat.model})
            self._save(s)
            return bool(s.inbox)
        uses = []
        for c in calls:
            s.uses += 1
            name = next((n for n in tools if f"_{n}".endswith(f"_{c.tool}")), c.tool)
            uses.append({"type": "tool_use", "id": f"toolu_{s.uses}", "n": s.uses, "name": name, "input": c.args, "at": time.time()})
        s.messages += [{"role": "assistant", "content": uses}, {"role": "user", "content": []}]
        self._save(s)
        await asyncio.gather(*(self._task(self._use(s, use, url, seat.hand, tools)) for use in uses))
        self._hear(s, "usage", {"tokens": 10, "cost": .01, "model": seat.model})
        return True

    async def _use(self, s, use, url, hand, tools):
        name = use["name"]
        if name not in tools:
            text = f"No tool named {name} is currently available"
        elif name in OWN:
            text = self._own(s, name, use["input"])
        else:
            meta = {"ai.opencode/sessionID": s.id, "progressToken": use["n"]}  # as in the real one, n is the same in many sessions
            what = {"name": name.removeprefix(f"{hand}_"), "arguments": use["input"], "_meta": meta}
            call = self._task(self._call(url, use["n"], what))
            self._calls.add(call)
            call.add_done_callback(self._calls.discard)
            try:
                got = await asyncio.shield(call)  # goes on when the turn is interrupted
                text = "".join(b.get("text", "") for b in got["content"])
            except HarnessError as e:
                text = str(e)
        s.answer(use, text)
        self._save(s)

    async def _call(self, url, n, what):
        "Once it is sent it arrives, even if the server is dead by then."
        await asyncio.sleep(self._random.uniform(0, self.lag))
        return await self._ask(url, "tools/call", n, **what)

    def _own(self, s, name, args) -> str:
        "`shell` with {seconds} is a long command: it moves to the background and wakes the agent when it is over."
        self._hear(s, "tool", {"name": name, "input": args})
        if name == "shell":
            self._behind.setdefault(s.id, set()).add(self._task(self._command(s, args["seconds"])))
        self._hear(s, "tool_done", {"name": name, "error": ""})
        return "It runs in the background. You will be told when it is over." if name == "shell" else "ok"

    async def _command(self, s, seconds):
        await asyncio.sleep(seconds)
        self._behind[s.id].discard(asyncio.current_task())
        self._put(s, f"own_{s.id}_{len(s.seen)}", "<background-result>over</background-result>")

    async def _ask(self, url, method, id=1, **params) -> dict:
        "MCP over HTTP."
        try:
            async with self._http.post(url, json={"jsonrpc": "2.0", "id": id, "method": method, "params": params}) as r:
                answer = await r.json()
        except aiohttp.ClientError as e:
            raise HarnessError(f"{method}: {e}") from None
        if "error" in answer:
            raise HarnessError(answer["error"]["message"])
        return answer["result"]


# for tests

class Hands(teem.Shared):
    "People who work for you."

    def __init__(self, kind: type[teem.Agent], task: str = "do"):
        self.jobs, self._kind, self._task = [], kind, task

    @teem.tool
    def give(self, what: str):
        "Somebody new does this."
        self.jobs.append(teem.start(getattr(self._kind(), self._task), what))

    @teem.tool
    def stop(self):
        "End the last one."
        teem.stop(self.jobs[-1])



def submit(task: str, result=None) -> Call:
    return Call(f"submit_{task}", {} if result is None else {"result": result})


class _Late(SystemExit):
    "Not stopped by asyncio, unlike ordinary exceptions."


def go(flow, folder=None, at_once=32, limit=30):
    "teem.run, but one that hangs is an error."
    def late(*_):
        raise _Late

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, limit, 5)
    try:
        return teem.run(flow, folder=folder, at_once=at_once)
    except _Late:
        raise TimeoutError(f"still running after {limit} s: {rows(folder, 'select name, state from agents') if folder else ''}") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


async def until(true: Callable, limit: float = 20):
    end = time.perf_counter() + limit
    while not true():
        if time.perf_counter() > end:
            raise TimeoutError(f"never came: {inspect.getsource(true).strip()}")
        await asyncio.sleep(.01)


def rows(folder, sql: str, *a) -> list[dict]:
    "What the store of a run says, also while it runs."
    store = Store(Path(folder) / "run.db")
    try:
        return [dict(r) for r in store.all(sql, *a)]
    finally:
        store.close()


def state(folder, name: str) -> str:
    return next((r["state"] for r in rows(folder, "select state from agents where name=?", name)), "")


def seen(folder) -> dict[str, list[Turn]]:
    "What the agents of a run have in their sessions, for looking at it from another process."
    found = {}
    for f in sorted(Path(folder, "home").rglob("ses_*.json")):
        s = Session(**json.loads(f.read_text()))
        found.setdefault(s.name, []).append(Turn("", "", s.messages, {}, s.name, Path(s.folder)))
    return found


def settled(folder):
    "Nothing is left hanging: everybody idle, nothing unsaid, whoever joined has left."
    agents = look(folder).agents  # without those that the flow no longer asks for: the program may have been cut while it spoke to them
    assert [(a.name, a.state) for a in agents if a.state not in ("done", "gaveup", "paused", "dropped")] == []
    unsaid = rows(folder, "select agent, text from messages where state != 'sent' and kind != 'tell'")
    assert [m for m in unsaid if m["agent"] in {a.name for a in agents}] == []  # what is told too late waits for the next task
    assert [c for c in rows(folder, "select id, joined from calls") if json.loads(c["joined"])] == []
