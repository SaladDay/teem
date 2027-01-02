"""Which stored row belongs to a line of the flow, and does its answer still hold? The rules are in DESIGN.md."""
import asyncio
import contextlib
import contextvars
import heapq
import inspect
import json
import pickle
import re
import sqlite3
import time
import typing
from collections.abc import Callable

from . import now, values
from .agent import Agent, GaveUp, Principle, Task, rule
from .shared import Shared, Step
from .turns import Call
from .values import File, Spec, digest, dumps, jsonable

if typing.TYPE_CHECKING:
    from .run import Run, scope

CHANGED = """Others whose work comes before yours have done it again while you were away. What you know through your tools or from shared files may have changed.
Look at it again before you go on."""


class Rows:
    def __init__(self, run: "Run"):
        self.run, self.store = run, run.store
        self.taken: set[int] = set()  # rows that belong to a line of code in this run
        self.answers: list[tuple] = []  # that the flow has not got yet: when they came the first time, row, future
        self.last = {r["thing"]: r["run"] for r in self.store.all("select * from things")}  # shared thing -> the last run before this one in which somebody worked on it
        self.latest: float = self.store.one("select max(max(made, coalesce(ended, 0))) t from calls")["t"] or 0
        self.touched: set[str] = set()  # those on which somebody has worked in this one
        self.laws: list[list] = self.store.know("rules") or []  # text, is it checked? These two are for who looks at the run
        self.scopes: dict[str, list] = self.store.know("scopes") or {}  # the one around it, its objects, its rules
        self._made: dict[int, tuple[object, int]] = {}  # parts of results -> the call they came from
        self._texts: dict[str, int] = {}
        self._files: dict[str, int] = {}

    def time(self) -> float:
        "It decides what came after what, so it never goes back, not even when the clock of the machine is set."
        self.latest = max(time.time(), self.latest + 1e-6)
        return self.latest

    # Finding the row that belongs to a line of code

    def branch(self) -> now.Branch:
        b = now.BRANCH.get()
        if not b:
            raise RuntimeError("agents and shared objects can only be used from the flow, tools, hooks and checks")
        return b

    def bind(self, s: Shared):
        "Give a Shared object its stored state."
        if s._id and self.run.objects.get(s._id) is s:
            return
        b, cls = self.branch(), type(s).__name__
        if b.root.startswith("tool:") or now.STEP.get():
            raise RuntimeError(f"{cls} is used for the first time inside a tool, hook or check, and would not be found again after a restart: "
                               "put it into a scope(...) in the flow, around this")
        id = s._place if s._place.startswith(b.root + "/") else b.next(s._place)
        s._bind(self.store, id)
        self.run.objects[id] = s
        self.run.turns.leaving[id] = self.run.turns.see_off(s, "ended is not null")

    def find(self, agent: Agent) -> list[Shared]:
        found, around = [], now.SCOPE.get()
        for t in agent.uses:
            s = next((s for sc in (around.chain() if around else []) for s in sc.shared if isinstance(s, t)), None)
            if s is None:
                raise LookupError(f"{type(agent).__name__} uses {t.__name__}, but no scope around this call has one: with scope({t.__name__}(...)): ...")
            if s not in found:
                found.append(s)
        return found

    def rules(self, agent: Agent, around: "scope | None") -> list[Principle]:
        out = []
        for p in [p for sc in reversed(around.chain() if around else []) for p in sc.principles] + [rule(p) for p in agent.principles]:
            if p not in out:
                out.append(p)
        return out

    def numbers(self, rules: list[Principle]) -> list[int]:
        "Rules are written down once."
        if new := [r for r in ([r.text, bool(r.check)] for r in rules) if r not in self.laws]:
            self.laws += new
            self.store.meta(rules=self.laws)
        return [self.laws.index([r.text, bool(r.check)]) for r in rules]

    def where(self, around: "scope | None") -> str:
        "So are scopes."
        if not around:
            return ""
        now = [self.where(around.up), [s._id for s in around.shared], self.numbers(around.principles)]
        if self.scopes.get(around.id) != now:
            self.scopes[around.id] = now
            self.store.meta(scopes=self.scopes)
        return around.id

    async def call(self, agent: Agent, task: Task, args: tuple, kwargs: dict):
        if (step := now.STEP.get()) and step.hook in ("joined", "left"):
            raise RuntimeError(f"no agents in {step.hook}(): the first runs in the place of one, and the second may run when the flow is over")
        b = self.branch()
        if agent.name and self.waits(agent.name, b.root):
            raise RuntimeError(f"{agent.name} is at work on something that waits for this, so it would never begin")
        given = task.spec.bind(args, kwargs)
        came_from = self.trace(given)
        try:
            given = task.spec.check(given)
        except ValueError as e:
            raise ValueError(f"{task.__qualname__}: {e}") from None
        around, uses = now.SCOPE.get(), self.find(agent)
        row = self.take(agent, task, given, came_from, around, uses)
        self.run.contexts[row["id"]] = now.outside(contextvars.copy_context())
        agent.name, agent._row = row["agent"], row["id"]
        c = Call(row, agent, task, given, uses, around)
        if row["state"] == "done":
            try:
                value = task.spec.load_result(json.loads(row["result"]))
            except ValueError as e:  # the type has changed
                row = self.reopen(row, agent, around, str(e))
        if row["state"] != "open":
            try:
                await self.stored(row)
                if row["state"] == "done":
                    row = await self.recheck(row, c, value)
            except BaseException:
                self.taken.discard(row["id"])
                raise
        if row["state"] != "open":
            b.after(dict.fromkeys(self.things(row["id"], bool(uses), agent.folder), row["born"]))
            b.last = frozenset([row["id"]])
        if row["state"] == "done":
            self.remember(value, row["id"])
            return value
        if row["state"] == "gaveup":
            raise GaveUp(json.loads(row["result"]), row["agent"], row["id"])
        c.person = p = self.run.turns.person(row["agent"])
        c.live, c.hands, c.born = True, self.run.turns.hands(agent, uses), row["born"]
        p.queue += 1
        for sc in around.chain() if around else []:
            sc.calls.append(c)
        p.end = self.run.spawn(self.run.turns.drive(p, c), self.run._about(p.name, c.id))
        try:
            value = await asyncio.shield(c.finished)
        except asyncio.CancelledError:
            if not self.run.closing:
                self.run.turns.pause(c)
                self.taken.discard(c.id)
            raise
        finally:
            if c.ready:  # whoever was stopped before it knew its task has left nothing behind
                b.after(dict.fromkeys(self.things(c.id, bool(uses), agent.folder), c.born))
            b.last = frozenset([c.id])
        self.remember(value, c.id)
        return value

    def take(self, agent: Agent, task: Task, given: dict, came_from: list[int], around: "scope | None", uses: list[Shared]) -> sqlite3.Row:
        """The row for this line of the flow: an old one, if its answer holds or it is still open, otherwise a new one.
        This is no coroutine, because nothing in here may depend on timing."""
        b, step, stored = self.branch(), now.STEP.get(), task.spec.store(given)
        count = dict(agent._given)
        if agent._knows:
            count["knows"] = self.known_by(agent, b)[0]
        key = digest([task.digest, stored, {k: [x.text if isinstance(x, Principle) else getattr(x, "__name__", str(x)) for x in v]
                                            if isinstance(v, list) else str(v) for k, v in count.items()}, [s._id for s in uses],
                      [r.text for sc in (around.chain() if around else []) for r in sc.principles if not r.check]])
        shares = [s._id for s in uses] + (["all folders", f"folder {agent.folder}"] if agent.folder else [])
        kept = agent.name and agent._row is None  # by an object: whatever it has done before
        who, *is_it = ("agent=?", agent.name) if kept else ("(prev is ? or id=?)", agent._row, agent._row)
        rows = [r for r in self.store.all(f"select * from calls where key=? and root=? and {who} and state!='replaced' order by place!=?, id",
                                          key, b.root, *is_it, b.path) if r["id"] not in self.taken]
        row = next((r for r in rows if r["state"] == "open" or not self.outdated(r, b, shares)), None)
        if not row:
            with self.store.together():
                if rows and rows[0]["place"] == b.path:
                    self.replace(rows[0]["id"])
                name = self.staff(agent, around, b)
                prev = self.store.one("select max(id) m from calls where agent=?", name)["m"] if kept else agent._row
                id = self.store.add("calls", key=key, root=b.root, place=b.path, by=step and step.by, agent=name, prev=prev, task=task.__qualname__,
                                    args=dumps(stored), uses=json.dumps(came_from), taken=self.run.number, made=self.time())
                self.store.event("inside", name, call=id, scope=self.where(around), rules=self.numbers([rule(p) for p in agent.principles]), after=sorted(b.last))
        else:
            id = row["id"]
            with self.store.together():
                self.store.set("calls", id, place=b.path, by=step and step.by, taken=self.run.number)
                if row["state"] == "open":
                    agent.name, agent._row = row["agent"], id
                    self.store.set("calls", id, agent=(name := self.staff(agent, around, b)))  # another one if it has gone on to other tasks since
                    if self.outdated(row, b, shares):
                        self.store.set("calls", id, made=self.time())
                        if self.store.one("select 1 from messages where call=? and state='sent'", id):
                            self.run.turns.put(name, id, "again", CHANGED)
        self.taken.add(id)
        return self.store.one("select * from calls where id=?", id)

    def known_by(self, agent: Agent, b: now.Branch) -> tuple[str, int]:
        """What another one had done when this one was made to know it, and the call up to which that is. Outside of the flow also the one it is at:
        how far it has got with that depends on the time, so the flow would not find the same again."""
        (name, row), flow = agent._knows, b.root == "flow"
        done = self.store.one("""select id, born from calls where agent!='' and (id=? or ? is null and agent=?) and (state in ('done', 'gaveup')
            or state='open' and not ? and exists (select 1 from messages where call=calls.id and kind='opening' and state='sent')) order by id desc""", row, row, name, flow)
        if not done:
            raise RuntimeError(f"{type(agent).__name__}(knows=...) takes somebody who has {'done' if flow else 'begun'} a task" + (f", and {name} has not" if name else ""))
        return f"{row} {done['born']}" if row else name, done["id"]

    def waits(self, agent: str, root: str) -> bool:
        "Is this agent at work on something that cannot end before what is done here?"
        while root != "flow":
            kind, id, *_ = root.split(":")
            row = self.store.one("select agent, root from calls where id=" + ("(select by from jobs where id=?)" if kind == "job" else "?"), id)
            if row["agent"] == agent:
                return True
            root = row["root"]
        return False

    def staff(self, agent: Agent, around: "scope | None", b: now.Branch) -> str:
        "The agent for a new row: the same one as before, or a new one."
        fork = None
        if agent.name:
            went_on = self.store.one("""select a.session, a.folder, m.id from calls c join messages m on m.call=c.id and m.kind='opening' and m.state='sent'
                join agents a on a.name=c.agent where c.prev=? and c.agent=? and c.root=? and a.session!='' order by c.id limit 1""", agent._row, agent.name, b.root)
            if not went_on:
                return agent.name
            fork = [went_on["session"], went_on["id"]]  # its session has another future already
        elif agent._knows:
            fork = [self.known_by(agent, b)[1]]
        kind = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", type(agent).__name__).lower()
        n = 1 + self.store.one("select count(*) c from agents where cls=?", type(agent).__name__)["c"]
        while self.store.one("select 1 from agents where name=?", f"{kind}-{n}"):
            n += 1
        name = f"{kind}-{n}"
        folder = went_on["folder"] if agent.name else f"agents/{agent.folder or name}"
        (self.run.folder / folder).mkdir(parents=True, exist_ok=True)
        self.store.add("agents", name=name, cls=type(agent).__name__, model=agent.model, folder=folder, fork=json.dumps(fork) if fork else "",
                       parent=b.starter, state="queued", since=time.time(), heard=time.time())
        return name

    def things(self, row: int, used: bool, folder: str = "") -> list[str]:
        "What may be different after this row: any object if it has used one, because tools may use others, and any shared folder if it has hired somebody."
        hired = self.store.one("select 1 from jobs where by=?", row)
        return [*(self.run.objects if used else []), *([f"folder {folder}"] if folder else []), *(["a folder"] if folder or hired else []), *(["all folders"] if hired else [])]

    def outdated(self, row, b: now.Branch, shares: list[str]) -> bool:
        """Does this row rest on what is no longer so? Somebody who comes before it was done with his work after it had begun,
        or anybody has worked in a run without it: it is an old answer that an edit has brought back."""
        if self.store.one("select 1 from jobs where by=?", row["id"]):
            shares = [*shares, "a folder"]
        return any(b.news.get(k, 0) > row["made"] or self.last.get(k, 0) > row["taken"] for k in shares)

    def touch(self, things: list[str]):
        if new := [k for k in things if k not in self.touched]:
            self.touched.update(new)
            self.store.db.executemany("insert or replace into things values(?,?)", [(k, self.run.number) for k in new])

    def in_turn(self, ended: float, row: int, mine: asyncio.Future, answer=None):
        """The flow gets its answers one at a time, the next one when everybody has gone on as far as he can, and in the order in which they came
        the first time. So a flow that decides by who is first decides the same way when they are read from the store."""
        heapq.heappush(self.answers, (ended, row, id(mine), mine, answer))  # id: one row twice, if somebody has stopped waiting for it and asks again
        if len(self.answers) == 1:
            self.run.spawn(self.give())

    async def give(self):
        while self.answers:
            for _ in range(100):  # what comes from outside may keep the loop busy
                await asyncio.sleep(0)
                if not getattr(self.run.loop, "_ready", True):
                    break
            *_, mine, answer = heapq.heappop(self.answers)
            if not mine.done():
                mine.set_exception(answer) if isinstance(answer, GaveUp) else mine.set_result(answer)

    async def stored(self, row):
        self.in_turn(row["ended"], row["id"], mine := self.run.loop.create_future())
        await mine

    def replace(self, row: int):
        "This one, and what the same agent did after it, is no longer a part of the flow."
        self.store.db.execute("""with recursive gone(id) as (select ? union select c.id from calls c join gone on c.prev=gone.id)
            update calls set state='replaced' where id in gone""", (row,))

    async def recheck(self, row, c: Call, value):
        "A stored result has to satisfy checks that were added or edited since."
        seen = json.loads(row["checks"])
        for r in self.rules(c.agent, c.scope):
            if not r.check or r.digest in seen:
                continue
            p = self.run.turns.person(row["agent"])
            if not p.call or not p.call.live:
                p.call = c  # whom the check is about
            why = await self.run.spawn(self.run.turns.check(r, value), self.run._about(row["agent"], row["id"]))
            if why:
                return self.reopen(row, c.agent, c.scope, why)
            seen[r.digest] = True
            self.store.set("calls", row["id"], checks=json.dumps(seen))
        return row

    def reopen(self, row, agent: Agent, around: "scope | None", why: str):
        with self.store.together():
            agent.name, agent._row = row["agent"], row["id"]
            agent.name = name = self.staff(agent, around, self.branch())
            self.replace(row["id"])
            self.store.set("calls", row["id"], state="open", agent=name, result=None, checks="{}", ended=None, born=None, taken=self.run.number)
            self.run.turns.put(name, row["id"], "again", f"Your result is no longer accepted, the rules have changed: {why}\nCorrect it and submit again.")
        return self.store.one("select * from calls where id=?", row["id"])

    def trace(self, given) -> list[int]:
        "Which calls made this, or what is in it."
        found = set()
        for x in _parts(given):
            if id(x) in self._made:
                found.add(self._made[id(x)][1])
            elif isinstance(x, File) and x.sha in self._files:
                found.add(self._files[x.sha])
            elif isinstance(x, str):
                found |= {row for text, row in self._texts.items() if text in x}
        return sorted(found)

    def remember(self, value, row: int):
        for x in _parts(value):
            self._made[id(x)] = (x, row)  # keeps x alive, so its id stays its own
            if isinstance(x, File):
                self._files.setdefault(x.sha, row)
            elif isinstance(x, str) and len(x) >= 20:
                self._texts.setdefault(x, row)

    def recorded(self, owner: Shared | None, name: str, args, do: Callable, spec: Spec | None):
        "A tool called from the flow. Its answer is kept, and given again as long as nothing before it was done anew."
        b = self.branch()
        if owner:
            self.bind(owner)
            name = f"{type(owner).__name__}.{name}"
        stored = spec.store(args) if spec else jsonable(args)
        place = b.next(f"step:{digest([owner._id if owner else '', name, stored, spec.result_schema() if spec else None])[:12]}")
        is_async = spec is not None and inspect.iscoroutinefunction(spec.fn)
        old = self.store.one("select * from calls where place=? and state in ('done', 'gaveup') and agent=''", place)

        def answer(id: int):
            row = self.store.one("select state, result from calls where id=?", id)
            if row["state"] == "gaveup":
                e = pickle.loads(row["result"])
                e._step = id
                raise e
            return spec.load_result(json.loads(row["result"])) if spec else json.loads(row["result"])

        def again():
            b.after(dict.fromkeys(self.things(old["id"], bool(owner)), old["born"]))
            return answer(old["id"])

        async def later():
            await self.stored(old)
            return again()

        if old and not (owner and self.outdated(old, b, [owner._id])):
            self.run.contexts[old["id"]] = now.outside(contextvars.copy_context())
            self.run.jobs.resume(old["id"])
            self.store.db.execute("update calls set taken=? where id=? or by=?", (self.run.number, old["id"], old["id"]))  # and whoever it has asked
            return later() if is_async else again()
        with self.store.together():
            self.store.db.execute("update calls set state='replaced' where place=? and agent=''", (place,))
            id = self.store.add("calls", root=b.root, place=place, task=name, args=dumps(stored), taken=self.run.number, made=self.time())
        self.run.contexts[id] = now.outside(contextvars.copy_context())

        def last(out):
            result = spec.store_result(out) if spec else jsonable(out)
            if spec:
                spec.load_result(result)  # what cannot be given again is an error now
            self.store.set("calls", id, state="done", result=dumps(result), ended=self.time(), born=self.time())

        @contextlib.contextmanager
        def kept():
            "A refusal is an answer as well."
            try:
                yield
            except Exception as e:
                with contextlib.suppress(Exception):  # one that cannot be kept has to come again by itself
                    pickle.loads(data := pickle.dumps(e))
                    self.store.set("calls", id, state="gaveup", result=data, ended=self.time(), born=self.time())
                    e._step = id
                raise
            finally:
                if step.changed:
                    b.after(dict.fromkeys(self.things(id, True), self.time()))
                else:  # it has only looked
                    self.store.set("calls", id, born=0)

        async def finish():
            try:
                with kept(), self.run.works():
                    await work
            finally:
                if (row := self.store.one("select * from calls where id=?", id))["state"] != "open":
                    await self.stored(row)
            return answer(id)

        step = Step(self.store, id, owner, changes=lambda: self.touch(self.things(id, True)))
        if is_async:
            work = step.do(do, last)
            return finish()
        with kept():
            step.do(do, last)
        return answer(id)

    def do(self, owner: Shared, fn: Callable):
        "A tool called from a check."
        def work():
            self.bind(owner)
            return Step(self.store, self.run.turns.person(now.CALLER.get()).call.id, owner).do(fn)
        return self.run.here(work)


def _parts(x):
    "A value and everything in it that is worth recognising."
    if isinstance(x, (File, str)):
        if not isinstance(x, str) or len(x) >= 8:
            yield x
    elif isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _parts(v)
    elif isinstance(x, (list, tuple, set, frozenset)):
        yield x
        for v in x:
            yield from _parts(v)
    elif (inside := values.fields(x)) is not None:
        yield x
        for v in inside.values():
            yield from _parts(v)
