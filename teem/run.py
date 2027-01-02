"""A run: opening, closing, and going on after a kill."""
import asyncio
import concurrent.futures
import contextlib
import contextvars
import fcntl
import inspect
import os
import secrets
import shlex
import signal
import sys
import threading
import time
import traceback
import typing
from collections.abc import Callable, Coroutine
from pathlib import Path

from . import now, values
from .agent import GaveUp, Principle, added, everybody, rule
from .harness import Harness, HarnessError
from .jobs import Jobs
from .rows import Rows
from .shared import Shared
from .sketch import sketch
from .store import Store
from .tools import ToolServer
from .turns import Call, Turns
from .values import Who, digest, jsonable

R = typing.TypeVar("R")


class scope:
    """`with scope(board, repo, principles=[...]):` What is in force for the agents called inside.
    Agents get the objects whose types are in their `uses`."""

    def __init__(self, *shared: Shared, principles: list[Principle | str] = ()):
        for s in shared:
            if not isinstance(s, Shared):
                raise TypeError(f"{s!r} is not a Shared object{': write ' + s.__name__ + '(...)' if isinstance(s, type) else ''}")
        self.shared, self.principles = shared, [rule(p) for p in added("principles", [], principles)]
        self.calls: list[Call] = []

    def __enter__(self):
        run = now.running()
        self.up: scope | None = now.SCOPE.get()
        self.id = (self.up.id + " > " if self.up else "") + run.rows.branch().next("scope")
        for s in self.shared:
            run.rows.bind(s)
        self._token = now.SCOPE.set(self)
        return self

    def __exit__(self, *_):
        now.SCOPE.reset(self._token)
        for c in self.calls:
            now.running().turns.pause(c)
        now.running().jobs.halt("scope=? or substr(scope, 1, ?)=?", self.id, len(self.id) + 3, self.id + " > ")

    def chain(self) -> "list[scope]":
        return [self, *(self.up.chain() if self.up else [])]


