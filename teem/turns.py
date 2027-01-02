"""What goes on between the agents and the program they live in: turns, slots, messages, tools, and the end of a call."""
import asyncio
import contextlib
import heapq
import inspect
import json
import sys
import time
import traceback
import typing
from collections.abc import Callable
from pathlib import Path

from . import now
from .agent import Agent, GaveUp, Principle, Task
from .harness import Harness, HarnessError, Heard, Seat
from .shared import Shared, Step, owning
from .values import Spec, Who, digest, dumps, show

if typing.TYPE_CHECKING:
    from .run import Run, scope

PAUSES = (60, 120, 300, 600)  # after failed turns; the harness itself has already tried for a while
REFUSALS = 10  # so often in a row the checks may refuse before the agent has given up
SILENCE = 60  # how long an agent may go on talking after its call is closed
QUIET = 600  # nobody has worked for this long: remind those who wait
STUCK = 30  # the same, if nothing goes on that could wake them
TICK = 5
OWN = "for its own command"
STILL = ("waiting", "asking", "held")  # states in which an agent is left alone

SHORTENED = "Your conversation had become too long and was summed up. This is your task, word for word:\n\n"
GO_ON = """You were interrupted by a restart. Your task is the same, but what you hold or know through your tools may have changed.
Commands and helpers of yours that were still running have been ended. Look again where it matters, then go on."""
REMIND = """You ended your turn without delivering anything, so your task is still open.
Deliver with {hand}_submit_{task}. If it cannot be done, call {hand}_give_up with the reason. If you wait for others, call {hand}_wait."""
NOBODY = """Nobody has worked for {seconds} seconds, so what you wait for may never come.
If you can go on without it, do. If your task cannot be done, call {hand}_give_up with the reason. If it is right to wait, call {hand}_wait again."""
YOU = """You are {name}.{who}

You are one of several agents that work at the same time, each in a conversation of its own. Nobody reads what you write here. What counts is what you submit;
others learn only that, and what you put into what you share with them.
Your folder is {folder}. Keep your files there.
Never sleep or poll to wait for somebody: call {hand}_wait and end your turn, you will be woken when there is news."""


class Call:
    "One `await agent.task(...)` that is open in this run."

    def __init__(self, row, agent: Agent, task: Task, args: dict, uses: list[Shared], where: "scope | None"):
        self.id, self.agent, self.task, self.args, self.uses, self.scope = row["id"], agent, task, args, uses, where
        self.awaited = row["root"].startswith("tool:")  # an agent at work cannot go on without it
        self.born = None  # when its work was new to others. 0: not yet, the flow has gone on without it
        self.refused = 0  # how often the checks have said no
        self.live = self.paused = self.ready = False
        self.person: Person | None = None  # who does it
        self.hands: dict[str, tuple] = {}
        self.joined: dict[str, str] = {}
        self.finished = asyncio.get_running_loop().create_future()
        self.finished.add_done_callback(lambda f: f.cancelled() or f.exception())


class Person:
    "An agent as the run sees it. Only `drive` talks to the harness about it; everybody else sets flags and rings the bell."

    def __init__(self, row):
        self.name, self.folder, self.session = row["name"], now.running().folder / row["folder"], row["session"]
        self.note = self.why = row["note"]  # shown to people; why: what it waits for or asks, in its own words
        self.state = "working" if row["note"] == OWN else row["state"]  # its own command has died with the last run
        self.fork = json.loads(row["fork"]) if row["fork"] else None
        self.call: Call | None = None
        self.end: asyncio.Task | None = None  # the last thing it has to do
        self.harness: Harness | None = None
        self.seat: Seat | None = None
        self.lock, self.bell, self.slot = asyncio.Lock(), asyncio.Event(), asyncio.Event()
        self.queue = 0  # calls that wait for this one to wind down
        self.wants = self.busy = self.seated = False
        self.mood = ""  # waiting, asking, held: why it is silent
        self.unheard: set[str] = set()  # said, but not yet read by the model
        self.tools: set[asyncio.Task] = set()
        self.away = 0  # how many of its tools run without its slot
        self.nags = self.fails = self.errors = self.refusals = 0
        self.retry = 0.0
        self.heard = time.monotonic()

    @property
    def inputs(self) -> dict:
        return self.call.args if self.call else {}


