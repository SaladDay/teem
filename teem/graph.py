"""A run as a graph. Its points are tasks: what one agent was asked for once. What each of them came after, and in which scope it was given,
is not guessed from what the agents are called: it is the structure of the program, and the store knows it."""
import json
import zlib
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

from .store import Store
from .things import things

NEVER = float("inf")


@dataclass
class Given:
    "A task that somebody was given."
    who: str  # the agent
    task: str  # Worker.build
    about: str  # how the input begins that tells it from the others with this task
    state: str  # open, done, gaveup. Of an open one the state of its agent says more
    result: str  # how it begins, as JSON, or why the agent gave up
    made: float
    told: float  # when the agent heard of it, after the queue. 0 = not yet
    ended: float  # 0 = not yet
    knows: str  # the task in whose conversation this one goes on: what the same agent did before, or with `knows=` another one
    by: str  # the task in which it was started
    parts: str | list[str]  # whose results went into it, or who had just looked at these results before. A name stands for a set that several share, see `Graph.sets`
    after: str | list[str]  # what was over when the program went on to this one, also where no result was passed on
    scope: str
    rules: list[int] = field(default_factory=list)  # its own, besides those of the scopes around it


@dataclass
class Scope:
    "`with scope(...)`: who is called inside shares its objects, and its rules hold for them."
    up: str  # the one around it
    things: list[str]
    rules: list[int]
    about: str = ""  # an input that all inside have in common, and not everybody else


@dataclass
class Graph:
    tasks: dict[str, Given]
    scopes: dict[str, Scope]
    sets: dict[str, list[str]]  # tasks after which several others came. Written once, or a hundred that wait for a hundred would be ten thousand lines
    last: list[str]  # with whom it ended: those whose work the flow has returned, or those who gave up when nobody caught it


def places(s: Store, calls: list) -> tuple[dict[int, dict], dict[str, Scope]]:
    "In which scope each call was made, the rules of its agent, and after which calls; and the scopes."
    inside = {d["call"]: d for e in s.all("select data from events where kind='inside'") for d in [json.loads(e["data"])]}
    scopes = {id: Scope(*of) for id, of in (s.know("scopes") or {}).items()}
    if inside:
        _meet(scopes)
        return {c["id"]: inside.get(c["id"]) or {"scope": "", "rules": []} for c in calls}, scopes
    for id, t in things(s).items():  # an older run: an object belongs to the branch on which it was made
        if t.branch:
            scopes.setdefault(f"flow/{t.branch}", Scope("", [], [])).things.append(id)
    return {c["id"]: {"scope": next((id for id in scopes if c["place"].startswith(id + "/")), ""), "rules": []} for c in calls}, scopes


def _meet(scopes: dict[str, Scope]):
    "Who is given the same object in several scopes beside each other shares it: there is one more scope around all of these."
    where, groups = defaultdict(list), defaultdict(list)
    for id, scope in scopes.items():
        for t in scope.things:
            where[t].append(id)
    for t, ids in where.items():
        if len(ids) > 1 and len({scopes[id].up for id in ids}) == 1:
            groups[tuple(ids)].append(t)
    for ids, shared in sorted(groups.items(), key=lambda x: -len(x[0])):
        if len(up := {scopes[id].up for id in ids}) > 1:  # one of them is already in such a scope without the others
            continue
        scopes[f"with {shared[0]}"] = Scope(up.pop(), shared, [])
        for id in ids:
            scopes[id].up = f"with {shared[0]}"
            scopes[id].things = [t for t in scopes[id].things if t not in shared]