class Run:
    def __init__(self, folder: Path, at_once: int = 32):
        self.folder, self.at_once = folder.absolute(), at_once
        self.closing = False
        self.working = 0  # steps, hooks, checks and started functions under way
        self.objects: dict[str, Shared] = {}
        self.contexts: dict[int, contextvars.Context] = {}  # of taken calls and steps: where their jobs run
        self.tasks: set[asyncio.Task] = set()
        self.harnesses: dict[type, tuple[Harness, asyncio.Task]] = {}

    # Opening and closing

    async def main(self, flow: Coroutine[typing.Any, typing.Any, R]) -> R:
        self.loop, self.thread = asyncio.get_running_loop(), threading.get_ident()
        self._open()
        self.store.meta(asked={k: _plain(v) for k, v in _given(flow).items()}, plan=sketch(flow), result=None, last=None)
        self.crash: asyncio.Future = self.loop.create_future()
        self.base = contextvars.copy_context()
        self.server = ToolServer(self.turns.hand)
        await self.server.open()
        self.loop.set_task_factory(_factory)
        ctx = contextvars.copy_context()
        ctx.run(now.BRANCH.set, now.Branch("flow", "flow"))
        t = asyncio.Task(flow, loop=self.loop, context=ctx)
        self.tasks.add(t)
        self.spawn(self.turns.watch())
        state = "stopped"
        try:
            await asyncio.wait({t, self.crash}, return_when=asyncio.FIRST_COMPLETED)
            state = "failed"
            if self.crash.done():
                raise self.crash.exception()
            out = t.result()
            state = "done"
            self.store.meta(result=_plain(out), last=self.rows.trace(out))
            return out
        except BaseException as e:
            last = self._reopen_gaveup(e)
            self.store.meta(error="" if state == "stopped" else _said(e, flow), last=last)
            raise
        finally:
            self.closing = True
            await self._close(state)

    def _open(self):
        self.folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not any(self.folder.iterdir()):
            (self.folder / ".gitignore").write_text("*\n")  # there are repositories in it, and API keys
        self._lock = open(self.folder / "lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(f"{self.folder} is already running") from None
        for d in ("files", "agents", "home"):  # closed to other users, also when the folder was there before and is open to them
            (self.folder / d).mkdir(mode=0o700, exist_ok=True)
        (self.folder / "run.db").touch(mode=0o600)
        try:
            self.store = Store(self.folder / "run.db", write=True)
        except BaseException:
            self._lock.close()
            raise
        now.run, values.files = self, self.folder / "files"
        for a in everybody:
            a.name, a._row = "", None
        at = self.folder.stat()
        self.mark = digest([at.st_dev, at.st_ino])[:16]  # processes carry it. It stays when the folder is moved, and a copy has another one
        self.number = (self.store.know("number") or 0) + 1
        t, know = time.time(), self.store.know
        idle = t - (know("stopped") or max(self.store.one("select max(at) from events")[0] or 0, know("started") or t))  # nobody worked then, so it does not count
        self.store.db.execute("update calls set told=told+? where state='open' and told>0", (idle,))
        self.store.meta(state="running", number=self.number, started=t, began=(know("began") or know("started") or t) + idle, stopped=None, error="")
        self.store.event("begins")
        self.rows, self.turns, self.jobs = Rows(self), Turns(self, self.at_once), Jobs(self)

    async def _close(self, state: str):
        if state == "done":  # agents that have delivered say their last words, those whose call was stopped wind down; everybody else stops here
            ends = [p.end for p in self.turns.people.values() if p.end and not (p.call and p.call.live) and not p.queue]
            ends += [t for leaving in self.turns.leaving.values() for t in leaving]
            if ends:
                with contextlib.suppress(asyncio.CancelledError):  # Ctrl-C cuts only this short
                    await asyncio.wait(ends)
        rest = [t for t in (*self.tasks, *(t for p in self.turns.people.values() for t in p.tools)) if not t.done()]
        for t in rest:
            t.cancel()
        if rest:
            await asyncio.wait(rest, timeout=10)
        await asyncio.gather(*(self._shut(t) for _, t in self.harnesses.values()))
        await self.server.close()
        self.loop.set_task_factory(None)
        late = self.crash.exception() if state == "done" and self.crash.done() else None  # a `left` that failed after the flow was over
        if late:
            state = "failed"
            self.store.meta(error=_said(late))
        self.store.event("ends")
        self.store.meta(state=state, stopped=time.time())
        self.store.close()
        self._lock.close()
        now.run = values.files = None
        if late:
            raise late

    async def _shut(self, opening: asyncio.Task):
        if opening.done() and not opening.cancelled() and not opening.exception():
            await opening.result().close()

    def _reopen_gaveup(self, e: BaseException) -> list[int]:
        "Somebody gave up or a step refused, and nobody caught it: the next run tries again. Gives the calls of those who gave up."
        found = []
        if isinstance(e, BaseExceptionGroup):
            found = [id for x in e.exceptions for id in self._reopen_gaveup(x)]
        elif isinstance(e, GaveUp) and e.row:
            found = [e.row]
            self.store.set("calls", e.row, state="open", result=None, ended=None, born=0)
            self.turns.put(e.who, e.row, "again", "You gave up on your task. The run has been started again, so something may have changed. Try once more.")
        if step := getattr(e, "_step", 0):
            self.store.set("calls", step, state="replaced")
        return found + (self._reopen_gaveup(e.__cause__) if e.__cause__ else [])

    def spawn(self, coro, context: contextvars.Context | None = None) -> asyncio.Task:
        "A task of the engine. If it fails, the run fails."
        t = asyncio.Task(coro, loop=self.loop, context=context or self.base.copy())
        self.tasks.add(t)

        def over(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                self.fail(t.exception())
        t.add_done_callback(over)
        return t

    def fail(self, e: BaseException):
        if not self.crash.done():
            self.crash.set_exception(e)

    @contextlib.contextmanager
    def works(self):
        "While this goes on, it may wake those who wait."
        self.working += 1
        try:
            yield
        finally:
            self.working -= 1

    async def use(self, harness: Harness) -> Harness:
        "One of a kind per run: its home holds the conversations, so it has to be the same one after a restart."
        kind = type(harness)
        if kind not in self.harnesses:
            async def opened():
                await harness.open(self.folder / "home" / kind.__name__.lower(), self.mark, self.turns.heard)
                return harness
            self.harnesses[kind] = harness, asyncio.Task(opened(), loop=self.loop, context=self.base.copy())
        first, opening = self.harnesses[kind]
        if repr(first) != repr(harness):
            raise RuntimeError(f"all agents of a run share one {kind.__name__}, but there are two different ones: {first} and {harness}. "
                               "Put everything into one and set it on a common parent class")
        try:
            return await asyncio.shield(opening)
        except HarnessError as e:  # nobody can work, and trying again would not help
            raise RuntimeError(str(e)) from None

    def here(self, fn: Callable):
        "Checks that are not async run in a thread; what they ask of the run is done in the thread of the run."
        if threading.get_ident() == self.thread:
            return fn()
        done = concurrent.futures.Future()

        def go():
            try:
                done.set_result(fn())
            except BaseException as e:
                done.set_exception(e)
        self.loop.call_soon_threadsafe(go, context=contextvars.copy_context())
        return done.result()

    def _about(self, name: str, row: int | None = None) -> contextvars.Context:
        "The context in which tools, hooks and checks for this agent run: that of its call."
        ctx = self.contexts[row].copy() if row else now.outside(contextvars.copy_context())
        ctx.run(now.CALLER.set, Who(name))
        root = f"tool:{row}:{secrets.token_hex(6)}"
        ctx.run(now.BRANCH.set, now.Branch(root, root, name))
        return ctx


class _Task(asyncio.Task):
    "Whoever awaits it comes after it, also if somebody else has started it."
    branch: now.Branch | None = None

    def __await__(self):
        try:
            return (yield from super().__await__())
        finally:
            if self.done() and self.branch and (b := now.BRANCH.get()):
                b.after(self.branch.news)
                b.back(self.branch)


def _factory(loop, coro, context=None, **kw):
    "Every asyncio task the flow makes becomes a branch with a path of its own."
    context = context.copy() if context else contextvars.copy_context()
    b = context.get(now.BRANCH)
    if b:
        context.run(now.BRANCH.set, b.child(coro))
    name, step = getattr(coro, "__name__", ""), context.get(now.STEP)
    if step:
        context.run(now.STEP.set, None)
        coro = step.beside(coro)
    t = _Task(coro, loop=loop, context=context, **kw)
    if b:  # what follows its end may depend on it. The first callback, so it comes before gather and the like go on
        t.branch = context[now.BRANCH]
        t.add_done_callback(lambda _: (b.after(t.branch.news), b.back(t.branch)))
    # Stopped with the run, also when nobody waits for it. But if asyncio is stopped while it starts a process, it waits for that for ever.
    if b and now.run and name != "_connect_pipes":
        now.run.tasks.add(t)
        t.add_done_callback(now.run.tasks.discard)
    return t


def _given(flow: Coroutine) -> dict:
    "The arguments of a flow that has not begun."
    at = inspect.getargvalues(flow.cr_frame)
    return {k: at.locals[k] for k in filter(None, (*at.args, at.varargs, at.keywords))}


def _said(e: BaseException, flow: Coroutine | None = None) -> str:
    "An error and the line of the program where it happened."
    while isinstance(e, BaseExceptionGroup):
        e = e.exceptions[0]
    own = Path(flow.cr_code.co_filename).parent if flow else None
    at = next((f for f in reversed(traceback.extract_tb(e.__traceback__)) if Path(f.filename).parent == own), None)
    return f"{type(e).__name__}: {e}" + (f"\n{Path(at.filename).name}, line {at.lineno}, in {at.name}" if at else "")


def _plain(x):
    "For people to look at. Not everything a flow takes and returns is plain data."
    try:
        return jsonable(values.steady(x))
    except Exception:
        return str(x)


if typing.TYPE_CHECKING:
    from asyncio import gather
else:
    async def gather(*work, return_exceptions=False):
        "asyncio.gather, except that the first error stops the other branches."
        tasks = [asyncio.ensure_future(w) for w in work]
        try:
            return await asyncio.gather(*tasks, return_exceptions=return_exceptions)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise


_one = threading.Lock()  # what is in now.py and the harness of a class belong to the run of this process


def run(flow: Coroutine[typing.Any, typing.Any, R], folder: str | Path | None = None, at_once: int = 32) -> R:
    """Run a flow: `run(main("a goal"))`. The same command goes on where the last one stopped; another folder starts afresh.
    `at_once` is how many agents work at the same time."""
    if not inspect.iscoroutine(flow):
        raise TypeError("write run(main(...)), with the arguments of the flow")
    with contextlib.closing(flow), contextlib.ExitStack() as last:  # it may not even begin
        if not _one.acquire(blocking=False):
            raise RuntimeError("a run is already open in this program. Await the other flow in this one, or start it as a program of its own")
        last.callback(_one.release)
        if not folder:
            for k, v in _given(flow).items():
                try:
                    jsonable(values.steady(v))
                except Exception:
                    raise TypeError(f"the folder of a run is named after the arguments of its flow, and {k} is not plain data: give run() a folder=") from None
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX"):
            os.environ.pop(k, None)  # set in a git hook: the agents' git would work on that repository, wherever they are
        folder = Path(folder or f".teem/{Path(sys.argv[0] or 'python').stem}-{flow.__name__}-{now.of_arguments(flow.cr_frame)}")
        print(f"teem: this run in a browser: teem -r {shlex.quote(str(folder))} web", file=sys.stderr)
        me: asyncio.Task

        async def start():
            nonlocal me
            me, main = asyncio.current_task(), threading.current_thread() is threading.main_thread()
            for s in (signal.SIGTERM, signal.SIGHUP) if main else ():  # the server would go on without us
                if signal.getsignal(s) is signal.SIG_DFL:  # not with nohup, or when the program has something of its own
                    asyncio.get_running_loop().add_signal_handler(s, lambda: me.cancelling() or me.cancel())  # a window that is closed says it twice
            return await Run(folder, at_once).main(flow)
        try:
            return asyncio.run(start())
        except (KeyboardInterrupt, asyncio.CancelledError) as e:
            if isinstance(e, asyncio.CancelledError) and not me.cancelling():  # the flow has waited for something it had cancelled itself
                raise
            print("teem: stopped. The same command goes on from here", file=sys.stderr)
            raise e.with_traceback(None) from None
