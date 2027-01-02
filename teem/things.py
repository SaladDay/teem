"""What the agents share, as others can look at it: a theorem library, a board, a queue. It was pickled, often with classes of the program.
Here it becomes plain data, and nothing of the program is loaded or run."""
import builtins
import collections
import datetime
import io
import pickle
import re
import typing
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from .shared import SHOWN
from .store import Store

_SAFE = {(c.__module__, c.__name__): c for c in (
    collections.OrderedDict, collections.defaultdict, collections.deque, collections.Counter, datetime.datetime, datetime.date, datetime.time,
    datetime.timedelta, datetime.timezone, Decimal, Fraction)} | {
    ("builtins", n): getattr(builtins, n) for n in ("dict", "list", "set", "frozenset", "tuple", "str", "int", "float", "complex", "bytes", "bytearray")}


class _Bare:
    "Stands in for an object of the program: only what was stored of it."
    def __new__(cls, *args, **_):
        it = object.__new__(cls)
        vars(it).update(_args=args, _in={})
        return it

    def __setitem__(self, k, v):
        self._in[k] = v

    def append(self, v):
        self._in[len(self._in)] = v

    def __setstate__(self, state):
        for part in state if isinstance(state, tuple) else (state,):
            vars(self).update(part if isinstance(part, dict) else {})


class _Reader(pickle.Unpickler):
    def find_class(self, module, name):
        if (module, name) == ("builtins", "getattr"):  # File._of, and members of an Enum
            return lambda of, what: lambda *a: {"$file": a[0], "name": a[1]} if what == "_of" else what
        return _SAFE.get((module, name)) or type(name, (_Bare,), {})


def _plain(v, cut: int, deep: int = 0):
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, (str, datetime.date, datetime.time, datetime.timedelta, Decimal, Fraction)):
        return f"{str(v)[:cut]}…" if len(str(v)) > cut else str(v)
    if isinstance(v, _Bare):
        kept = {k: x for k, x in vars(v).items() if k[0] != "_"}
        if "_row" in vars(v):  # an agent
            return vars(v).get("name", "")
        v = kept or v._in or (v._args[0] if len(v._args) == 1 else "/".join(map(str, v._args)).replace("//", "/") or type(v).__name__)
        return _plain(v, cut, deep) if not isinstance(v, _Bare) else type(v).__name__
    if deep > 6 or isinstance(v, (bytes, bytearray)) or not isinstance(v, (dict, list, tuple, set, frozenset, collections.deque)):
        return f"{getattr(type(v), '__name__', '')}…"
    if isinstance(v, dict):
        return {str(_plain(k, cut, deep + 1)): _plain(x, cut, deep + 1) for k, x in v.items()}
    return [_plain(x, cut, deep + 1) for x in (sorted(v, key=str) if isinstance(v, (set, frozenset)) else v)]


def kind(id: str) -> str:
    "The class of an object: Board, of flow/talk:1f0c#0/Board:4f53cd#0"
    return id.rpartition("/")[2].partition(":")[0]


def kept(s: Store, only: str = "", cut: int = 20_000, most: int = 2000) -> dict[str, dict[str, typing.Any]]:
    """What the shared objects hold, as plain data: by id, like flow/Board:4f53cd#0, their attributes, or what their `shown` says.
    Texts are cut, and of a long list the newest entries are given."""
    parts: dict[tuple, list] = {}
    for r in s.all("select * from pieces where ? in ('', shared) order by shared, attr, n", only):
        if r["n"] == 0:
            parts[r["shared"], r["attr"]] = []  # it has changed since the program has made it
        parts.setdefault((r["shared"], r["attr"]), []).append(r)
    out: dict[str, dict[str, typing.Any]] = {}
    for (id, attr), rows in parts.items():
        if attr != SHOWN and (id, SHOWN) in parts:
            continue
        size, v = sum(len(r["data"]) for r in rows), None
        try:
            for r in rows if size < 1 << 24 else ():
                x = _Reader(io.BytesIO(r["data"])).load()
                x = dict(x) if r["kind"] == "dict" else x
                v = x if v is None else {**v, **x} if r["kind"] == "dict" else v + x
        except Exception as e:  # made by a class with ideas of its own
            v = f"{type(e).__name__}: {e}"
        if isinstance(v, (dict, list)) and len(v) > most:
            v = dict(list(v.items())[-most:]) if isinstance(v, dict) else v[-most:]
        v = _plain(v, cut)
        if attr == SHOWN and isinstance(v, dict) and all(isinstance(x, (list, dict)) for x in v.values()) and not any(k in x for x in v.values() for k in _STATE):
            out[id] = v  # several lists, each with its name
        else:
            out.setdefault(id, {})["" if attr == SHOWN else attr] = v
    return out


