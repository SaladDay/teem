"""The command line: look at a run and speak with its agents."""
import argparse
import importlib
import json
import os
import shutil
import signal
import sys
import textwrap
import time

from .look import STATES, ago, alive, at, find, person, story
from .store import Store

TELLS = {"told": "told by {}", "refused": "{} was refused", "failed": "{} failed", "done": "delivered", "gaveup": "gave up", "text": "says", "human": "a human said",
         "asks": "asks a human", "waits": "waits", "retry": "asks its model again", "trouble": "trouble", "error": "error"}


def main():
    p = argparse.ArgumentParser(prog="teem", description="Look at a run and speak with its agents. Without a command: how things stand.")
    p.add_argument("-r", "--run", metavar="FOLDER", help="the folder of the run; otherwise the newest one in ./.teem")
    sub = p.add_subparsers(dest="command", metavar="")
    for name, what in (("show", "what an agent was told, what it did and what it delivered"), ("enter", "walk into the conversation of an agent: speak with it, interrupt it"),
                       ("tell", "say something to an agent and go on")):
        c = sub.add_parser(name, help=what)
        c.add_argument("agent")
    c.add_argument("text")
    web = sub.add_parser("web", help="look at the run in a browser")
    web.add_argument("--port", type=int, default=0)
    for c in sub.choices.values():  # behind the command as well
        c.add_argument("-r", "--run", metavar="FOLDER", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.command != "web":  # teem | head. The page has to outlive a browser that goes away
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        folder = find(a.run)
        store = Store(folder / "run.db")
        if a.command == "show":
            show_agent(store, person(store, a.agent))
        elif a.command == "web":
            from .web import serve
            serve(folder, a.port)
        elif a.command:
            speak(folder, person(store, a.agent), getattr(a, "text", ""))
        else:
            show_run(at(store), f"-r {a.run} " if a.run else "")
    except (LookupError, OSError, ValueError, RuntimeError) as e:
        sys.exit(f"teem: {e.args[0] if isinstance(e, LookupError) else e}")
    except KeyboardInterrupt:
        pass


def show_run(run, where: str = ""):
    agents = sorted(run.agents, key=lambda a: (STATES.index(a.state), -a.since))
    count = {s: sum(a.state == s for a in agents) for s in STATES}
    print(f"{run.folder}  {run.state}  {ago(run.started, run.ended)}")
    print(", ".join([f"{len(agents)} agent{'' if len(agents) == 1 else 's'}", *(f"{n} {word(s)}" for s, n in count.items() if n)]) + (f"   {run.tokens:,} tokens" if run.tokens else "")
          + (f"   ${run.cost:.2f}" if run.cost else ""))
    if run.error:
        print(f"\n{run.error}")
    rows = [a for a in agents if a.state != "done"]
    rows += [a for a in agents if a.state == "done"][:max(0, 40 - len(rows))]
    if rows:
        print()
    wide, line = max((len(a.name) for a in rows), default=0), shutil.get_terminal_size().columns
    for a in rows:
        print(f"{a.name:<{wide}}  {word(a.state):<8} {ago(a.since):>6}  {a.task}  {' '.join((a.note or a.doing).split())}".rstrip()[:max(line, 60)])
    if len(rows) < len(agents):
        print(f"... and {len(agents) - len(rows)} that are done")
    if needy := [a.name for a in agents if a.state in ("asking", "held")]:
        print(f"\nNeeds you: teem {where}enter {needy[0]}")


def show_agent(store: Store, a):
    print(f"{a['name']}  {a['model']}\n{a['folder']}")
    for c in store.all("select * from calls where agent=? order by id", a["name"]):
        print(f"\n{c['task']}  {word(c['state'])}")
        for k, v in json.loads(c["args"], object_hook=named).items():
            print(indent(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"))
        if c["result"]:
            result = json.loads(c["result"], object_hook=named)
            print(textwrap.indent(f"-> {result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)}", "  "))
    print()
    for e in story(store, a["name"], 60):
        print(f"{time.strftime('%H:%M:%S', time.localtime(e['at']))}  {TELLS.get(e['kind'], '{}').format(e['what'] or 'the run')}")
        if e["text"]:
            print(textwrap.indent(short(e["text"]), " " * 10))


def speak(folder, a, text: str):
    if not a["session"]:
        raise RuntimeError(f"{a['name']} has not started yet")
    live = alive(folder)
    if text and not live:
        raise RuntimeError(f"{folder} is not running, so {a['name']} would not hear it. " + (
            "It is done: add a line to the flow and start the program again" if at(Store(folder / "run.db")).state == "done" else "Start the program again"))
    module, _, name = a["harness"].partition(":")
    harness, home = getattr(importlib.import_module(module), name)(), (folder / "home" / name.lower()).resolve()
    if text:
        harness.speak(home, a["session"], text)
        if not Store(folder / "run.db").one("select 1 from calls where agent=? and state='open'", a["name"]):
            print(f"{a['name']} has delivered already, so this changes nothing in the flow. Its answer: teem show {a['name']}", file=sys.stderr)
        return
    if not live:
        print(f"{folder} is not running. You can speak with {a['name']}, but nothing of it reaches the flow.", file=sys.stderr)
    command, env = harness.door(home, a["session"], live)
    os.chdir(folder / a["folder"])
    os.execvpe(command[0], command, {**os.environ, **env})


def named(d: dict):
    "Of a file only its name."
    return d["name"] if "$file" in d else d


def word(state: str) -> str:
    return "gave up" if state == "gaveup" else state


def short(text: str, lines: int = 12) -> str:
    rows = [r if len(r) <= 400 else r[:400] + "…" for r in text.strip().splitlines()]
    return "\n".join(rows[:lines] + ([f"... {len(rows) - lines} more lines"] if len(rows) > lines else []))


def indent(text: str) -> str:
    return textwrap.indent(short(text), "  ")


if __name__ == "__main__":
    main()
