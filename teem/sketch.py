"""What a flow is going to do, read from its source before it begins: whom it will ask, whose results go to whom, who shares what.
A guess, and only looked at: the page draws it dotted until the agents are there. Nothing of the program is run for it."""
import ast
import builtins
import inspect
import math
import os
import textwrap
import typing
from collections import ChainMap

from .agent import Agent, Task
from .shared import Shared

MOST = 200  # steps. Who has more sees enough of them
LIBRARY = os.path.dirname(os.__file__)


class V(typing.NamedTuple):
    "What is known of a value: the steps whose results are in it, and the thing itself if the source tells."
    of: frozenset = frozenset()
    it: object = None


class Actor:
    "One agent of the flow, or so many alike. What it was asked for it shares with those that are picked out of many."
    def __init__(self, cls: type[Agent], times: int, steps: list[int] | None = None):
        self.cls, self.times, self.steps = cls, times, [] if steps is None else steps


class Each(typing.NamedTuple):
    "[Worker() for _ in parts]: what every one of them is, how many there are, and how many such lists."
    it: object
    n: int = 0  # nobody knows
    lists: int = 1


class OneOf(typing.NamedTuple):
    "`for a in (Lead(), Worker())`"
    all: list


class Doing(typing.NamedTuple):
    "`worker.build`"
    who: list[Actor]
    task: str


class Object(typing.NamedTuple):
    "A shared object, and the kinds of agents it was made with: Tasks(Worker)."
    cls: type[Shared]
    kinds: tuple
    id: int
    n: int  # so many of them were made there, 0: nobody knows
    loops: list  # in which it was made


class Scope(typing.NamedTuple):
    "`scope(Board(), repo)`"
    objects: tuple


class Inner(typing.NamedTuple):
    "A function inside of a function."
    tree: ast.AST
    names: ChainMap
    world: dict


def sketch(flow) -> dict[str, list[dict]]:
    """The steps of a flow that has not begun, and its rooms: the scopes in which something is shared. Of each step: kind of the agent, task, n (how many
    do it beside each other, 0: nobody knows), ups (the steps it rests on), room (-1: none), by (the object that starts it, or ""), phase (those with a
    smaller one come before it), loops (around it, each has a number: what is in the same ones happens as often), maybe (behind an `if` or a `while`).
    Of each room: up (the one around it, or -1), things (classes of shared objects), n, name (the function it is in), loops."""
    s = _Sketch()
    try:
        s.function(flow.cr_code, _tree(flow.cr_code), ChainMap({k: V(it=v) for k, v in flow.cr_frame.f_locals.items()}), flow.cr_frame.f_globals)
    except Exception:  # whatever a program may look like, it has to run
        return {"steps": [], "rooms": []}
    return {"steps": s.steps, "rooms": s.rooms}


