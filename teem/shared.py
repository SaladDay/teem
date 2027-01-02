"""Objects that several agents use, and how their state is kept."""
import asyncio
import contextlib
import functools
import hashlib
import inspect
import pickle
import types
import typing
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import now
from .agent import Agent
from .values import Spec, Who, digest, plain, source

F = typing.TypeVar("F", bound=Callable)
P = typing.ParamSpec("P")
A = typing.TypeVar("A")
CUT = 500  # long lists and dicts are stored in pieces of this many entries
SHOWN = "shown()"  # kept beside the attributes, for the page


def caller() -> Who:
    "Who is calling this tool, or whom this hook or check is about. In the flow: 'flow'."
    return now.CALLER.get() or Who("flow")


def tell(who: "str | Agent", *parts) -> bool:
    """Say something to an agent: text or values, files are put into its folder. It hears it at its next step, or is woken by it.
    False if it has nothing to do right now; it then hears it at the start of its next task."""
    run, who = now.running(), getattr(who, "name", who)
    if now.STEP.get() or now.CALLER.get():
        return run.here(lambda: run.turns.tell(who, parts))
    return run.rows.recorded(None, "tell", [who, *parts], lambda: run.turns.tell(who, parts), None)


@typing.overload
def start(fn: Callable[typing.Concatenate[A, P], Coroutine], /, *args: P.args, **kwargs: P.kwargs) -> str: ...
@typing.overload
def start(fn: Callable[P, Coroutine], /, *args: P.args, **kwargs: P.kwargs) -> str: ...
def start(fn, /, *args, **kwargs) -> str:
    """Inside a tool or hook: launch a task, `Worker.build` for somebody new or `worker.build` for one you know, or an async function:
    a method of this object, or one defined at the top level of a module. Returns the job id. When it is over, `ended(job)` of this object is called."""
    if not now.STEP.get() or not now.OWNER.get():
        raise RuntimeError("start() is for tools and hooks of a Shared. In the flow just call it: await Worker().build(...)")
    return now.running().jobs.start(fn, args, kwargs)


def stop(job: str):
    "Inside a tool or hook: end a job early. `ended` is not called for it."
    now.running().jobs.stop(job)


def tool(fn: F) -> F:
    """A method agents may call. Docstring = what they read about it.
    Called from the flow, a method or a function is a step: it is done once, and the next run gets the same answer."""
    if not (fn.__doc__ or "").strip():
        raise TypeError(f"{fn.__qualname__}: write a docstring, it is all an agent knows about the tool")
    spec = Spec(fn)

    @functools.wraps(fn)
    def call(*args, **kwargs):
        owner = args[0] if spec.method else None
        run, step = now.run, now.STEP.get()
        if not run or not owner and (step or now.CALLER.get()):
            return fn(*args, **kwargs)
        if not owner:
            return run.rows.recorded(None, f"{fn.__qualname__}:{digest(source(fn))[:8]}", spec.bind(args, kwargs), lambda: fn(*args, **kwargs), spec)
        if step:  # part of another tool
            run.rows.bind(owner)
            step.touched[owner] = None
            return _as(owner, fn, *args, **kwargs)
        if now.CALLER.get():  # from a check
            return run.rows.do(owner, lambda: fn(*args, **kwargs))
        return run.rows.recorded(owner, spec.name, spec.bind(args[1:], kwargs), lambda: fn(*args, **kwargs), spec)

    call._tool = spec
    return call  # type: ignore[return-value]


@contextmanager
def owning(owner):
    "What is started in here reports back to this object."
    token = now.OWNER.set(owner)
    try:
        yield
    finally:
        now.OWNER.reset(token)


def _as(owner, fn, /, *args, **kwargs):
    async def rest():
        with owning(owner):
            return await out

    with owning(owner):
        out = fn(*args, **kwargs)
    return rest() if inspect.isawaitable(out) else out


@dataclass
class Job:
    "Something a Shared started. One of `result` and `error` is set."
    id: str
    by: Who
    fn: str
    args: dict
    result: typing.Any = None
    error: str = ""
    who: Who | None = None  # the agent that did it


