"""How a run stands. Reads the store and never writes it: the command line, the page and your own code all get the same answer from here."""
import fcntl
import json
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import now
from .graph import Graph, Scope, abouts, graph, places
from .store import Store
from .things import kind

STATES = ("asking", "held", "trouble", "working", "waiting", "queued", "paused", "gaveup", "dropped", "done")  # of an agent, those who need you first
ABOUT = ("command", "filePath", "path", "pattern", "query", "url", "description", "prompt", "code")  # what tells most in the input of a tool


@dataclass
class Seen:
    "An agent, seen from outside."
    name: str
    kind: str  # its class
    state: str  # one of STATES
    note: str  # what it asks, what it waits for, what the trouble is
    task: str  # Worker.build
    given: str  # how the input begins that says what it is about: the one in which the agents with this task differ most
    result: str  # how its last result begins, as JSON, or why it gave up
    doing: str  # the last thing it did or said, if it is at work
    since: float  # in this state since; in trouble: since it last got anywhere
    last: float  # when it last made a sound
    began: float  # when it was given its first task
    told: float  # when it heard of its last one, after the queue. 0 = not yet
    took: float  # seconds for all its tasks that are over, each from when it heard of it
    ended: float  # 0 = not yet
    tokens: int
    cost: float
    starter: str  # who has started it
    sources: list[str] = field(default_factory=list)  # whose results went into its tasks, or whose memory it began with


@dataclass
class Look:
    folder: str
    state: str  # running, done, failed, stopped, killed
    asked: dict  # the arguments of the flow
    result: object  # what the flow has returned, as plain data
    error: str
    started: float  # as if it had gone on without a break, so that `ended - started` is how long it has run
    ended: float  # when it was last seen, if it is not running
    tokens: int  # of everybody who has ever worked in it
    cost: float
    agents: list[Seen]  # who has a part in the flow as it is now
    plan: dict = field(default_factory=dict)  # what the flow was going to do, as its source says: see sketch.py
    rules: list[tuple[str, bool]] = field(default_factory=list)  # every principle that somebody works under, and whether results are checked by it


def look(folder: str | Path | None = None) -> Look:
    """How a run stands: the one we are in, or the one in `folder`, or the newest in ./.teem.
    In the flow itself every run would see something else, so there it is asked inside of a function with @tool, whose answer is kept."""
    if now.run and not folder and not now.BRANCH.get():  # beside it, in another thread
        folder = now.run.folder
    if now.run and not folder:
        if not now.STEP.get() and not now.CALLER.get():
            raise RuntimeError("look() gives another answer on every run. Put it into a function with @tool, then the flow gets the same answer again")
        return now.run.here(lambda: at(now.run.store))
    store = Store(find(folder) / "run.db")
    try:
        return at(store)
    finally:
        store.close()


def find(given: str | Path | None) -> Path:
    if given:
        return Path(given)
    if Path("run.db").exists():
        return Path()
    runs = sorted(Path(".teem").glob("*/lock"), key=lambda f: f.stat().st_mtime)  # touched whenever a run starts
    if not runs:
        raise LookupError("there is no run in ./.teem. Say where it is with -r FOLDER")
    return runs[-1].parent


