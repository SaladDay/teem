"""What an agent is: only data. How it runs is in run.py."""
import asyncio
import difflib
import functools
import inspect
import typing
import weakref
from collections.abc import Callable
from pathlib import Path

from . import now
from .harness import Harness, OpenCode
from .values import Spec, Who, digest, plain, source

F = typing.TypeVar("F", bound=Callable)
everybody: "weakref.WeakSet[Agent]" = weakref.WeakSet()  # a run gives them names; the next one in the same program begins anew


class Principle:
    """A rule. The text is always in the agent's mind; `check(result)`, if given, is run on every result it submits.

    None, True or "" is fine, False refuses with the text of the rule, a string refuses with that reason, so does whatever the check raises.
    `caller()` is the agent, `caller().inputs` its arguments, `caller().folder` its folder.
    """

    def __init__(self, text: str, check: Callable | None = None):
        self.text, self.check = inspect.cleandoc(text), check
        inside = [check.func, check.args, check.keywords] if isinstance(check, functools.partial) else \
            [getattr(getattr(check, "__self__", check), "__dict__", None), getattr(check, "__defaults__", None),
             *(c.cell_contents for c in getattr(check, "__closure__", None) or ())]
        # another one when the check is edited, or gets other values: old results are then checked again
        self.digest = digest([self.text, source(check), *(source(x) if callable(x) else plain(x) for x in inside)])

    async def judge(self, value) -> str:
        "Why the check refuses this value, or ''. A check that is not async runs in a thread."
        try:
            if inspect.iscoroutinefunction(self.check):
                out = await self.check(value)
            else:
                out = await asyncio.to_thread(self.check, value)
                if inspect.isawaitable(out):
                    out = await out
        except AssertionError as e:
            return str(e) or self.text
        except Exception as e:  # what an agent delivers may break the check: a refusal like any other
            return f"{type(e).__name__}: {e}"
        if out is not None and not isinstance(out, (bool, str)):
            raise TypeError(f"the check of {self!r} returned {type(out).__name__}; it has to return None, a bool or a string")
        return "" if out in (None, True) else self.text if out is False else out

    def __repr__(self):
        return f"Principle({self.text.splitlines()[0][:60]!r})"


def _code(src: str) -> bytes:
    space = {}
    exec(src, space)
    return space["f"].__code__.co_code


# `raise NotImplementedError` is there for type checkers that complain about a missing return.
_EMPTY = {_code(f"{a}def f(self, x):\n    'doc'\n    {b}") for a in ("", "async ") for b in ("", "...", "pass", "raise NotImplementedError")}


class GaveUp(Exception):
    "An agent did not deliver: it said it cannot be done, fell silent, or its model refuses the request."

    def __init__(self, reason: str, who: str = "", row: int = 0):
        super().__init__(f"{who}: {reason}" if who else reason)
        self.reason, self.who, self.row = reason, Who(who), row


class Task:
    "`Worker.build`: one thing a class of agents can do."

    def __init__(self, fn):
        if not inspect.isfunction(fn):
            raise TypeError("@task goes on a method")
        where = fn.__qualname__
        if not (fn.__doc__ or "").strip():
            raise TypeError(f"{where}: the docstring is the task. Write what has to be done")
        code = fn.__code__
        if code.co_code not in _EMPTY or set(code.co_consts) - {fn.__doc__, None, ...} or set(code.co_names) - {"NotImplementedError"}:
            raise TypeError(f"{where}: a @task has no code. The agent does the work; code belongs in the flow")
        if "return" not in fn.__annotations__:
            raise TypeError(f"{where}: say what must be delivered with a return type, or -> None")
        self.spec, self.owner = Spec(fn), None
        if not self.spec.method:
            raise TypeError(f"{where}: the first parameter is self")
        self.__name__, self.__qualname__, self.__doc__, self.__module__, self.__wrapped__ = fn.__name__, where, fn.__doc__, fn.__module__, fn

    def of(self, owner: type) -> "Task":
        t = object.__new__(Task)
        t.__dict__.update(self.__dict__)
        t.owner, t.__qualname__ = owner, f"{owner.__qualname__}.{self.spec.name}"
        return t

    def __get__(self, agent, owner):
        t = self.of(owner)
        if agent is None:
            return t

        async def call(*args, **kwargs):
            return await now.running().rows.call(agent, t, args, kwargs)
        call.__name__, call.task, call.agent = t.__qualname__, t, agent
        return call

    def __call__(self, *args, **kwargs):
        raise TypeError(f"{self.__qualname__} needs somebody to do it: {self.owner.__name__ if self.owner else 'Worker'}().{self.spec.name}(...)")

    @property
    def digest(self) -> str:
        return digest([self.__qualname__, self.spec.digest])