class Slots:
    "Who may run a turn. Counted per agent, so taking or giving twice is harmless."

    def __init__(self, free: int):
        self.free, self._line = free, []

    def take(self, p: Person):
        p.wants = False
        if not p.slot.is_set():
            p.slot.set()
            self.free -= 1  # may fall below 0: a human woke somebody
        p.bell.set()

    def give(self, p: Person):
        p.wants = False
        p.bell.set()  # who has lost its place in the line has to look again
        if p.slot.is_set():
            p.slot.clear()
            self.free += 1
            self._deal()

    def want(self, p: Person):
        if not p.wants and not p.slot.is_set():
            p.wants = True
            heapq.heappush(self._line, (not p.call.awaited, p.call.id, p))
            self._deal()

    def _deal(self):
        while self.free > 0 and self._line:
            p = heapq.heappop(self._line)[-1]
            if p.wants:
                self.take(p)


class Turns:
    def __init__(self, run: "Run", at_once: int):
        self.run, self.store, self.slots = run, run.store, Slots(at_once)
        self.people: dict[str, Person] = {}
        self.sessions: dict[str, Person] = {}
        self.worked = time.monotonic()  # when somebody was last seen working
        self.reminded = 0  # how often in a row those who wait were reminded because nobody worked
        self.leaving: dict[str, list[asyncio.Task]] = {}  # object -> its lost users, who are being seen off
        self.swept: set[str] = set()  # objects for which that has been done

    def see_off(self, s: Shared, which: str) -> list[asyncio.Task]:
        "`left` for those who used this object when the run was killed, and are not at it now."
        return [self.run.spawn(self._left(r["agent"], r["id"], [s]), self.run._about(r["agent"]))
                for r in self.store.all(f"select id, agent, joined from calls where joined!='{{}}' and {which}")
                if s._id in json.loads(r["joined"]) and r["id"] not in self.run.rows.taken]

    # People and messages

    def person(self, name: str) -> Person:
        p = self.people.get(name)
        if not p:
            row = self.store.one("select * from agents where name=?", name)
            if not row:
                raise ValueError(f"there is no agent called {name}")
            p = self.people[name] = Person(row)
        return p

    def unsaid(self, p: Person) -> list:
        "What it has to hear now. What belongs to another call waits until that is taken up again."
        return self.store.all("select * from messages where agent=? and state!='sent' and (call is null or call=?) order by n", p.name, p.call.id)

    def put(self, name: str, call: int | None, kind: str, text: str, sender: str = ""):
        "Queue a message. The caller rings the bell once it is committed."
        with self.store.together():
            n = self.store.add("messages", agent=name, call=call, sender=sender, kind=kind, text=text, made=time.time())
            self.store.db.execute("update messages set id=? where n=?", (f"msg_{n:08d}", n))

    def tell(self, name: str, parts) -> bool:
        if name == "flow":
            return False
        if not name:
            raise ValueError("nobody is there to hear it: this agent has not been given a task yet")
        p, me = self.person(name), now.CALLER.get()
        self.put(name, None, "tell", "\n".join(show(x, p.folder) for x in parts), sender=me if me and me != name else "")
        step = now.STEP.get()
        step.after.append(p.bell.set) if step else p.bell.set()
        return bool(p.call and p.call.live or p.queue)

    def state(self, p: Person, state: str, note: str = ""):
        note = note or (p.why if state == p.mood else "")
        if (state, note) != (p.state, p.note):
            p.state, p.note = state, note
            with self.store.together():
                if state == "working" and p.call and p.call.live:
                    self.run.rows.touch(self.run.rows.things(p.call.id, bool(p.call.uses), p.call.agent.folder))
                self.store.set("agents", p.name, state=state, note=note, since=time.time(), heard=time.time())
                self.store.event("state", p.name, state=state, **({"note": note} if note else {}))
            if state == "trouble" and not any(q.state == "trouble" for q in self.people.values() if q is not p):  # one line for all of them
                with contextlib.suppress(OSError):  # the terminal may be gone
                    print(f"teem: {p.name} has trouble and tries again: {' '.join(note.split())[:300]}", file=sys.stderr)

    # One call from beginning to end

    async def drive(self, p: Person, c: Call):
        async with p.lock:  # the agent's previous call has wound down
            p.queue -= 1
            p.call = c
            self.store.set("agents", p.name, heard=time.time())
            p.nags = p.fails = p.errors = p.refusals = 0
            p.retry = 0.0
            row = self.store.one("select joined from calls where id=?", c.id)
            c.joined = json.loads(row["joined"])
            begun = self.store.one("select 1 from messages where call=? and kind='opening'", c.id)
            if begun and p.state in STILL and all(s._id in c.joined for s in c.uses):
                p.mood, c.ready = p.state if p.note or p.state == "held" else "", True  # without a note it only waited for its jobs
            else:
                p.mood = ""
            if c.live:
                self.run.jobs.resume(c.id)
            await self.work(p, c)
            await self.wind_down(p, c)

    async def work(self, p: Person, c: Call):
        while c.live:
            p.bell.clear()  # clear, look, sleep: no ring is lost
            if not p.busy and p.retry > time.monotonic():
                await _ring(p.bell, p.retry - time.monotonic())
                continue
            try:
                if not await self.step(p, c):
                    await p.bell.wait()
            except HarnessError as e:
                p.errors += 1
                p.seated = False
                if p.errors > 10:
                    raise
                self.over(p, "error", str(e))

    async def step(self, p: Person, c: Call) -> bool:
        "Do the next thing for this agent. False if there is nothing to do until the bell rings."
        if c.ready and not p.seated:  # also for somebody who waits: a human may come in, and then the tools have to be there
            await self.sit(p, c)
            return True
        news = self.unsaid(p)
        if p.busy and not (news and c.ready):
            return False
        if not p.busy and p.mood in ("asking", "held"):
            self.state(p, p.mood)
            return False
        if c.ready and not news:
            return await self.nothing_said(p, c)
        if not p.busy and not p.slot.is_set():
            self.state(p, "queued")
            self.slots.want(p)
            return False
        if c.ready:
            await self.say(p, c, news)
        else:
            if not p.seated:
                await self.sit(p, c)
            await self.begin(p, c)
        p.errors = 0
        return True

    async def sit(self, p: Person, c: Call):
        agent = c.agent
        p.harness = await self.run.use(agent.harness)
        own, shared = ([_offer(name, fn) for name, (fn, owner) in c.hands.items() if bool(owner) is theirs] for theirs in (False, True))
        index = "\n".join(f"- {t['name']}({', '.join(t['inputSchema']['properties'])}): {t['description'].partition(chr(10))[0]}" for t in shared)
        hand = f"teem_{digest([own, shared])[:6]}" if agent.folder else "teem"  # OpenCode keeps tool servers per folder
        role = agent._given["role"]
        who = (f" {inspect.cleandoc(type(agent).__doc__)}" if type(agent).__doc__ else "") + (f"\nYour role: {role}" if role else "")
        rules = {"you": YOU.format(name=p.name, who=who, hand=hand, folder=p.folder)}
        if principles := self.run.rows.rules(agent, c.scope):
            rules["principles"] = "Rules that always hold:\n" + "\n".join(f"- {r.text}" for r in principles)
        for s in c.uses:
            if type(s).__doc__:
                name = type(s).__name__.lower()
                rules[name] = f"# {name}\nYou share this with others. Its tools are called {name}_...\n{inspect.cleandoc(type(s).__doc__)}"
        p.seat = Seat(name=p.name, folder=p.folder, model=agent.model, tools=[t for t in agent.tools if t != "question"],
                      skills=[Path(s) for s in agent.skills], rules=rules, hand=hand, url=self.run.server.offer(own), session=p.session,
                      shared=self.run.server.offer(shared, index) if shared else "")
        fork = await self.past(p.fork) if p.fork and not p.session else None
        await p.harness.enter(p.seat, fork)
        if fork and (later := await self.past(p.fork)) != fork:  # the other one has gone on to his next task while his conversation was copied
            p.seat.session = ""
            await p.harness.enter(p.seat, later)
        if p.session != p.seat.session:
            p.session = p.seat.session
            self.store.db.execute("update messages set state='new' where agent=? and n>=(select n from messages where call=? and kind='opening')",
                                  (p.name, c.id))  # if somebody has deleted the old one
            self.store.set("agents", p.name, session=p.session, harness=f"{type(p.harness).__module__}:{type(p.harness).__qualname__}")
        self.sessions[p.session] = p
        p.seated = True

    async def past(self, fork: list) -> tuple[str, str]:
        "The conversation a new agent begins with, and the message before which it ends, if not at the end."
        if len(fork) == 2:
            return tuple(fork)
        name, session, root = self.store.one("select a.name, a.session, c.root from calls c join agents a on a.name=c.agent where c.id=?", fork[0])
        p = self.people.get(name)
        while p and p.busy and p.call.id == fork[0] and not p.call.live:  # its last words
            await asyncio.sleep(.05)
        after = self.store.one("""select m.id from messages m join calls c on c.id=m.call and (c.root=? or c.state='open')
            where m.agent=? and m.kind='opening' and m.state!='new' and n>(select max(n) from messages where call=? and kind='opening') order by n limit 1""", root, name, fork[0])
        return session, after["id"] if after else ""

    async def begin(self, p: Person, c: Call):
        "Let the shared objects know, then say what the task is, or that it goes on."
        texts = []
        for s in c.uses:
            if s._id not in self.swept:  # everybody who comes back at once has been taken up by now
                self.swept.add(s._id)
                self.leaving[s._id] += self.see_off(s, "ended is null")
            if self.leaving[s._id]:
                await asyncio.wait(self.leaving[s._id])
            if s._id not in c.joined:
                def note(text, id=s._id):
                    c.joined[id] = text or ""
                    self.store.set("calls", c.id, joined=json.dumps(c.joined))
                if text := await self.hook(s, "joined", Who(p.name), c.id, note):
                    texts.append(text)
        begun = self.store.one("select 1 from messages where call=? and state='sent'", c.id)
        went = self.went_through(p) if begun else []
        if not c.live:  # closed or cancelled in the meantime
            return
        if not self.store.one("select 1 from messages where call=? and kind='opening' and (state='sent' or agent=?)", c.id, p.name):
            lines = [c.task.spec.doc]
            for k, v in c.args.items():
                text = show(v, p.folder)
                lines.append(f"{k}:\n{text}" if "\n" in text or len(text) > 200 else f"{k}: {text}")
            lines += [t for t in c.joined.values() if t]
            fork = p.fork and not self.store.one("select 1 from messages where agent=? and kind='opening'", p.name) and len(p.fork)
            if fork == 1:
                lines.append(f"What you remember up to here is the work of somebody else. From now on you are {p.name}, and your folder is {p.folder}.")
            elif fork:
                lines.append("Files in your folder may be newer than you remember. This task is yours: nobody else does it.")
            lines.append(f"When you have done all of this, {'say so' if c.task.spec.returns_nothing else 'deliver'} with {p.seat.hand}_submit_{c.task.spec.name}. "
                         f"If it cannot be done, call {p.seat.hand}_give_up and say why.")
            self.put(p.name, c.id, "opening", "\n\n".join(lines))
        elif texts or went or begun and not any(m["kind"] == "again" for m in self.unsaid(p)):
            self.put(p.name, c.id, "again", "\n\n".join([GO_ON, *went, *texts]))
        c.ready = True

    def went_through(self, p: Person) -> list[str]:
        "Tools that were carried out in a step that did not come to its end: the model has not got what they returned, or only a script of it that was cut."
        return [f"Your call of {d['name']} with {dumps(d['args'])} went through, do not repeat it. It returned:\n{d['result']}" for e in self.store.all(
            """select data from events where agent=?1 and kind='tool' and id>(select coalesce(max(id), 0) from events
               where agent=?1 and kind='spent' and not json_extract(data, '$.helper')) order by id""", p.name) for d in [json.loads(e["data"])]]

    async def say(self, p: Person, c: Call, news: list):
        if not p.busy and all(m["state"] == "saying" for m in news):  # an id heard before wakes nobody
            self.put(p.name, c.id, "again", "Go on.")
            news = self.unsaid(p)
        if any(m["kind"] == "tell" for m in news):
            p.nags = 0
        if any(m["kind"] != "remind" for m in news):
            self.reminded = 0
        p.mood = p.mood if p.mood in ("asking", "held") else ""
        if not p.busy:
            self.state(p, "working")
        p.busy, p.heard = True, time.monotonic()
        p.unheard |= {m["id"] for m in news if m["state"] == "new"}  # all flags before the first await, none after it
        with self.store.together():
            for m in news:
                self.store.set("messages", m["id"], state="saying")
        for m in sorted(news, key=lambda m: m["kind"] not in ("opening", "again")):  # a silent agent may begin before it has heard the rest
            await p.harness.say(p.seat, m["id"], m["text"])
            self.store.set("messages", m["id"], state="sent")
            if m["kind"] == "opening":
                self.store.set("calls", m["call"], told=time.time())

    async def nothing_said(self, p: Person, c: Call) -> bool:
        "The agent is silent and its call is open. True if there is something to do now."
        if p.refusals >= 3:
            self.close(p, c, "gaveup", f"the model refuses the request: {p.note}")
            return True
        if p.fails or p.refusals:
            self.put(p.name, c.id, "again", "Continue.")
            return True
        if await p.harness.background(p.seat):
            self.state(p, "waiting", OWN)
            return False
        if p.busy or self.unsaid(p):  # while we asked
            return True
        if p.mood == "waiting" or self.run.jobs.open(c):
            self.state(p, "waiting")
            return False
        if p.nags == 3:
            self.close(p, c, "gaveup", "it fell silent without a result, although it was reminded three times")
            return True
        p.nags += 1
        self.put(p.name, c.id, "remind", REMIND.format(hand=p.seat.hand, task=c.task.spec.name))
        return True

    def close(self, p: Person, c: Call, state: str, result, checks: dict | None = None, value=None):
        "Store how the call ended. `left` hooks that are not async run in the same commit, so nobody finds things held by somebody who is gone."
        c.born = self.run.rows.time()
        quick = [s for s in c.uses if s._id in c.joined and not inspect.iscoroutinefunction(s.left)]
        step = Step(self.store, c.id, hook="left")
        try:
            with step.stretch():
                for s in quick:
                    step.touched[s] = None
                    with owning(s):
                        s.left(Who(p.name))
                rest = {k: v for k, v in c.joined.items() if k not in {s._id for s in quick}}
                self.store.set("calls", c.id, state=state, born=c.born, result=dumps(result), checks=json.dumps(checks or {}), joined=json.dumps(rest), ended=c.born)
                self.store.event(state, p.name, task=c.task.__qualname__, result=result)
                for r in self.store.all("select id from jobs where by=? and state='open'", c.id):
                    self.run.jobs.stop(str(r["id"]))
        except Exception as e:
            self.run.fail(e)
            raise
        c.joined, c.live = rest, False
        self.interrupt(p)
        self.run.rows.in_turn(c.born, c.id, c.finished, value if state == "done" else GaveUp(result, p.name, c.id))
        p.bell.set()

    def interrupt(self, p: Person):
        "End its tools, except the one that asks for it."
        for t in p.tools:
            if t is not asyncio.current_task():
                t.cancel()

    def pause(self, c: Call):
        "Nobody waits for this call any more. Its row stays open and may be taken again."
        if c.live:
            c.live, c.paused = False, True
            self.run.rows.taken.discard(c.id)
            c.born = self.run.rows.time() if c.born is None else 0
            self.store.set("calls", c.id, born=0)  # others go on without it. Its work will be new to them, whenever it is done
            c.finished.cancel()
            self.run.jobs.halt("by=?", c.id)
            p = c.person  # the instance may have gone on under another name
            if p.call is c:
                self.interrupt(p)
            p.bell.set()

    async def wind_down(self, p: Person, c: Call):
        if c.paused:  # by an error that ends the whole run? Then this task is cancelled here, and everything stays as it was
            await asyncio.sleep(.1)
        until = time.monotonic() + (0 if c.paused else SILENCE)
        while p.busy and time.monotonic() < until:
            p.bell.clear()
            await _ring(p.bell, until - time.monotonic())
        try:
            if p.busy and p.seat:
                await p.harness.stop(p.seat)
                until = time.monotonic() + 10
                while p.busy and time.monotonic() < until:
                    p.bell.clear()
                    await _ring(p.bell, until - time.monotonic())
        except HarnessError as e:
            self.store.event("trouble", p.name, note=str(e))
        p.busy, p.mood = False, ""
        p.unheard.clear()
        self.slots.give(p)
        await self._left(p.name, c.id, c.uses)
        p.seated = False  # the next call may have other rules and tools
        if p.seat and not p.queue:
            try:
                await p.harness.leave(p.seat)
            except HarnessError as e:
                self.store.event("trouble", p.name, note=str(e))
        self.state(p, "idle")

    async def _left(self, name: str, row: int, uses: list[Shared]):
        "Run the `left` hooks that have not run yet."
        def joined():
            return json.loads(self.store.one("select joined from calls where id=?", row)["joined"])

        for s in uses:
            def note(_, id=s._id):
                self.store.set("calls", row, joined=json.dumps({k: v for k, v in joined().items() if k != id}))
            if s._id in joined():
                await self.hook(s, "left", Who(name), row, note)

    async def hook(self, s: Shared, name: str, arg, by: int, last: Callable = lambda out: None):
        out = Step(self.store, by, s, name).do(lambda: getattr(s, name)(arg), last)
        if not inspect.isawaitable(out):
            return out
        with self.run.works():
            return await out

    # What the harness tells

    def heard(self, h: Heard):
        if h.kind == "broken":
            return self.run.fail(h.data)
        if h.kind == "lost":
            for p in self.people.values():
                if h.session:  # only this one, a human has deleted it
                    if p.session != h.session:
                        continue
                    p.session = p.mood = ""
                    self.store.set("agents", p.name, session="")
                p.seated = False
                p.unheard.clear()
                if p.busy or p.errors or p.note == OWN:  # errors: it may have been in a turn when something could not be said to it
                    self.over(p, "lost")
                p.bell.set()  # also those who wait for a human need their tools
            return
        p = self.sessions.get(h.session) or self.known(h.session)
        if not p:
            return
        p.heard = time.monotonic()
        d = h.data
        if h.kind == "started":
            p.busy = True
            self.slots.take(p)
            if p.mood == "waiting":
                p.mood = ""
            if p.call and p.call.live:
                self.state(p, "working")
        elif h.kind == "took":
            p.unheard.discard(d)
        elif h.kind == "human":
            self.store.event("human", p.name, text=d["text"])
            p.unheard.add(d["id"])
            p.nags = self.reminded = 0
            if p.mood != "held":
                p.mood = ""
        elif h.kind == "silent":
            if not p.unheard:  # otherwise it is the end of an older turn, and the next one follows
                self.over(p, "silent")
        elif h.kind == "failed":
            self.over(p, "failed", d["message"], d.get("final", ""))
        elif h.kind == "stopped":
            self.over(p, "stopped")
        elif h.kind == "shortened":
            last = self.store.one("select kind from events where agent=? and kind!='spent' order by id desc limit 1", p.name)
            self.store.event("shortened", p.name)
            if p.call and p.call.live and p.call.ready and last["kind"] != "shortened":  # twice in a row: the task itself is too long
                opening = self.store.one("select text from messages where call=? and kind='opening'", p.call.id)
                self.put(p.name, p.call.id, "again", SHORTENED + opening["text"])
                p.bell.set()
        elif h.kind == "usage":
            self.store.db.execute("update agents set tokens=tokens+?, cost=cost+?, model=coalesce(nullif(?, ''), model), heard=? where name=?",
                                  (d["tokens"], d["cost"], d["model"], time.time(), p.name))
            self.store.event("spent", p.name, tokens=d["tokens"], helper=d["helper"])
        elif h.kind == "retry":
            self.store.event("retry", p.name, note=d)
        elif h.kind == "text":
            self.store.event("text", p.name, text=d)
        elif h.kind == "tool":
            self.store.event("does", p.name, **d)
        elif h.kind == "tool_done" and d["error"]:
            self.store.event("failed", p.name, name=d["name"], error=d["error"][:2000])

    def known(self, session: str) -> Person | None:
        "Somebody from an earlier run whom a human has woken."
        row = self.store.one("select name from agents where session=?", session)
        if row:
            self.sessions[session] = self.person(row["name"])
        return self.sessions.get(session)

    def over(self, p: Person, how: str, note: str = "", final: str = ""):
        "The turn is over."
        p.busy, c, self.worked = False, p.call, time.monotonic()
        live = bool(c and c.live) and not self.run.closing
        if how == "silent":
            p.fails = p.refusals = 0
        else:
            self.interrupt(p)  # the answers have nowhere to go
            p.unheard.clear()
        self.slots.give(p)
        if live and how == "stopped" and c.ready:
            p.mood, p.why = "held", ""
            self.state(p, "held")
        elif live and how == "lost":
            c.ready = c.ready and p.mood in ("asking", "held")
        elif live and how == "error":
            p.retry = time.monotonic() + min(60, 2 ** p.errors)
            self.state(p, "trouble", note)
        elif live and how == "failed":
            if final == "setup":
                return self.run.fail(RuntimeError(f"{p.name} cannot work with model {c.agent.model or '(default)'}: {note}"
                                           + ("" if "/" in (c.agent.model or "/") else ". Write it as provider/model")))
            elif final == "request":
                p.refusals += 1
            else:
                p.retry = time.monotonic() + PAUSES[min(p.fails, len(PAUSES) - 1)]
                p.fails += 1
            self.state(p, "trouble", note)

    async def watch(self):
        "Everybody waits, perhaps for one another: remind them."
        while True:
            await asyncio.sleep(TICK)
            t = time.monotonic()
            if any(p.busy for p in self.people.values()) or self.slots._line:
                self.worked = t
            elif t - self.worked > (QUIET if self.goes_on() else STUCK) * 2 ** self.reminded:
                self.reminded += 1
                for p in self.people.values():
                    c = p.call
                    if c and c.live and c.ready and p.mood not in ("asking", "held") and p.retry < t:
                        self.put(p.name, c.id, "remind", NOBODY.format(seconds=int(t - self.worked), hand=p.seat.hand if p.seat else "teem"))
                        p.bell.set()

    def goes_on(self) -> bool:
        "Is there anything but agents who wait: a human, a command, another try, code of the program that somebody waits for?"
        return self.run.working > 0 or any(p.state != "waiting" or p.note == OWN for p in self.people.values() if p.call and p.call.live)

    # What agents can do

    def hands(self, agent: Agent, uses: list[Shared]) -> dict[str, tuple[Callable, Shared | None]]:
        hands = {f"submit_{t.spec.name}": (t, None) for t in type(agent).tasks().values()}
        hands |= {"give_up": (Turns.give_up, None), "wait": (Turns.wait, None)}
        if "question" in agent.tools:
            hands["ask"] = Turns.ask, None
        for s in uses:
            for fn in s.tools():
                name = f"{type(s).__name__.lower()}_{fn._tool.name}"
                if name in hands:
                    raise TypeError(f"{type(agent).__name__} would have two tools called {name}")
                hands[name] = fn, s
        return hands

    async def hand(self, session: str, name: str, args: dict) -> tuple[str, bool]:
        "An agent calls a tool. What it does belongs to its turn: it is cancelled when the turn ends."
        p = self.sessions.get(session)
        if not p:
            return "This tool belongs to the agent you help. Give it what you found as your answer.", True
        c = p.call
        if not c or not c.live or not c.ready or self.run.closing:
            return "Your task is over. Nothing you do now counts; end your turn.", True
        p.heard = time.monotonic()
        t = asyncio.Task(self._hand(p, c, name, args), loop=self.run.loop, context=self.run._about(p.name, c.id))
        p.tools.add(t)
        try:
            return await t
        except asyncio.CancelledError:
            return "This was interrupted.", True
        finally:
            p.tools.discard(t)

    async def _hand(self, p: Person, c: Call, name: str, args: dict) -> tuple[str, bool]:
        if name not in c.hands:
            return f"There is no tool {name}.", True
        fn, owner = c.hands[name]
        try:
            if isinstance(fn, Task):
                return await self.submit(p, c, fn, args)
            if fn in (Turns.give_up, Turns.wait, Turns.ask):
                text = str(args.get("reason") or args.get("question") or "").strip()
                return (fn(self, p, c, text), False) if text else ("Say it in a few words.", True)
            out = await self.tool(p, c, name, fn, owner, args)
            return ("Done." if out is None else out), False
        except Exception as e:
            self.store.event("refused", p.name, name=name, args=args, error=str(e),
                             **({} if isinstance(e, (ValueError, RuntimeError)) else {"trace": traceback.format_exc()}))
            return str(e) or type(e).__name__, True

    async def tool(self, p: Person, c: Call, name: str, fn: Callable, owner: Shared, args: dict) -> str | None:
        spec: Spec = fn._tool
        given = spec.check(args, p.folder)
        said = None

        def last(out):
            nonlocal said
            said = None if out is None else show(out, p.folder)
            self.store.event("tool", p.name, name=name, args=args, result=said, shared=owner._id)

        work = Step(self.store, c.id, owner).do(lambda: fn(**given), last)
        if inspect.isawaitable(work):
            async with self.slot_free(p):
                await work
        return said

    @contextlib.asynccontextmanager
    async def slot_free(self, p: Person):
        p.away += 1
        self.slots.give(p)
        try:
            yield
        finally:
            p.away -= 1
            if p.busy and not p.away and p.call.live:
                self.slots.want(p)
                await p.slot.wait()

    async def submit(self, p: Person, c: Call, task: Task, args: dict) -> tuple[str, bool]:
        spec = c.task.spec

        def not_now() -> str:
            if not c.live:
                return "Your task is over. End your turn."
            if task.spec.name != spec.name:
                return f"Your task now is {spec.name}: deliver with submit_{spec.name}."
            if p.unheard or self.unsaid(p):
                return "Something has just been said to you. End this step, read it, then submit again."
            if p.away:
                return "Another tool you have called is still at work. Submit when you have its answer."
            if jobs := self.run.jobs.open(c):
                return f"Work you started is still going on ({', '.join(jobs)}). Wait for it with wait, or stop it, then submit."
            return ""

        until = time.monotonic() + 2
        while p.unheard and time.monotonic() < until:  # that it has read them may be news on its way
            await asyncio.sleep(.02)
        if why := not_now():
            return why, True
        try:
            value = spec.check_result(None if spec.returns_nothing else args.get("result"), p.folder)
        except ValueError as e:
            raise ValueError(f"The result does not have the right form: {e}") from None
        checks, mine = {}, [r for r in self.run.rows.rules(c.agent, c.scope) if r.check]
        if mine:
            async with self.slot_free(p):
                for r in mine:
                    if why := await self.check(r, value):
                        self.store.event("refused", p.name, name=f"submit_{spec.name}", rule=r.text, error=why)
                        c.refused += 1
                        if c.refused == REFUSALS:
                            self.close(p, c, "gaveup", f"its results were refused {REFUSALS} times, the last time because: {why}")
                            return "Your task is over. End your turn.", True
                        return f"Not accepted: {why}\nCorrect it and submit again.", True
                    checks[r.digest] = True
            if why := not_now():
                return why, True
        self.close(p, c, "done", spec.store_result(value), checks, value)
        return "Accepted. Your task is done; end your turn.", False

    async def check(self, r: Principle, value) -> str:
        "Why the rule refuses this result, or ''."
        try:
            with self.run.works():
                return await r.judge(value)
        except Exception as e:
            self.run.fail(e)
            raise

    def give_up(self, p: Person, c: Call, reason: str) -> str:
        """Say that your task cannot be done, and why. Your work ends here.
        Do this only after honest attempts; name what you tried and what stands in the way."""
        if jobs := self.run.jobs.open(c):
            raise ValueError(f"Work you started is still going on ({', '.join(jobs)}). Stop it, or wait for it with wait, then give up.")
        self.close(p, c, "gaveup", reason)
        return "Noted. End your turn."

    def wait(self, p: Person, c: Call, reason: str) -> str:
        """Wait for others: work you started, an answer, somebody's result. Say what you wait for, then end your turn.
        You are woken when somebody says something to you. Waiting costs nothing."""
        if p.unheard or self.unsaid(p):
            return "There is news for you already. Read it first."
        p.nags = 0
        if p.mood != "asking":
            p.mood, p.why = "waiting", reason
        self.store.event("waits", p.name, note=reason)
        return "Good. End your turn now; you will be woken."

    def ask(self, p: Person, c: Call, question: str) -> str:
        """Ask the human in charge. Only for decisions you cannot make and that change what you do. Then end your turn.
        The answer comes as the next message."""
        p.mood, p.why = "asking", question
        self.store.event("asks", p.name, note=question)
        self.state(p, "asking")
        return "The human has been told. Repeat your question as your last words, for whoever comes in, and end your turn. The answer will be the next thing you hear."


def _offer(name: str, fn) -> dict:
    "A tool as MCP lists it."
    if isinstance(fn, Task):
        schema = {"type": "object", "properties": {}, "required": []}
        if not fn.spec.returns_nothing:
            result = fn.spec.result_schema()
            if defs := result.pop("$defs", None):
                schema["$defs"] = defs
            schema["properties"]["result"] = result
            schema["required"] = ["result"]
        what = "say that it is done" if fn.spec.returns_nothing else "deliver its result"
        return {"name": name, "description": f"The last thing you do, after everything the task asks for: {what}. The task: {fn.spec.doc}", "inputSchema": schema}
    if hasattr(fn, "_tool"):
        return {"name": name, "description": fn._tool.doc, "inputSchema": fn._tool.schema()}
    word = "question" if fn is Turns.ask else "reason"
    return {"name": name, "description": inspect.cleandoc(fn.__doc__), "inputSchema": {"type": "object", "properties": {word: {"type": "string"}}, "required": [word]}}


async def _ring(bell: asyncio.Event, seconds: float):
    try:
        async with asyncio.timeout(max(seconds, 0)):
            await bell.wait()
    except TimeoutError:
        pass