# What the page draws of it. Nothing is known about its class, so this goes by the data: dicts with the same keys speak of the same entries, an entry that names
# others rests on them, and one that names an agent has to do with that one. Who wants something else defines `shown`.

_STATE = ("state", "status", "phase")
_MEANS = {w: state for state, words in {
    "done": "done over won proved proven verified checked landed merged closed finished published passed ok accepted complete completed success resolved solved true",
    "working": "working running active doing started in_progress busy taken claimed assigned",
    "queued": "queued waiting open todo new pending planned ready free declared wanted notice false",
    "gaveup": "failed invalid error lost rejected refused broken dead crashed timeout",
    "dropped": "stopped cancelled canceled superseded dropped skipped removed withdrawn paused"}.items() for w in words.split()}
_TITLE = ("title", "name", "what", "subject", "headline", "text", "question", "goal", "task", "command", "message", "summary", "statement")
_TO = re.compile(r"(^|_)(to|for|receiver|recipient|whom)$")  # who is named there is spoken to
_BACK = re.compile(r"(^|_)(to|on|of|after|parent|needs|deps|from|before|blocks?|requires?)$")  # a number in a field called so means another entry


@dataclass
class Entry:
    "Something in a shared object: a theorem, a note, a job in a queue."
    title: str
    state: str  # done, working, queued, gaveup, dropped, or "" if it does not say
    who: list[str]  # agents it names, whoever is spoken to last, and those whose task names it
    ups: list[str]  # other entries it rests on
    lost: int = 0  # so many tries at it have failed
    said: dict = field(default_factory=dict)  # all that is kept about it


@dataclass
class Thing:
    "A shared object, as it is drawn."
    kind: str  # its class
    name: str  # a short text that it keeps: what it is about, or how it is called
    branch: str  # where in the flow it was made. "": in the flow itself
    entries: dict[str, Entry]


def things(s: Store, only: str = "", cut: int = 240) -> dict[str, Thing]:
    "What the agents share, by id."
    people, about = {a["name"]: a["state"] for a in s.all("select name, state from agents")}, defaultdict(list)
    for c in s.all("select agent, value from calls, json_each(args) where type='text' and length(value)<100 and agent!='' and state!='replaced' order by calls.id"):
        about[c["value"]].append(c["agent"])
    return {id: Thing(kind(id), next((v.strip() for v in attrs.values() if isinstance(v, str) and 0 < len(v.strip()) < 100), ""),
                      id.rpartition("/")[0].removeprefix("flow").removeprefix("/"), entries(attrs, people, about)) for id, attrs in kept(s, only, cut).items()}


def entries(attrs: dict[str, typing.Any], people: dict[str, str], about: dict[str, list[str]]) -> dict[str, Entry]:
    "What the attributes of an object speak of. `people`: the agents and their states, `about`: the agents whose task has this text as an input."
    shelves, lists = {}, {}  # attributes with a key for each entry, and lists of records
    for name, v in attrs.items():
        if isinstance(v, dict) and v and sum(k in people for k in v) * 2 <= len(v):
            shelves[name] = v
        elif isinstance(v, list) and not all(isinstance(x, str) and x in people for x in v):  # who is here is no entry
            lists[name] = v
    best = max([*shelves.items(), *lists.items()], key=lambda x: len(x[1]), default=None)
    if not best:
        return {}
    keys: dict[str, None] = {}
    if shelves:  # the largest of them, and what has to do with it
        mine, rest = {}, dict(sorted(shelves.items(), key=lambda x: -len(x[1])))
        while take := next((n for n, v in rest.items() if not mine or any(k in keys for k in v) or _names(v.values(), keys) or _names(mine.values(), v)), None):
            mine[take] = rest.pop(take)
            keys.update(dict.fromkeys(mine[take]))
        linked = {n: v for n, v in lists.items() if sum(bool(_names([x], keys)) for x in v) * 2 > len(v)}  # they speak of these entries
        if len(best[1]) <= len(keys) or best[0] in linked or best[0] in mine:
            return _shelved(keys, mine, linked, people, about)
    return _listed(best[1] if isinstance(best[1], list) else list(best[1].values()), people, about)


def _names(values, keys) -> bool:
    "Does one of these name a key?"
    return any(isinstance(x, str) and x in keys for v in values for x in _flat(v))