def task(fn: F) -> F:
    "A method without code. Docstring = the task, parameters = inputs, return type = what must be delivered."
    return Task(fn)  # type: ignore[return-value]


_ADDS = ("skills", "principles", "uses")
_SETS = ("harness", "model", "tools", "folder")


class Agent:
    """A kind of agent. The class docstring says who it is. An instance is one agent with one conversation:
    calling it again continues that conversation."""

    harness: Harness = OpenCode()
    "`OpenCode(config={...})`, laid over your own settings. All agents of a run share one."
    model: str = ""
    '"provider/model" or "provider/model#variant". Without it, the one in your opencode.json.'
    tools: list[str] = ["*"]
    'What it may use of OpenCode: ["*"] is everything, ["read", "grep"] only these. With "question" it may ask a person.'
    skills: list[str | Path] = []
    "Folders with a SKILL.md, besides those you have in OpenCode. Added to those of the parent class."
    principles: list[Principle | str] = []
    "Rules it always has in mind, some with a check of its results. Added to those of the parent class."
    uses: list[type] = []
    "The classes of the shared objects it uses; a `scope` provides the objects. Added to those of the parent class."
    folder: str = ""
    "A name. Agents with the same one share a working folder."

    name: str = ""
    "Given by the run with its first task, like worker-1."

    def __new__(cls, *args, **kwargs):
        everybody.add(a := object.__new__(cls))
        return a

    def __init__(self, *, role: str = "", knows: "Agent | str | None" = None, **settings):
        """`role`: who this one is, besides what the docstring of the class says of all.
        `knows`: it begins with the conversation another one has had so far, but is somebody else from now on, with a folder of its own.
        A tool may give the name of that one, and may take somebody who is at work."""
        for k, v in settings.items():
            if k not in _ADDS + _SETS:
                raise TypeError(f"{type(self).__name__} has no setting {k!r}{_near(k) or '.'} Inputs go into the task: {type(self).__name__}().task(...)")
            setattr(self, k, added(k, getattr(type(self), k), v) if k in _ADDS else v)
        _check(self)
        self._given = settings | {"role": role}
        self._row: int | None = None  # row of the last call
        if isinstance(knows, str) and not now.STEP.get():
            raise TypeError(f"{type(self).__name__}(knows=...) takes an agent. Only a tool may give a name")
        self._knows = knows and (getattr(knows, "name", knows), None if now.STEP.get() else knows._row)  # a tool means all it has done, whoever has asked for it

    def __getstate__(self):
        "One that is kept in a Shared object stays the same one. How far the flow has got with it is not kept: a restart begins with its first line."
        return {**vars(self), "_row": None}

    def __init_subclass__(cls, **kw: typing.Any) -> None:
        super().__init_subclass__(**kw)
        for k, v in vars(cls).items():
            if k.startswith("_") and k != "__init__" or k in _ADDS + _SETS:
                continue
            what = f"{cls.__qualname__}.{k}"
            if k == "__init__":
                raise TypeError(f"{what}: an agent class has no __init__. Inputs go into the task, settings into the class or {cls.__name__}(model=...)")
            if isinstance(v, Task):
                if hasattr(Agent, k):
                    raise TypeError(f"{what}: this name is taken, call the task something else")
            elif inspect.iscoroutinefunction(v):
                raise TypeError(f"{what}: put @task on it")
            else:
                raise TypeError(f"{what} is not a setting of an agent" + (". Who all of them are is the docstring of the class" if k == "role" else _near(k)))
        cls._own = {k: added(k, [], vars(cls)[k]) for k in _ADDS if k in vars(cls)}
        for k in _ADDS:
            total = []
            for c in reversed(cls.__mro__):  # each class once, also with several parents
                total = added(k, total, vars(c).get("_own", {}).get(k, []))
            setattr(cls, k, total)
        _check(cls)

    @classmethod
    def tasks(cls) -> dict[str, Task]:
        return {n: t for n in dir(cls) if isinstance(t := getattr(cls, n), Task)}


def added(k, a, b):
    if not isinstance(b, (list, tuple)):
        raise TypeError(f"{k} is a list")
    for x in b:
        if k == "uses" and not isinstance(x, type):
            raise TypeError(f"uses lists classes; the scope provides the objects: uses = [{type(x).__name__}]")
    return [*a, *(x for x in b if x not in a)]


def _check(a):
    if "/" in a.folder or a.folder in (".", ".."):
        raise ValueError(f"folder is a name, not a path: {a.folder!r}. Agents with the same name share a folder. "
                         "What they should work on goes into the task, as a File or an absolute path")


def _near(k: str) -> str:
    near = difflib.get_close_matches(k, _ADDS + _SETS, 1)
    return f", did you mean {near[0]!r}?" if near else ""


def rule(p: Principle | str) -> Principle:
    return p if isinstance(p, Principle) else Principle(p)
