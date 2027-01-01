"""Work that an orchestrator hands out. A file to copy; team.py uses it.

    class Planner(Agent):
        uses = [Tasks]

    with scope(Tasks(Worker)):      # every @task of Worker becomes a tool of the planner
        await Planner().plan(goal)
"""
import inspect
import typing
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from teem import Agent, Shared, caller, look, start, stop, tell, tool


@dataclass
class Handed:
    what: str
    boss: str  # who has handed it out
    to: Agent  # who does it
    job: str
    state: str = "working"  # done, failed, stopped


class Tasks(Shared):
    """Work you hand out. Everybody works at the same time as the others and as you, and knows only what you write, so write all that is needed.
    You are told each result as soon as it is there. Never ask for it: hand out what you can, then wait. The first results usually change
    what is worth doing next, so hand out what builds on them only when you have read them."""

    def __init__(self, *kinds: type[Agent]):
        "The classes of those who do the work."
        self.handed: list[Handed] = []
        self._kinds = {f"{k.__name__}_{n}".lower(): (k, n) for k in kinds for n in k.tasks()}

    def tools(self) -> list[Callable]:
        return [*(_hand_out(self, name, *kind) for name, kind in self._kinds.items()), *super().tools()]

    @tool
    def say(self, task: int, text: str):
        "Say something to whoever is at work on this task: a correction, an answer, news. They hear it at their next step."
        tell(self._open(task).to, f"From {caller()}, who gave you this task:", text)

    @tool
    def stop(self, task: int) -> str:
        "End a task early. Whoever did it can be given another one."
        t = self._open(task)
        with suppress(ValueError):  # it has ended already, together with an earlier task of yours
            stop(t.job)
        t.state = "stopped"
        return f"Stopped: {task}"

    @tool
    def overview(self) -> str:
        "The tasks you have handed out, how they stand, and what those at work are doing."
        doing = {a.name: a.doing or a.note for a in look().agents}
        return "\n".join(f"{n}  {t.state}  {t.what}  {t.to.name}: {doing.get(t.to.name, '')}"
                         for n, t in enumerate(self.handed, 1) if t.boss == caller()) or "None yet."

    def ended(self, job):
        n, t = next((n, t) for n, t in enumerate(self.handed, 1) if t.job == job.id)
        t.state = "failed" if job.error else "done"
        tell(t.boss, f"Task {n} ({t.what}) " + (f"failed: {job.error}" if job.error else "is done. The result:"), *([] if job.error else [job.result]))

    def _give(self, name: str, args: dict, by: int) -> str:
        kind, task = self._kinds[name]
        who = self._mine(by).to if by else kind()
        if not (fn := getattr(who, task, None)):
            raise ValueError(f"task {by} was done by a {type(who).__name__}, who cannot do this")
        self.handed.append(Handed(f"{name} {str(args)[:150]}", caller(), who, start(fn, **args)))
        return f"This is task {len(self.handed)}, {who.name} does it."

    def _mine(self, n: int) -> Handed:
        if not 0 < n <= len(self.handed) or self.handed[n - 1].boss != caller():
            raise ValueError(f"you have not handed out a task {n}")
        return self.handed[n - 1]

    def _open(self, n: int) -> Handed:
        if (t := self._mine(n)).state != "working":
            raise ValueError(f"task {n} is over ({t.state}). To go on with it hand out another one with by={n}")
        return t


def _hand_out(tasks: Tasks, name: str, kind: type[Agent], task: str) -> Callable:
    "The tool that hands out this task. It takes what the task takes, and `by`."
    def give(by=0, **args):
        return tasks._give(name, args, by)

    fn = inspect.unwrap(getattr(kind, task))
    hints = typing.get_type_hints(fn, include_extras=True)
    takes = [p.replace(annotation=hints.get(p.name, typing.Any), kind=p.KEYWORD_ONLY) for p in inspect.signature(fn).parameters.values() if p.name != "self"]
    takes.append(inspect.Parameter("by", inspect.Parameter.KEYWORD_ONLY, default=0, annotation=int))
    give.__name__ = give.__qualname__ = name
    give.__doc__ = f"""Hand out this task: {inspect.getdoc(fn)}
Who does it: {inspect.cleandoc(kind.__doc__ or name)}
That is somebody new. Or, with `by`, whoever did the task of this number: they remember all of it, so this is how you have something changed or continued."""
    give.__signature__ = inspect.Signature(takes, return_annotation=str)  # ty: ignore[missing-attribute]
    give.__annotations__ = {p.name: p.annotation for p in takes} | {"return": str}
    return tool(give)