def _flat(v, deep: int = 0):
    for x in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else (v,)):
        if isinstance(x, (dict, list)) and deep < 2:
            yield from _flat(x, deep + 1)
        else:
            yield x


def _shelved(keys, shelves: dict[str, dict], lists: dict[str, list], people, about) -> dict[str, Entry]:
    made = [v for v in shelves.values() if sum(isinstance(x, str) and len(x.split()) > 1 for x in v.values()) * 2 > len(v)]  # texts under their names: what is ready
    out = {k: Entry("", "", [], [], said={n: v[k] for n, v in shelves.items() if k in v}) for k in keys}
    ups: dict[str, dict] = {k: {} for k in keys}
    for name, records in lists.items():
        for r in records:  # one entry, and a list of others that lead to it
            to = next((x for x in (r.values() if isinstance(r, dict) else ()) if isinstance(x, str) and x in keys), None)
            if not to:
                continue
            out[to].said.setdefault(name, []).append(r)
            out[to].state = "done" if "done" in (out[to].state, _said(r)) else ""
            if _said(r) in ("gaveup", "dropped"):
                out[to].lost += _said(r) == "gaveup"
            else:
                ups[to] |= {x: None for v in r.values() if isinstance(v, list) for x in v if isinstance(x, str) and x in keys and x != to}
    for k, e in out.items():
        facts = [v[k] for v in shelves.values() if k in v]
        told = [f for f in facts if isinstance(f, dict)]
        for x in (x for f in told for x in _flat(f) if isinstance(x, str) and x in keys and x != k):
            ups[k][x] = None
        doing = about.get(k, [])
        e.who, e.ups = list(dict.fromkeys([*doing, *(x for f in told for x in _flat(f) if isinstance(x, str) and x in people)])), list(ups[k])
        ready = any(k in v for v in made) if made else e.state == "done"  # its text is there, or a try at it went well
        e.state = next((w for f in told if (w := _said(f))), "") or next((_MEANS.get(f.lower(), "") for f in facts if isinstance(f, str) and len(f) < 16), "")
        if not e.state and (made or any(_said(r) for v in lists.values() for r in v if isinstance(r, dict))):
            e.state = "done" if ready else "working" if any(people.get(a) not in ("idle", None) for a in doing) else "queued"
    return out


def _listed(values: list, people, about) -> dict[str, Entry]:
    records = [_record(x, people) for x in values]
    by = next((f for f in ("id", "number", "key", "name") if len({str(r.get(f)) for r in records if r.get(f) not in (None, "")}) == len(records)), None)
    ids = [str(r[by]) if by else str(i) for i, r in enumerate(records, 1)]
    known, out = set(ids), {}
    for id, r in zip(ids, records):
        ups = {}
        for k, v in r.items():
            for x in v if isinstance(v, list) else (v,):
                if k != by and not isinstance(x, bool) and (isinstance(x, str) and by and x in known or isinstance(x, int) and _BACK.search(k) and str(x) in known):
                    ups[str(x)] = None
        title = next((t for k in _TITLE if isinstance(t := r.get(k), str) and t.strip()), "") or next(
            (v for k, v in r.items() if isinstance(v, str) and v.strip() and k not in (by, *_STATE) and v not in people), "")
        named = [x for to in (False, True) for k, v in r.items() if bool(_TO.search(k)) is to for x in _flat([v]) if isinstance(x, str) and x in people]
        who = list(dict.fromkeys([*named, *about.get(id if by else "", [])]))
        title = next((line.strip("# ").strip() for line in title.splitlines() if line.strip("# ").strip()), "")[:160]
        out[id] = Entry(title, _said(r), who, [u for u in ups if u != id], said=r)
    return out


def _record(x, people) -> dict:
    "An entry of a list that is no record: of a tuple its parts, and who is among them."
    if isinstance(x, list):
        parts = [y for y in x if not (isinstance(y, str) and y in people)]
        return {"text": " · ".join(f"{y:.4g}" if isinstance(y, float) else y["name"] if isinstance(y, dict) and "$file" in y else str(y) for y in parts), "parts": x}
    return x if isinstance(x, dict) else {"text": str(x)}


def _said(record: dict) -> str:
    "Its state in our words, if it says one."
    for k, v in record.items():
        if k in _STATE and isinstance(v, str):
            return _MEANS.get(v.lower().replace(" ", "_"), "")
        if isinstance(v, bool) and _MEANS.get(k) == "done":
            return "done" if v else "queued"
    return ""
