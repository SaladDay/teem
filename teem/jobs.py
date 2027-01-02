"""Work that a tool or hook has started and that goes on behind it."""
import asyncio
import importlib
import inspect
import json
import pickle
import sys
import traceback
import typing

from . import now
from .agent import GaveUp, Task
from .shared import Job, Step
from .values import Spec, Who, dumps

if typing.TYPE_CHECKING:
    from .run import Run
    from .turns import Call


class Jobs:
    def __init__(self, run: "Run"):
        self.run, self.store = run, run.store
        self.going: dict[int, asyncio.Task] = {}

    def halt(self, which: str, *a):
        "End jobs for now, and what they have started. They stay open."
        for r in self.store.all(f"select id from jobs where state='open' and ({which})", *a):
            self.end(r["id"])

    def end(self, job: int):
        if t := self.going.pop(job, None):
            t.cancel()
            self.halt("by in (select id from calls where root=?)", f"job:{job}")

    def open(self, c: "Call") -> list[str]:
        return [f"{r['fn'].partition(':')[2]} {r['id']}" for r in self.store.all("select id, fn from jobs where by=? and state='open'", c.id)]

    def start(self, fn, args: tuple, kwargs: dict) -> str:
        step, owner = now.STEP.get(), now.OWNER.get()
        if step.hook == "left":
            raise RuntimeError("no start() in left(): the task it would belong to is over")
        agent, fn = getattr(fn, "agent", None), getattr(fn, "task", fn)  # worker.build: this one does it, with everything it knows
        task, mine = isinstance(fn, Task), getattr(fn, "__self__", None) is owner
        if not task and not inspect.iscoroutinefunction(inspect.unwrap(fn)):
            raise TypeError(f"start() takes worker.build, Worker.build or an async function, not {fn!r}")
        ref = f":{fn.__name__}" if mine else f"{fn.__module__}:{fn.__qualname__}"
        found = fn if mine else resolve(ref)
        try:
            pickle.dumps(agent)
            lost = found is not fn and not (task and isinstance(found, Task) and found.owner is fn.owner) and fn.__qualname__
        except Exception as e:
            lost = f"what {type(agent).__name__} was given ({e})"
        if lost:
            e = TypeError(f"{lost} must be defined at the top level of a module, so that it is found again after a restart")
            self.run.fail(e)  # nothing the agent that called the tool could put right
            raise e
        spec = fn.spec if task else Spec(fn)
        stored = spec.store(spec.check(spec.bind(args, kwargs)))
        around = now.SCOPE.get()
        if agent and not agent.name:  # named now, so that whoever keeps it can speak to it
            agent.name = self.run.rows.staff(agent, around, now.Branch("", "", self.store.one("select agent from calls where id=?", step.by)["agent"]))
        id = self.store.add("jobs", shared=owner._id, scope=around.id if around else "", by=step.by, fn=ref, args=dumps(stored),
                            agent=pickle.dumps(agent) if agent else None)
        step.after.append(lambda: self.launch(id))
        return str(id)

    def resume(self, by: int):
        for r in self.store.all("select id from jobs where by=? and state='open'", by):
            self.launch(r["id"])

    def launch(self, id: int):
        if id in self.going or self.run.closing:
            return
        row = self.store.one("select * from jobs where id=?", id)
        starter = self.store.one("select agent from calls where id=?", row["by"])["agent"]
        ctx = self.run.contexts[row["by"]].copy()
        b = now.Branch(f"job:{id}", f"job:{id}", starter)
        b.after(ctx[now.BRANCH].news)
        b.last = b.base = ctx[now.BRANCH].last
        ctx.run(now.BRANCH.set, b)
        if row["fn"].startswith(":"):  # like a tool of whoever has started it
            ctx.run(now.CALLER.set, Who(starter or "flow"))
        self.going[id] = self.run.spawn(self.job(row, starter), ctx)

    async def job(self, row, starter: str):
        owner, name = self.run.objects[row["shared"]], row["fn"].partition(":")[2]
        job = Job(str(row["id"]), Who(starter or "flow"), name, json.loads(row["args"]))
        try:
            mine = row["fn"].startswith(":")
            fn = getattr(owner, name, None) if mine else resolve(row["fn"])
            if fn is None:
                raise RuntimeError(f"{job.fn} does not exist any more")
            spec = fn.spec if isinstance(fn, Task) else Spec(fn)
            job.args = spec.load(job.args)
            if isinstance(fn, Task):
                agent = pickle.loads(row["agent"]) if row["agent"] else fn.owner()
                try:
                    job.result = await self.run.rows.call(agent, fn, (), job.args)
                finally:
                    job.who = Who(agent.name)
            else:
                with self.run.works():  # a method is like a tool: what it changes in the object is kept
                    job.result = await (Step(self.store, row["by"], owner).do(lambda: fn(**job.args)) if mine else fn(**job.args))
            spec.store_result(job.result)  # what is not plain data is an error of the job, not of `ended`
        except (Exception, asyncio.CancelledError) as e:
            if isinstance(e, asyncio.CancelledError) and (self.run.closing or self.going.get(row["id"]) is not asyncio.current_task()):  # stopped by us
                raise
            job.result, job.error = None, e.reason if isinstance(e, GaveUp) else f"{type(e).__name__}: {e}"
            if not isinstance(e, GaveUp):
                self.store.event("error", starter, job=job.id, trace=traceback.format_exc())

        def last(_):
            self.store.set("jobs", row["id"], state="failed" if job.error else "done")

        await self.run.spawn(self.run.turns.hook(owner, "ended", job, row["by"], last), self.run._about(starter, row["by"]))
        self.going.pop(row["id"], None)
        if starter:
            self.run.turns.people[starter].bell.set()

    def stop(self, id: str):
        step = now.STEP.get()
        row = self.store.one("select * from jobs where id=? and state='open'", int(id)) if str(id).isdigit() else None
        if not step or not row:
            raise ValueError(f"there is no open job {id}" if step else "stop() is for tools and hooks of a Shared")
        self.store.set("jobs", row["id"], state="stopped")
        step.after.append(lambda: self.end(row["id"]))


def resolve(ref: str):
    module, _, name = ref.partition(":")
    x = sys.modules.get(module)
    try:
        x = x or importlib.import_module(module)
        for part in name.split("."):
            x = getattr(x, part)
        return x
    except (ImportError, AttributeError):
        return None