def abouts(calls: list, where: dict[int, dict], scopes: dict[str, Scope]) -> dict[int, str]:
    """Of each call the input that tells it from the others. What all in a scope were given is said of the scope, a goal that everybody was given tells
    as little as a bare number, and what another one has made and passed on is no subject. Of those that tell all apart the shortest is a name."""
    results, inputs = {c["id"]: c["result"] or "" for c in calls}, {}
    for c in calls:
        made = [results.get(u, "") for u in json.loads(c["uses"])]
        inputs[c["id"]] = [(key, type, text) for key, type, text in json.loads(c["given"]) if not (made and type == "array") and not any(_is(text, type, r) for r in made)]
    inside = defaultdict(list)
    for c in calls:
        at = where[c["id"]]["scope"]
        while at:
            inside[at].append(c["id"])
            at = scopes[at].up
    texts, common = {id: {(key, text) for key, type, text in all if type == "text"} for id, all in inputs.items()}, {}
    for at, ids in inside.items():
        if len(ids) < len(calls) or len(inside) > 1:
            common[at] = {x for x in set.intersection(*(texts[i] for i in ids)) if any(x not in t for t in texts.values())}
    told = defaultdict(set)
    for x in common.values():
        for key, text in x:
            told[key].add(text)
    for at, x in common.items():
        scopes[at].about = min(x, key=lambda x: (-len(told[x[0]]), len(x[1])), default=("", ""))[1]
    values, most = defaultdict(set), defaultdict(int)
    for c in calls:
        at = where[c["id"]]["scope"]
        while at and len(inside[at]) > 1:
            inputs[c["id"]] = [i for i in inputs[c["id"]] if (i[0], i[2]) not in common.get(at, ())]
            at = scopes[at].up
        for key, _, text in inputs[c["id"]]:
            values[c["task"], key].add(text)
    for (task, _), x in values.items():
        most[task] = max(most[task], len(x))

    def rank(task: str, key: str, type: str) -> tuple:
        x = values[task, key]
        return (type not in ("text", "array", "object"), len(x) == 1, type == "array", len(x) < .9 * most[task], len(x) > 1 and sum(map(len, x)) / len(x))
    ranks = {k: rank(*k) for k in {(c["task"], key, type) for c in calls for key, type, _ in inputs[c["id"]]}}
    return {c["id"]: min(inputs[c["id"]], default=("", "", ""), key=lambda i, c=c: ranks[c["task"], i[0], i[1]])[2] for c in calls}


def _is(text: str, type: str, result: str) -> bool:
    "Is this input the whole result of somebody? Of both only the beginning is known."
    return result.startswith(json.dumps(text[:120], ensure_ascii=False)[:-1]) if type == "text" else result.replace(" ", "").startswith(text[:120].replace(" ", ""))


def graph(s: Store, calls: list, where: dict[int, dict], scopes: dict[str, Scope], about: dict[int, str], copies: dict[str, int]) -> Graph:
    "`calls`: the rows that are a part of the flow as it is now, those of steps as well, in order. `copies`: after which call an agent was made from another one."
    mine, memory = {c["id"] for c in calls if c["agent"]}, {}
    job = {f"job:{j['id']}": j["by"] for j in s.all("select id, by from jobs")}
    start = {c["root"]: job.get(c["root"]) or (int(c["root"].split(":")[1]) if c["root"].startswith("tool:") else 0) for c in calls}
    after, sets = {id: frozenset(x.get("after") or ()) for id, x in where.items()}, {}
    if any("after" not in where[i] or not after[i] <= mine for i in mine):  # an older run, or the program is another one now
        after = _after(calls, start)

    uses = {c["id"]: {u for u in json.loads(c["uses"]) if u in mine} for c in calls}
    sights: dict[frozenset[int], dict[int, set[int]]] = {}

    def through(id: int) -> set[int]:
        "A text that was judged and then goes on comes from the judge: he has decided it."
        if (last := after[id]) not in sights:
            seen = sights[last] = defaultdict(set)
            for u in last:
                for p in uses.get(u, ()):
                    seen[p].add(u)
        return {u for p in uses[id] for u in (sights[last].get(p) if p not in last else None) or (p,)} - {id}

    def several(ids) -> str | list[str]:
        ids = sorted(ids)
        if len(ids) < 2:
            return [str(i) for i in ids]
        name = f"set {len(ids)} {zlib.crc32(repr(ids).encode()):x}"
        sets.setdefault(name, [str(i) for i in ids])
        return name

    out = {}
    for c in calls:
        if not c["agent"]:
            continue
        by, knows = start[c["root"]], memory.get(c["agent"]) or copies[c["agent"]]
        memory[c["agent"]] = c["id"]
        out[str(c["id"])] = Given(
            c["agent"], c["task"], about.get(c["id"], ""), c["state"], (c["result"] or "")[:240], c["made"] or 0, c["told"] or 0, c["ended"] or 0,
            str(knows) if knows in mine else "", str(by) if by in mine else "", several(through(c["id"])),
            several(after[c["id"]]), where[c["id"]]["scope"], where[c["id"]]["rules"])
    return Graph(out, scopes, sets, [str(i) for i in s.know("last") or [] if i in mine])