class Shared:
    """An object several agents use. Methods marked with @tool become their tools. The docstring of the class is shown to them."""

    def __new__(cls, *args, **kwargs):
        s = object.__new__(cls)
        which = digest([str(a) for a in args if isinstance(a, (str, Path))])[:6]  # these say which one it is; keywords are settings
        b, s._id = now.BRANCH.get(), ""
        s._place = b.next(f"{cls.__name__}:{which}") if b else f"{cls.__name__}:{which}"  # where it is made, not where somebody is the first to use it
        return s

    def __init_subclass__(cls, **kw: typing.Any) -> None:
        super().__init_subclass__(**kw)
        if not cls.__name__.isascii():
            raise TypeError(f"{cls.__name__}: the name of a Shared begins the names of its tools, and models take only a-z, 0-9 and _ there")

    def __reduce__(self):
        raise TypeError("it is a Shared object itself")

    def tools(self) -> list[Callable]:
        return [getattr(self, n) for n in dir(type(self)) if hasattr(getattr(type(self), n), "_tool")]

    def shown(self) -> typing.Any:
        """What the page shows of this object, in place of its attributes: lists and dicts of entries. It is asked again after every change.
        In an entry `state`, names of agents, and keys of other entries of the same list are recognized."""

    def joined(self, who: Who) -> str | None | Awaitable[str | None]:
        "Somebody that uses this starts a task. The text is told to them."

    def left(self, who: Who):
        "Their task is over or paused."

    def ended(self, job: Job):
        "Something this object started is over. Unless you define this, whoever had it started is told the result."
        tell(job.by, f"{job.fn}{f' by {job.who}' if job.who else ''} is over ({job.id}).", *([f"It failed: {job.error}"] if job.error else ["Result:", job.result]))

    # State. An attribute is kept as a list of pickled pieces; _saved has their hashes, _first the pieces of attributes never stored so far.

    def _pickles(self) -> dict[str, list[tuple[str, bytes]]]:
        out = {}
        for k, v in vars(self).items():
            if not k.startswith("_"):
                try:
                    out[k] = [(kind, pickle.dumps(p, 5)) for kind, p in _pieces(v)]
                except Exception as e:
                    raise TypeError(f"{type(self).__name__}.{k} cannot be saved ({e}). Start its name with _ and it is made anew on each run") from None
        return out

    def _bind(self, store, id: str):
        self._id = id
        self._first = self._pickles()
        self._saved = {k: _hashes(v) for k, v in self._first.items()}
        with store.together():
            for k, v in self._first.items():  # -1: as the program has made it, only to look at
                if len(v[0][1]) < 1 << 20:
                    store.db.execute("insert or replace into pieces values(?,?,-1,?,?)", (id, k, *v[0]))
        for k in [r["attr"] for r in store.all("select distinct attr from pieces where shared=? and n>=0 and attr!=?", id, SHOWN)]:
            given = getattr(self, k, None)
            self._load(store, k)
            if isinstance(given, Agent):  # the flow has it in its hand, and may have used it already
                setattr(self, k, given if given.name else _back(given, getattr(self, k)))
        self._show(store)

    def _load(self, store, attr: str):
        rows = store.all("select kind, data from pieces where shared=? and attr=? and n>=0 order by n", self._id, attr)
        setattr(self, attr, _join([(r["kind"], r["data"]) for r in rows]))
        self._saved[attr] = _hashes([(r["kind"], r["data"]) for r in rows])
        self._first.pop(attr, None)

    def _show(self, store):
        "What is only for the eye must not stop a run."
        if type(self).shown is not Shared.shown:
            try:
                data = pickle.dumps(plain(self.shown()), 5)
            except Exception as e:
                data = pickle.dumps(f"{type(e).__name__}: {e}", 5)
            store.db.execute("insert or replace into pieces values(?,?,0,'',?)", (self._id, SHOWN, data))

    def _save(self, store) -> Callable[[], None] | None:
        "Write what changed, if anything. The returned function is called once that is committed."
        new = self._pickles()
        changed = {k: _hashes(v) for k, v in new.items() if _hashes(v) != self._saved.get(k)}
        if not changed:
            return None
        for k, hashes in changed.items():
            old = [] if k in self._first else self._saved.get(k, [])
            for n, (kind, data) in enumerate(new[k]):
                if n >= len(old) or old[n] != hashes[n]:
                    store.db.execute("insert or replace into pieces values(?,?,?,?,?)", (self._id, k, n, kind, data))
            if len(old) > len(hashes):
                store.db.execute("delete from pieces where shared=? and attr=? and n>=?", (self._id, k, len(hashes)))
        self._show(store)

        def committed():
            self._saved.update(changed)
            for k in changed:
                self._first.pop(k, None)
        return committed

    def _undo(self, store):
        "Put back what a failed stretch changed, and leave everything else alone."
        for k in [k for k in vars(self) if not k.startswith("_")]:
            try:
                same = _hashes([(kind, pickle.dumps(p, 5)) for kind, p in _pieces(getattr(self, k))]) == self._saved.get(k)
            except Exception:
                same = False
            if same:
                continue
            was = vars(self).pop(k)
            if k in self._first:
                setattr(self, k, _back(was, _join(self._first[k])))
            elif k in self._saved:
                self._load(store, k)
                setattr(self, k, _back(was, getattr(self, k)))


