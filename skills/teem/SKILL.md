---
name: teem
description: Put several AI agents to work on one job, with a short Python program that you write with the package `teem` and run for the user. Use when the user asks for teem, a swarm, a team, or several agents (to find bugs, research and check claims, build a feature, go through many files, compete for the best solution), or asks about a run of teem.
---

# Teem

You write a small Python program in which every agent is an OpenCode session of its own, and run it. Do not do the agents' work yourself.
(If you have tools whose names begin with `teem_`, you are an agent in such a program, and this is not for you: do your task.)

This whole program is enough for most jobs that fall into pieces: one agent does a piece, another one tries what it says. Change its words and types, and add nothing else: more rounds and more
opinions cost several times as much and find little more. Nothing has to be looked up for it.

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

For another kind of job change the closest example, https://raw.githubusercontent.com/SaladDay/teem/main/examples/NAME:

| | |
|---|---|
| `team.py`, with `repo.py` and `tasks.py` beside it | a lead and workers build something in a git repository. It ends up on the branch `teem`; leave it there and tell the user: `git merge teem` |
| `report.py` | research on the web, every claim checked at its source. At most four questions, and tell the user that it takes half an hour |
| `pool.py` | compete for the best score until the time is over |
| `review.py` | write, review, revise |
| `board.py` | talk until all agree |

If something you need is missing here, it is in https://raw.githubusercontent.com/SaladDay/teem/main/docs/guide.md. You need not read the source.

- The text of a `@task` is the whole job, word for word. The agent sees it, the values of the parameters, and its own empty folder, nothing of your talk with the user. `File("/absolute/path")` puts a copy there.
- An agent that fails raises `GaveUp`, and in a `gather` that stops the others. Catch it where the program can do without that answer, as above.
- Checking and correcting ends after two rounds: say so, also to an agent that leads.
- Leave `tools` and `model` alone unless the user wants something else.

## Run it

Write the program to `.teem/NAME.py` in the folder of the user, name the `folder` of its run after it, and write `*` into `.teem/.gitignore`. Do not call it `teem.py`. If `import teem` fails: `pip install git+https://github.com/SaladDay/teem`, with Python 3.11 or newer. It also needs `opencode` 2.7. If no `model` is set in `opencode.json`, ask the user which one to take: OpenCode would pick one itself, perhaps a free one on its own servers, and send the files there.

It takes minutes or hours, so start two background commands there: `python .teem/NAME.py ARGUMENTS > .teem/log.txt 2>&1`, and a few seconds later `teem web > .teem/web.txt 2>&1`. If the user wants to close this window meanwhile, put `setsid nohup` before both and `< /dev/null &` behind. The program need not be larger for a long night: a model that fails is asked again, and after a crash the same command goes on. If they fail because your shell has no network, ask the user to let them run outside of its sandbox.

Tell the user at once, before you wait or look again, in two sentences who does what, and the address from `.teem/web.txt`, where they can watch. Whoever has that address can use the user's keys, so it is for them alone.
Look once after a minute, with `teem` and the log. `teem show NAME` has all of one agent, `teem tell NAME "..."` says something to it.
Correct mistakes and start the same command again: what is done is not done again. That holds for a `GaveUp` the program has caught, too, until the text or the inputs of that task change.
If the end of a background command wakes you, end your turn. Otherwise look every few minutes until the first line of `teem` no longer says `running`.

Then report what came out, what the checks threw out, who gave up, and what you have not checked. `teem web` goes on, so that the user can still look: say so, and stop it when they are done.