class _Sketch:
    def __init__(self):
        self.steps: list[dict] = []
        self.times, self.phase = [1], 0
        self.loops: list[int] = []
        self.rounds = self.maybe = 0
        self.objects: list[Object] = []  # in force here
        self.rooms: list[dict] = []
        self.room, self.name = -1, ""  # the one in which the line is that is read now, and the function
        self.made: dict[tuple, int] = {}  # by what is in a room, which one it is
        self.many = 0  # objects
        self.reading: list = []  # functions, so that one that calls itself is read once

    # functions and statements

    def function(self, code, tree, names: ChainMap, world: dict) -> V:
        if code in self.reading:
            return V()
        out, before = [], (getattr(self, "out", None), getattr(self, "world", None), self.name)
        self.out, self.world, self.name = out, world, tree.name if self.reading else ""
        self.reading.append(code)
        try:
            self.body(tree.body, names)
        finally:
            self.reading.pop()
            self.out, self.world, self.name = before
        return out[0] if len(out) == 1 else _sum(out)

    def body(self, statements, names):
        for s in statements:
            before = len(self.steps)
            self.statement(s, names)
            self.phase += len(self.steps) > before

    def statement(self, s, names):
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names[s.name] = V(it=Inner(s, names, self.world))
        elif isinstance(s, ast.Return):
            self.out.append(self.value(s.value, names) if s.value else V())
        elif isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            v = self.value(s.value, names) if s.value else V()
            for t in s.targets if isinstance(s, ast.Assign) else [s.target]:
                _bind(t, v, names)
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            over = self.value(s.iter, names)
            it, n = _every(over.it)
            _bind(s.target, V(over.of, it), names)
            self.repeated(n, lambda: self.body(s.body, names))
            self.body(s.orelse, names)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            inside, room = len(self.objects), self.room
            for i in s.items:
                v = self.value(i.context_expr, names)
                if i.optional_vars:
                    _bind(i.optional_vars, v, names)
                if isinstance(v.it, Scope):
                    self.enter(v.it.objects)
            self.body(s.body, names)
            del self.objects[inside:]
            self.room = room
        else:
            for name, part in ast.iter_fields(s):
                if name in ("body", "orelse", "finalbody"):
                    self.perhaps(part, names) if isinstance(s, (ast.If, ast.While)) else self.body(part, names)
                for p in part if isinstance(part, list) else [part]:
                    if isinstance(p, ast.expr):
                        self.value(p, names)
                    elif isinstance(p, (ast.ExceptHandler, ast.match_case)):
                        self.perhaps(p.body, names)

    def perhaps(self, statements, names):
        "What may be left out: then everything has the value that it had before."
        before = dict(names.maps[0])
        self.maybe += 1
        self.body(statements, names)
        self.maybe -= 1
        for k, v in names.maps[0].items():
            if k in before and before[k] is not v:
                names.maps[0][k] = V(before[k].of | v.of, before[k].it if v.it is None else v.it)

    def enter(self, objects: tuple):
        "What was made before a loop is shared by all that it goes round: they stand in one room, and if there is more, each of them in his own one in it."
        far = [o for o in objects if len(o.loops) < len(self.loops)]
        near = [o for o in objects if o not in far]
        for some, n, loops, name in ((far, far[0].n if far else 0, far[0].loops if far else [], ""), (near, math.prod(self.times), [*self.loops], self.name)):
            if some:
                key = (self.room, *(o.id for o in some))
                if key not in self.made:
                    self.made[key] = len(self.rooms)
                    self.rooms.append({"up": self.room, "things": [o.cls.__name__ for o in some], "n": n, "name": name, "loops": loops})
                self.room = self.made[key]
        self.objects += objects

    def repeated(self, n: int, do):
        self.times.append(n)
        self.rounds += 1
        self.loops.append(self.rounds)
        try:
            return do()
        finally:
            self.times.pop()
            self.loops.pop()

    # values

    def value(self, e, names) -> V:
        if isinstance(e, ast.Constant):
            return V(it=e.value)
        if isinstance(e, ast.Name):
            return names[e.id] if e.id in names else V(it=self.world.get(e.id, getattr(builtins, e.id, None)))
        if isinstance(e, ast.NamedExpr):
            v = self.value(e.value, names)
            _bind(e.target, v, names)
            return v
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            v, n = self.each(e, e.generators, names.new_child())
            return V(v.of, Each(v.it, n, math.prod(self.times)))
        if isinstance(e, ast.Attribute):
            return _part(self.value(e.value, names), e.attr)
        if isinstance(e, ast.Subscript):
            v, at = self.value(e.value, names), self.value(e.slice, names)
            return V(v.of | at.of, _picked(v.it, at.it, isinstance(e.slice, ast.Slice)))
        if isinstance(e, ast.Call):
            return self.call(e, names)
        if isinstance(e, ast.Dict) and all(isinstance(k, ast.Constant) for k in e.keys):
            parts = self.beside(e.values, names)
            return V(_sum(parts).of, {k.value: p.it for k, p in zip(e.keys, parts)})
        parts = self.beside([p for p in ast.iter_child_nodes(e) if isinstance(p, ast.expr)], names)
        if isinstance(e, (ast.Tuple, ast.List, ast.Set)) and not any(isinstance(p, ast.Starred) for p in e.elts):
            return V(_sum(parts).of, [p.it for p in parts])  # so many
        return V(_sum(parts).of, parts[0].it if isinstance(e, (ast.Await, ast.Starred)) else None)

    def beside(self, parts, names) -> list[V]:
        "gather(squad(a), squad(b), writer.look()): all of them begin at the same time."
        begin, end, out = self.phase, self.phase, []
        for p in parts:
            self.phase = begin
            out.append(self.value(p, names))
            end = max(end, self.phase)
        self.phase = end
        return out

    def each(self, e, loops, names) -> tuple[V, int]:
        "What comes out of a comprehension each time, and how often."
        if not loops:
            return _sum([self.value(p, names) for p in (e.key, e.value)]) if isinstance(e, ast.DictComp) else self.value(e.elt, names), 1
        over = self.value(loops[0].iter, names)
        it, n = _every(over.it)
        if loops[0].ifs:  # nobody knows who passes
            it, n = _as_many(it, 0), 0
        _bind(loops[0].target, V(over.of, it), names)
        for i in loops[0].ifs:
            self.value(i, names)
        v, more = self.repeated(n, lambda: self.each(e, loops[1:], names))
        return v, n * more

    def call(self, e, names) -> V:
        owner = self.value(e.func.value, names) if isinstance(e.func, ast.Attribute) else V()
        f = _part(owner, e.func.attr) if isinstance(e.func, ast.Attribute) else self.value(e.func, names)
        values = self.beside([*e.args, *(k.value for k in e.keywords)], names)
        given, named = values[:len(e.args)], {k.arg: v for k, v in zip(e.keywords, values[len(e.args):])}
        every = [*given, *named.values()]
        of = _sum([f, *every]).of | {a.steps[-1] for v in every for a in _agents(v.it) if a.steps}  # with Worker(knows=scout) as well
        if isinstance(f.it, type) and issubclass(f.it, Agent):
            return V(of, Actor(f.it, math.prod(self.times)))
        if isinstance(f.it, type) and issubclass(f.it, Shared):
            self.many += 1
            kinds = tuple(v.it for v in every if isinstance(v.it, type) and issubclass(v.it, Agent))
            return V(of, Object(f.it, kinds, self.many, math.prod(self.times), [*self.loops]))
        if getattr(f.it, "__module__", "") == "teem.run" and f.it.__name__ == "scope":
            return V(of, Scope(tuple(o for v in every for o in (v.it if isinstance(v.it, list) else [v.it]) if isinstance(o, Object))))
        if isinstance(f.it, Doing):
            return _sum([self.ask(a, f.it.task, of) for a in f.it.who])
        if f.it is range and all(isinstance(v.it, int) for v in every) and every:
            return V(of, range(*(v.it for v in given)))
        if isinstance(f.it, Inner):
            return self.function(f.it.tree, f.it.tree, f.it.names.new_child(_given(f.it.tree, given, named)), f.it.world)
        if _own(f.it):
            fn = inspect.unwrap(f.it)
            tree = _tree(fn)
            return self.function(fn.__code__, tree, ChainMap(_given(tree, given, named)), fn.__globals__)
        if isinstance(e.func, ast.Attribute):  # found.append(x), queue.put(x): what goes in comes out again
            if (it := _inside(owner.it, e.func.attr)) is not None:  # or parts.items()
                return V(of, it)
            _bind(e.func, V(of, given[0].it if given else None), names)
        return V(of, _handed(f.it, [v.it for v in given], [isinstance(a, ast.Starred) for a in e.args]))

    # agents

    def ask(self, who: Actor, task: str, of: frozenset, by: str = "", again: tuple = ()) -> V:
        name, last = f"{who.cls.__qualname__}.{task}", who.steps[-1] if who.steps else None
        if last is not None and (self.steps[last]["task"], self.steps[last]["phase"]) == (name, self.phase):
            return V(frozenset([last]))
        if len(self.steps) >= MOST:
            return V(of)
        uses, me = [o for o in self.objects if issubclass(o.cls, tuple(who.cls.uses))], len(self.steps)
        who.steps.append(me)
        self.steps.append({"kind": who.cls.__name__, "task": name, "n": who.times, "ups": sorted(of if last is None else of | {last}), "phase": self.phase,
                           "room": self.room, "by": by, "loops": [*self.loops], "maybe": self.maybe > 0})
        for o in uses:  # whom a tool of the object may start
            for kind in dict.fromkeys([*o.kinds, *_mentions(o.cls, set())]):
                if (o.cls, kind) not in again:
                    for t in list(kind.tasks())[:1]:
                        self.ask(Actor(kind, 0), t, frozenset([me]), o.cls.__name__, (*again, (o.cls, kind)))
        return V(frozenset([me]))