def _pieces(v) -> list[tuple[str, object]]:
    if type(v) in (list, dict) and len(v) > CUT:
        items, kind = (v, "list") if type(v) is list else (list(v.items()), "dict")
        return [(kind, items[i:i + CUT]) for i in range(0, len(items), CUT)]
    return [("", v)]


def _join(pieces: list[tuple[str, bytes]]):
    if not pieces[0][0]:
        return pickle.loads(pieces[0][1])
    items = [x for _, data in pieces for x in pickle.loads(data)]
    return items if pieces[0][0] == "list" else dict(items)


def _back(now, then):
    "What was stored, made of the present objects where they are the same: a tool that sleeps may have one of them in its hand."
    if type(now) is type(then) and isinstance(now, Agent):
        now.__dict__ = vars(then)
        return now
    if type(now) is not type(then) or type(then) not in (list, dict):
        return then
    same = defaultdict(list)
    for x in list(now.items() if type(now) is dict else now):
        with contextlib.suppress(Exception):  # what cannot be saved was not
            same[pickle.dumps(x, 5)].append(x)
    old = [same[d].pop(0) if same[d := pickle.dumps(x, 5)] else x for x in (then.items() if type(then) is dict else then)]
    now.clear()
    (now.update if type(now) is dict else now.extend)(old)
    return now


def _hashes(pieces) -> list[bytes]:
    return [hashlib.blake2b(kind.encode() + b":" + data, digest_size=16).digest() for kind, data in pieces]


class Step:
    """What one tool, hook or recorded step does. `by` is the row (call or step) it does it for.
    Each stretch is one transaction; what it asked for outside the store happens after the commit."""

    def __init__(self, store, by: int, owner: Shared | None = None, hook: str = "", changes: Callable[[], None] = lambda: None):
        self.store, self.by, self.owner, self.hook, self.changes = store, by, owner, hook, changes
        self.touched: dict[Shared, None] = {owner: None} if owner else {}
        self.after: list[Callable[[], None]] = []
        self.changed = False  # has it done anything others may notice?

    @contextmanager
    def stretch(self):
        try:
            with self.store.together():
                token = now.STEP.set(self)
                try:
                    yield
                finally:
                    now.STEP.reset(token)
                if done := [f for s in self.touched if (f := s._save(self.store))] + self.after:
                    self.changes()
        except BaseException:
            for s in self.touched:
                s._undo(self.store)
            self.after.clear()
            raise
        self.changed, self.after = self.changed or bool(done), []
        for f in done:
            f()

    async def beside(self, coro: Coroutine):
        "A task that a tool has made, in gather() or so. What it changes is kept like what the tool itself does."
        return await _stretches(coro, self, lambda out: None)

    def do(self, fn: Callable, last: Callable[[typing.Any], None] = lambda out: None):
        "Run a function with this step, `last` in the commit of its last stretch. Awaitable if the function is async."
        with self.stretch():
            out = _as(self.owner, fn)
            if not inspect.isawaitable(out):
                last(out)
                return out
        return _stretches(out, self, last)


@types.coroutine
def _stretches(coro, step: Step, last):
    "Runs a coroutine with every stretch between two awaits in a transaction of its own."
    go, arg, cut = coro.send, None, None
    while True:
        with step.stretch():
            try:
                waiting_for = go(arg)
            except StopIteration as e:
                last(e.value)
                return e.value
            except asyncio.CancelledError as e:  # what it has put right on its way out holds
                cut = e
        if cut:
            raise cut
        try:
            arg = yield waiting_for
            go = coro.send
        except BaseException as e:
            go, arg = coro.throw, e