class _Branch:
    "One asyncio task of the flow: what it did itself, one after the other, and the branches it has made."
    def __init__(self, path: str):
        self.path, self.row = path, None
        self.start, self.end = NEVER, 0.0
        self.inside: list = []  # rows and branches
        self.place = None  # the branch it came from


class _Row:
    def __init__(self, c, place: _Branch):
        self.row, self.place, self.start, self.end = c, place, c["made"] or 0, c["ended"] or NEVER


def _after(calls: list, start: dict[str, int]) -> dict[int, frozenset[int]]:
    """Of each call the last ones that were over before the program went on to it, as far as the times tell. What happened in one branch came one after the other. Of two branches that
    were there at the same time nobody knows, so neither comes before the other; but where all of them had ended before the next began, there is an order."""
    branches: dict[str, _Branch] = {}

    def branch(path: str, root: str) -> _Branch:
        if path not in branches:
            b = branches[path] = _Branch(path)
            if path != root:
                b.place = branch(path.rpartition("/")[0], root)
                b.place.inside.append(b)
        return branches[path]

    for c in calls:
        b = branch(c["place"] if c["agent"] else c["place"].rpartition("/")[0], c["root"])
        b.inside.append(_Row(c, b))
    for b in sorted(branches.values(), key=lambda b: -b.path.count("/")):  # the innermost first
        b.start, b.end = min(i.start for i in b.inside), max(i.end for i in b.inside)
    group: dict[int, int] = {}  # of each item, in which group of its branch it is. Those of one group overlap
    groups: dict[str, list[list]] = {}
    for b in branches.values():
        b.inside.sort(key=lambda i: i.start)
        own, end = groups.setdefault(b.path, []), 0.0
        for i in b.inside:
            if not own or i.start >= end:
                own.append([])
            own[-1].append(i)
            group[id(i)], end = len(own) - 1, max(end, i.end)
    lone = {p: [i for i in b.inside if i.row is not None] for p, b in branches.items()}
    when = {p: [i.end for i in rows] for p, rows in lone.items()}  # they never overlap, so this is in order
    before: dict[int, frozenset[int]] = {}
    sinks: dict[tuple[str, int], frozenset[int]] = {}

    def ends(items: list) -> frozenset[int]:
        "The tasks with which these were over."
        last, out = max((i.start for i in items), default=0), set()
        for i in items:
            if i.end > last or i.start == last:
                if i.row is None:
                    out |= ends(i.inside)
                else:
                    out |= {i.row["id"]} if i.row["agent"] else before.get(id(i), frozenset())
        return frozenset(out)

    everything = sorted((i for b in branches.values() for i in (*b.inside, *([b] if not b.place else []))),
                        key=lambda i: (i.start, (i.path if i.row is None else i.place.path).count("/") + (i.row is not None), i.row["id"] if i.row is not None else 0))
    out = {}
    for i in everything:
        home, got = i.place, frozenset()
        if home:
            n = group[id(i)]
            k = bisect_right(when[home.path], i.start) - 1
            own = lone[home.path][k] if k >= 0 and lone[home.path][k] is not i and group[id(lone[home.path][k])] == n else None
            over = [j for j in groups[home.path][n] if j.row is None and j.end <= i.start and (not own or j.end > own.start)] if i.row is not None else []
            if own or over:
                got = ends([*([own] if own else []), *over])
            elif n:
                got = sinks.get((home.path, n - 1)) or sinks.setdefault((home.path, n - 1), ends(groups[home.path][n - 1]))
        if not got:
            root = (i.path if i.row is None else home.path).split("/")[0]
            got = before.get(id(home), frozenset()) if home else frozenset([start[root]] if start.get(root) else [])
        before[id(i)] = got
        if i.row is not None and i.row["agent"]:
            out[i.row["id"]] = got - {i.row["id"]}
    return out
