"""Hiring. A file to copy; team.py uses it.

    class Planner(Agent):
        uses = [Team]

    with scope(Team(Worker)):      # whom a planner can hire
        await Planner().plan(...)

Role and boundary belong to a person and stay. Name, goal and stop belong to a piece of work, and the next one has others. So whoever can be
hired has one task, and it takes these three. Who can hire others is said by `uses`.
"""
import inspect
from contextlib import suppress
from dataclasses import dataclass

from teem import Agent, Shared, caller, look, start, stop, tell, tool


@dataclass
class Work:
    boss: str  # who has given it
    who: Agent  # who does it
    job: str
    state: str = "working"  # done, failed, stopped
    why: str = ""  # it has failed


class Team(Shared):
    """People you hire. Everybody works at the same time as the others and as you, and knows only what you write, so write all that is needed.
    You are told each result as soon as it is there. Never ask for it: hire for what you can, then wait. The first results usually change
    what is worth doing next, so give out what builds on them only when you have read them."""

    def __init__(self, *kinds: type[Agent]):
        "Whom one can hire."
        self.work: dict[str, Work] = {}  # by its name
        self._kinds = {k.__name__.lower(): k for k in kinds}

    def joined(self, who):
        about = {name: [k.__doc__, *(t.__doc__ for t in k.tasks().values())] for name, k in self._kinds.items()}
        return "\n\n".join(["You can hire:", *(f"{name}: " + "\n".join(inspect.cleandoc(t) for t in texts if t) for name, texts in about.items())])

    @tool
    def hire(self, kind: str, name: str, role: str, boundary: str, goal: str, stop: str) -> str:
        """Somebody new, with their first piece of work.
        name: this work in a few words that tell an outsider what it is for. Each has its own.
        role: who they are and what they are good at. boundary: what they must not touch or decide.
        goal: what there has to be in the end, and how one sees that it is right.
        stop: when it is done, when to give it up, and what to do when they are stuck."""
        if kind not in self._kinds:
            raise ValueError(f"you can hire: {', '.join(self._kinds)}")
        _filled(role=role, boundary=boundary)
        return self._begin(self._kinds[kind](role=f"{role}\nNot yours: {boundary}"), name, goal, stop)

    @tool
    def assign(self, who: str, name: str, goal: str, stop: str) -> str:
        "Another piece of work for somebody you have hired. They keep their role and boundary, and remember all they have done. Name, goal and stop as in hire."
        return self._begin(self._mine(who)[0].who, name, goal, stop)

    @tool
    def say(self, who: str, text: str):
        "Say something to somebody at work: a correction, an answer, news. They hear it at their next step."
        self._open(who)
        tell(who, f"From {caller()}, who has hired you:", text)

    @tool
    def stop(self, who: str):
        "End what somebody is at. You can assign something else to them."
        for w in self._open(who):
            with suppress(ValueError):  # it has ended already, together with something of yours
                stop(w.job)
            w.state = "stopped"

    @tool
    def overview(self) -> str:
        "The work you have given out, how it stands, and what those at work are doing."
        doing = {a.name: a.doing or a.note for a in look().agents}
        return "\n".join(f"{w.who.name}  {w.state}  {name}: {doing.get(w.who.name, '') if w.state == 'working' else w.why}"
                         for name, w in self.work.items() if w.boss == caller()) or "None yet."

    def ended(self, job):
        name, w = next((name, w) for name, w in self.work.items() if w.job == job.id)
        w.state, w.why = "failed" if job.error else "done", job.error
        tell(w.boss, f"{w.who.name}, {name}: " + (f"failed: {job.error}" if job.error else "done. The result:"), *([] if job.error else [job.result]))

    def _begin(self, who: Agent, name: str, goal: str, stop: str) -> str:
        _filled(name=name, goal=goal, stop=stop)
        if len(name) > 80:
            raise ValueError("the name is too long: a few words. The rest belongs into goal")
        if old := self.work.get(name):
            raise ValueError(f"{old.who.name} has had this work, {old.state}{old.why and f': {old.why}'}. If yours is not the same, the name has to say what is different")
        [task] = type(who).tasks()
        self.work[name] = Work(caller(), who, start(getattr(who, task), name, goal, stop))
        return f"{who.name} is at it."

    def _mine(self, who: str) -> list[Work]:
        if not (work := [w for w in self.work.values() if w.who.name == who and w.boss == caller()]):
            raise ValueError(f"you have not hired {who}")
        return work

    def _open(self, who: str) -> list[Work]:
        if not (work := [w for w in self._mine(who) if w.state == "working"]):
            raise ValueError(f"{who} has nothing to do. To go on with them, assign something")
        return work


def _filled(**texts: str):
    if empty := [k for k, v in texts.items() if not v.strip()]:
        raise ValueError(f"say something about: {', '.join(empty)}")