def _part(v: V, name: str) -> V:
    "worker.build, or asyncio.gather"
    who = [a for a in (v.it.all if isinstance(v.it, OneOf) else [v.it]) if isinstance(a, Actor)]
    if who:
        able = [a for a in who if isinstance(getattr(a.cls, name, None), Task)]
        return V(v.of, Doing(able, name)) if able else v
    return V(v.of, getattr(v.it, name, None) if inspect.ismodule(v.it) else None)


def _tree(f):
    return ast.parse(textwrap.dedent(inspect.getsource(f))).body[0]


def _own(f) -> bool:
    "A function of the program itself, not of a library."
    if not inspect.isfunction(f) or f.__module__.partition(".")[0] == "teem":
        return False
    file = inspect.unwrap(f).__code__.co_filename
    return "site-packages" not in file and not file.startswith(LIBRARY) and file[:1] != "<"


def _mentions(x, seen: set) -> list[type[Agent]]:
    "The kinds of agents in the source of a shared class, and in the functions it calls."
    out: list[type[Agent]] = []
    for c in [c for c in x.__mro__ if issubclass(c, Shared) or c.__module__ == x.__module__ or c in seen] if isinstance(x, type) else [x]:
        if c is Shared or c is object or c in seen:
            continue
        seen.add(c)
        world = vars(inspect.getmodule(c)) if isinstance(c, type) else inspect.unwrap(c).__globals__
        for n in ast.walk(_tree(c if isinstance(c, type) else inspect.unwrap(c))):
            it = world.get(n.id) if isinstance(n, ast.Name) else None
            if isinstance(it, type) and issubclass(it, Agent) and it.tasks():
                out.append(it)
            elif _own(it):
                out += _mentions(it, seen)
    return out


