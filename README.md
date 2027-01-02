# Teem

Write multi-agent programs in plain Python. Every agent is a full [OpenCode](https://opencode.ai) session in a folder of its own, with a shell, web search, your models, skills and MCP servers. You can walk in and talk to it, or interrupt it.

[中文](README.zh.md) · [Guide](docs/guide.md) · [Examples](examples) · [Design principles](docs/principles.md) · [How it works inside](DESIGN.md)

![A run in the browser](docs/page.png)

`teem web` draws a run from the program and its record, with nothing to set up: the whole plan before the first agent begins, then who works, talks and waits. Here it is three squads with a board each, benchmarks that stand in line, reviews that send back, and one agent who needs an answer from you.

## Design ideas

- An agent is an object. `Reader()` is somebody new; keep it in a variable and it remembers. So the code shows who knows what.
- A task is a method without code. Its docstring is the job, its types say what goes in and what has to come out. You get a `bool` or a list and have nothing to parse.
- How they work together is a function that you write. Squads, pipelines, votes and leads are a few lines of Python each, so Teem has no modes for them, only 17 names to import.
- What they share is an object too: a board, a queue, a library of theorems. You write the class, and its methods are their tools.
- Code decides whether a result counts. The type has to fit and your checks have to pass. What fails goes back to the agent with the reason.
- What is done stays done. Stop the program, change it, start it again: only what is missing or has changed is done.

## A program

One agent reads each file. For every bug it reports, another one tries to make it happen:

```python
import sys

from teem import Agent, File, GaveUp, gather, run, task


class Reader(Agent):
    """You read code closely and report only what you are sure of."""

    @task
    async def find(self, file: File) -> list[str]:
        """List the bugs in this file: the line, what is wrong, an input that shows it.
        An empty list if there are none."""


class Skeptic(Agent):
    @task
    async def happens(self, file: File, bug: str) -> bool:
        """Somebody reports this bug. Try to make it happen, with a small program
        in your own folder. Is it real?"""


async def check(path: str) -> list[str]:
    file = File(path)
    try:
        bugs = await Reader().find(file)
        real = await gather(*(Skeptic().happens(file, bug) for bug in bugs))
    except GaveUp as e:  # costs us this file, not the whole run
        return [f"{path}: {e}"]
    return [f"{path}: {bug}" for bug, ok in zip(bugs, real) if ok]


async def main(paths: list[str]) -> list[str]:
    return sum(await gather(*(check(path) for path in paths)), [])


print("\n".join(run(main(sys.argv[1:]), folder=".teem/bugs")))
```

```bash
python bugs.py src/*.py     # five small files: 16 agents, 79 seconds
python bugs.py src/*.py     # one file changed, one added: only these two are read
teem web                    # in another terminal: who works on what, and who needs you
```

Almost the same program has gone through 191 files of Python's standard library: 651 agents, 64 at once, about 30 minutes, 11.4 million tokens (cache not counted). It was killed once and stopped once, and nothing was done twice. Teem runs on one machine; 3,000 agents with a pretend model took 2.3 GB of memory there.

## Any way of working together

| You want | You write |
|---|---|
| One after the other | `await Editor().edit(await Writer().draft(topic))` |
| All at once | `await gather(*(Reader().find(file) for file in files))` |
| Until nobody objects | `while problem := await Critic().review(text): text = await writer.revise(problem)` |
| Two of three have to agree | `sum(await gather(*(Skeptic().happens(file, bug) for _ in range(3)))) >= 2` |
| Three ways from the same point | `await gather(*(Worker(knows=scout).build(way) for way in ways))` |
| A squad with a board | `with scope(Board(topic)): await gather(*(Member().look_into(part) for part in parts))` |
| A lead who hires | `with scope(Team()): await Lead().reach(goal)` |

`Board` and `Team` are classes of your own. A method of the board tells the others with `tell(agent, "...")`, and they hear it while they work. One of the team calls `start(Worker.build, part)`, and somebody new begins. The [examples](examples) have such classes to copy: a board, workers to hire, a queue for long computations, a git repository for a whole team, a contest for the best score.

## Install

```bash
pip install git+https://github.com/SaladDay/teem
npm install -g @opencode/cli        # 2.7 or newer. Start `opencode` once and say /connect
```

It takes Linux, macOS or WSL and Python 3.11 or newer. Put the `model` you want into your `opencode.json` or into a class; otherwise OpenCode picks one, perhaps a free one on its own servers, and your files go there. Agents have the rights of your user: [SECURITY.md](SECURITY.md) says what that means and how to fence them in.

Your coding agent can write the program and run it: install the skill with `npx skills add SaladDay/teem` and say "Use teem to find the real bugs in src".

[Changes](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [MIT licence](LICENSE)