def alive(folder: Path) -> bool:
    "A run holds the lock on its folder as long as its process lives."
    try:
        with open(folder / "lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def at(s: Store) -> Look:
    with s.together():  # all from one moment: the run goes on writing
        return _at(s)[0]


def whole(s: Store) -> tuple[Look, Graph]:
    "And how its tasks hang together."
    with s.together():
        seen, *rest = _at(s)
        return seen, graph(s, *rest)


def _at(s: Store) -> tuple[Look, list[sqlite3.Row], dict[int, dict], dict[str, Scope], dict[int, str], dict[str, int]]:
    """How it stands; and for its graph the calls that are a part of the flow as it is now, those of steps as well, where they were made, the scopes,
    what each call is about, and after which one somebody was copied."""
    folder = s.path.parent
    live, state, started = alive(folder), s.know("state") or "", s.know("started") or 0
    agents: dict[str, Seen] = {}
    copies: dict[str, int] = {}
    for a in s.all("select * from agents"):
        taken = live and (a["heard"] or 0) >= started  # whoever this run has not taken up does nothing
        agents[a["name"]] = Seen(a["name"], a["cls"], a["state"] if taken else "", a["note"], "", "", "", "", a["since"] or 0, a["heard"] or 0,
                                 0, 0, 0, 0, a["tokens"], a["cost"], a["parent"])
        copies[a["name"]] = json.loads(a["fork"] or "[0]")[0]  # the call after which it left the one it was made from
    own, who, given, begun = {n: a.state for n, a in agents.items()}, {}, {}, {}
    calls: list[sqlite3.Row] = []
    this, gone = s.know("number") or 0, set()
    by = {f"job:{j['id']}": j["by"] for j in s.all("select id, by from jobs")}
    for c in s.all("""select id, agent, state, root, place, prev, taken, task, uses, made, told, ended, substr(result, 1, 400) as result,
                      state='open' and root like 'tool:%' as once,
                      (select json_group_array(json_array(key, type, substr(value, 1, 240))) from json_each(args)
                       where type!='null' and value not in ('', '[]', '{}')) as given from calls order by id"""):
        above = by.get(c["root"]) or int((c["root"].split(":") + ["0"])[1])  # the call whose job or tool has asked for this one
        anew = c["state"] == "replaced" and (c["agent"] or c["taken"] < this)  # a step that failed in this run is replaced as well, but what it has done is seen
        if anew or (above in gone if above else state == "done" and c["taken"] < this):  # or the flow has come to its end without it
            gone.add(c["id"])
            continue
        if c["once"] and c["agent"] and own[c["agent"]] in ("", "idle"):  # a tool that was cut had asked for it. It will ask for a new one
            continue
        calls.append(c)
        if not c["agent"]:
            continue
        a = agents[who.setdefault(c["id"], c["agent"])]
        a.sources += [w for u in [0 if a.began else copies[a.name], *json.loads(c["uses"])] if (w := who.get(u)) and w != a.name and w not in a.sources]
        a.task, a.result = c["task"], c["result"] or ""
        if a.name not in given or c["uses"] == "[]":  # what comes from others in a later task is no new subject, only what is known about it now
            given[a.name] = c["id"]
        a.began, a.told, a.ended, begun[a.name] = a.began or c["made"] or 0, c["told"] or 0, c["ended"] or 0, c["made"] or 0
        if c["told"] and c["ended"]:
            a.took += c["ended"] - c["told"]
        # The last task counts. An idle agent with an open one, or a flow that has come to its end without it: nobody waits for that any more
        a.state = c["state"] if c["state"] != "open" else "dropped" if state == "done" else {"": "paused", "idle": "dropped"}.get(own[a.name], own[a.name])
    where, scopes = places(s, calls)
    about = abouts([c for c in calls if c["agent"]], where, scopes)
    for name, id in given.items():
        agents[name].given = about[id]
    out = [a for a in agents.values() if a.name in given]  # the others only did what is no longer in the program
    for a in out:
        if a.state == "working":
            at, a.doing = _doing(s, a.name, begun[a.name])
            a.last = max(a.last, at)
        elif a.state == "trouble":  # it goes in and out of it with every attempt
            a.since = s.one("""select min(at) from events where agent=?1 and kind='state' and json_extract(data, '$.state')='trouble'
                and id>(select coalesce(max(id), 0) from events where agent=?1 and kind in ('does', 'tool', 'text'))""", a.name)[0] or a.since
    return Look(str(folder), state if state != "running" or live else "killed", s.know("asked") or {}, s.know("result"), s.know("error") or "",
                s.know("began") or started, 0 if live else s.know("stopped") or max(s.one("select max(at) from events")[0] or 0, started),
                sum(a.tokens for a in agents.values()), sum(a.cost for a in agents.values()), out, s.know("plan") or {},
                [(text, checked) for text, checked in s.know("rules") or []]), calls, where, scopes, about, copies


def _doing(s: Store, name: str, since: float) -> tuple[float, str]:
    "The last thing it did in its present task, and when."
    e = s.one("select at, kind, data from events where agent=? and kind in ('does', 'tool', 'text') and at>=? order by id desc limit 1", name, since)
    return (e["at"], _line(e, str(s.path.parent.resolve()), s.one("select folder from agents where name=?", name)["folder"])) if e else (0, "")


def _line(e: sqlite3.Row, run: str, folder: str) -> str:
    "What somebody did or said, in one line."
    d = json.loads(e["data"])
    if e["kind"] == "text":
        return " ".join(d["text"].split())[:120]
    given, here = d.get("input", d.get("args")), f"{run}/{folder}"  # whole paths take the room of what tells something
    about = next((str(given[k]) for k in ABOUT if given.get(k)), "") if isinstance(given, dict) else ""
    about = " ".join(about.replace(here + "/", "").replace(here, ".").replace(run + "/", "").split()).removeprefix("cd . && ")
    return f"{d['name']}  {about}"[:120]


def past(s: Store, after: tuple[int, int, int] = (0, 0, 0)) -> tuple[list[list], tuple[int, int, int]]:
    """What has happened since the last event, message and call that one knows, in order, and the last ones now. Each row: when, what, who, and
    of `told` by whom and the words, of `state` which, of `does` a line and the shared object whose tool it was, of `spent` the tokens, of `refused` the text
    of the rule that did not let its result pass."""
    with s.together():
        run, folders = str(s.path.parent.resolve()), {a["name"]: a["folder"] for a in s.all("select name, folder from agents")}
        events = s.all("""select * from events where id>? and kind in
                          ('state', 'does', 'tool', 'text', 'spent', 'done', 'gaveup', 'begins', 'ends', 'refused') order by id""", after[0])
        told = s.all("select n, made, agent, sender, substr(text, 1, 240) as text from messages where n>? and kind='tell'", after[1])
        asked = s.all("select id, made, agent from calls where id>? and agent!=''", after[2])
        whose = _whose(s)
    out = [[c["made"], "asked", c["agent"]] for c in asked]
    out += [[m["made"], "told", m["agent"], m["sender"], " ".join(m["text"].split())] for m in told]
    for e in events:
        d = json.loads(e["data"])
        if e["kind"] in ("does", "tool", "text"):
            used = e["kind"] == "tool" and (d.get("shared") or whose(e["agent"], d["name"]))
            out.append([e["at"], "does", e["agent"], _line(e, run, folders[e["agent"]]), *([used] if used else [])])
        elif e["kind"] != "refused" or d.get("rule"):  # or a tool did not take what it was given
            out.append([e["at"], e["kind"], e["agent"], *(d[k] for k in {"state": ["state"], "spent": ["tokens"], "refused": ["rule"]}.get(e["kind"], ()))])
    last = [max([old, *(r[0] for r in rows)]) for old, rows in zip(after, (events, told, asked))]
    return sorted(out, key=lambda r: r[0]), (last[0], last[1], last[2])


def _whose(s: Store):
    "Whose tool it was, for runs in which that was not written down yet: that of an object with this name, made on the same branch."
    objects, places = defaultdict(list), {}
    for r in s.all("select distinct shared from pieces order by shared"):
        objects[kind(r["shared"]).lower()].append(r["shared"])

    def whose(agent: str, tool: str) -> str:
        near = next((ids for name, ids in objects.items() if tool.startswith(name + "_")), [""])
        if len(near) > 1 and not places:
            places.update((c["agent"], c["place"]) for c in s.all("select agent, place from calls where agent!='' order by id desc"))
        return near[0] if len(near) == 1 else next((id for id in near if places.get(agent, "").startswith(id.rpartition("/")[0] + "/")), "")
    return whose


def person(s: Store, name: str) -> sqlite3.Row:
    a = s.one("select * from agents where name=?", name)
    if not a:
        near = [r["name"] for r in s.all("select name from agents where instr(name, ?) limit 5", name)]
        raise LookupError(f"in {s.path.parent} there is no agent called {name}" + (f". Perhaps {', '.join(near)}?" if near else ""))
    return a


def story(s: Store, name: str, last: int = 400) -> list[dict]:
    "All that happened to an agent, in order. kind: told, does, tool, text, human, asks, waits, refused, failed, retry, trouble, error, done, gaveup."
    out = [{"at": m["made"], "kind": "told", "what": m["sender"], "text": m["text"]} for m in s.all("select * from messages where agent=?", name)]
    for e in s.all("select * from events where agent=? and kind not in ('state', 'spent', 'inside') order by id desc limit ?", name, last):
        d = json.loads(e["data"])
        if e["kind"] in ("does", "tool"):
            text = json.dumps(d.get("input", d.get("args")), ensure_ascii=False) + (f"\n-> {d['result']}" if d.get("result") else "")
        else:
            text = next((d[k] for k in ("text", "error", "note", "trace", "result") if d.get(k)), "")
            text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
        out.append({"at": e["at"], "kind": e["kind"], "what": d.get("name", ""), "text": text})
    return sorted(out, key=lambda x: x["at"])[-last:]


def ago(began: float, ended: float = 0) -> str:
    s = int((ended or time.time()) - began)
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02}m" if s < 86400 else f"{s // 86400}d"