def _given(tree, given: list[V], named: dict) -> dict[str, V]:
    "The parameters of a function, with what is known of them."
    a = tree.args
    names = [p.arg for p in (*a.posonlyargs, *a.args)]
    said = [*[None] * (len(names) - len(a.defaults)), *a.defaults]  # what it is if nothing is given
    out = {p.arg: _constant(d) for p, d in zip(a.kwonlyargs, a.kw_defaults)} | {n: given[i] if i < len(given) else _constant(d) for i, (n, d) in enumerate(zip(names, said))}
    if a.vararg:
        out[a.vararg.arg] = _sum(given[len(names):])
    if a.kwarg:
        out[a.kwarg.arg] = _sum([v for k, v in named.items() if k not in out])
    return out | {k: v for k, v in named.items() if k in out}


def _constant(e) -> V:
    return V(it=e.value) if isinstance(e, ast.Constant) else V()


def _bind(target, v: V, names):
    if isinstance(target, ast.Name):
        names[target.id] = v
    elif isinstance(target, (ast.Tuple, ast.List)):  # writer, text = Writer(), ""
        each = v.it if isinstance(v.it, list) and len(v.it) == len(target.elts) else [None] * len(target.elts)
        for t, it in zip(target.elts, each):
            _bind(t, V(v.of, it), names)
    elif isinstance(target, ast.Starred):
        _bind(target.value, V(v.of), names)
    elif isinstance(target, (ast.Attribute, ast.Subscript)):  # a part of something: that now has it in it
        while isinstance(target, (ast.Attribute, ast.Subscript)):
            target = target.value
        if isinstance(target, ast.Name):
            at = next((m for m in names.maps if target.id in m), names.maps[0])
            was = at.get(target.id, V())
            at[target.id] = V(was.of | v.of, Each(v.it) if isinstance(v.it, Actor) else was.it)


# Lists of agents, as they go through a program: made in one line, handed on in another one

def _every(x) -> tuple[object, int]:
    "What a loop over this has in its hand, and how often it goes round. 0: nobody knows."
    if isinstance(x, Each):
        return x.it, x.n
    if isinstance(x, (list, tuple, dict, set, frozenset, range)):
        who = [a for a in x if isinstance(a, Actor)]
        return (OneOf(who) if who else None), len(x)
    return x if isinstance(x, (Actor, OneOf)) else None, 0


def _as_many(x, n: int):
    "The same ones, but so many of them."
    return Actor(x.cls, n, x.steps) if isinstance(x, Actor) else [_as_many(i, n) for i in x] if isinstance(x, list) else x


def _picked(x, at, several: bool):
    "people[0], people[1:]"
    if isinstance(x, Each):
        return Each(_as_many(x.it, 0)) if several else _as_many(x.it, x.lists)
    try:
        return x[at] if isinstance(x, (list, tuple, dict)) and not several else None
    except (LookupError, TypeError):
        return None


def _inside(x, method: str):
    "parts.items()"
    if isinstance(x, dict) and method in ("items", "keys", "values"):
        return list(getattr(x, method)())
    if isinstance(x, Each) and method in ("items", "values"):
        return x if method == "values" else x._replace(it=[None, x.it])
    return None


def _handed(f, given: list, stars: list[bool]):
    "What the functions give back that are handed a list."
    if getattr(f, "__name__", "") == "gather":
        return given[0] if stars == [True] else None if any(stars) else given
    if f in (list, tuple, sorted, reversed, set, iter) and given:
        return given[0]
    if f in (next, min, max) and given and isinstance(given[0], Each):
        return _as_many(given[0].it, given[0].lists)
    if f in (zip, enumerate):
        every = [_every(x) for x in given]
        return Each([None] * (f is enumerate) + [it for it, _ in every], max((n for _, n in every), default=0))
    return None


def _agents(x) -> list[Actor]:
    return [x] if isinstance(x, Actor) else _agents(x.it) if isinstance(x, Each) else [a for i in x for a in _agents(i)] if isinstance(x, list) else []


def _sum(values: list[V]) -> V:
    "All of them together. What it is can be said if there is only one."
    known = [v.it for v in values if v.it is not None]
    return V(frozenset().union(*(v.of for v in values)), known[-1] if known and isinstance(known[-1], (Actor, Each, Object)) else None)
