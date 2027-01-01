# Teem

Write multi-agent programs in plain Python. An agent is a class, the flow is an async function, and behind every agent is a full [OpenCode](https://opencode.ai) session that you can walk into.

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


print("\n".join(run(main(sys.argv[1:]))))
```

One agent reads each file, and for every bug it reports another one tries to make it happen. A `@task` has no code: its text is the job, word for word, its parameters are what the agent gets, its return type is what it has to deliver.

```bash
python bugs.py src/*.py     # stop it whenever you like: the same command goes on where it stopped.
                            # When you have changed a file, it looks at that one again.
                            # Closing the terminal stops it too. Over night: nohup python bugs.py src/*.py > bugs.txt &
                            # Begin with a few files: four small ones took 17 agents, two minutes and 130,000 tokens
teem web                    # in another terminal: who works on what, and who needs you
```

Or let your coding agent write the program and run it: give it [this skill](skills/teem/SKILL.md), or install it with `npx skills add SaladDay/teem`, and say "Use teem to find the real bugs in src", or whatever your job is. For a handful of files its own subagents do as well. This is for jobs that are longer, that you want to watch, stop and run again, or where code has to check the result.

![A run in the browser](docs/page.png)

[中文](README.zh.md) · [Examples](examples) · [How it works inside](DESIGN.md) · [Changes](CHANGELOG.md)

## Install

Linux or macOS, and Python 3.11 or newer; Windows only through WSL. On macOS the tests pass, but nobody has worked with it yet. There, system programs such as `bash` and `sleep` do not show whose they are: those that an agent leaves in the background go on after it has left.

```bash
pip install git+https://github.com/SaladDay/teem
npm install -g @opencode/cli        # OpenCode 2.7 or newer. Start `opencode` once and say /connect
```

[OpenCode](https://opencode.ai) does the work, with any model you have connected to it, by a key or by the [login of a plan](https://opencode.ai/docs/providers). Its settings, models, keys and logins are read and never changed. A login that ends in the middle of a run is not renewed there: open OpenCode, which does it, and start the run again.

Write the `model` you want into your `opencode.json` or into your agents. Otherwise OpenCode picks one, perhaps a free one on its own servers, and what your agents read goes there.

## An agent

```python
class Writer(Agent):
    """You write short texts for readers who know nothing about the subject."""    # who it is

    model = "provider/model"            # these are settings, see below
    principles = ["No jargon."]

    @task
    async def draft(self, topic: str) -> str:
        """Write a page about topic."""

    @task
    async def revise(self, problems: list[str]) -> str:
        """Change your text so that these problems are gone."""
```

An instance is one agent with one conversation. It remembers what it has done, and if it gets two tasks at once, it does one after the other. Another instance is somebody else.

Each works in a folder of its own, `.teem/<run>/agents/<name>`, which is empty at first. Of a `File` it gets a copy there; with an absolute path it works on the original. For a git repository take [repo.py](examples/repo.py).

```python
writer = Writer()
text = await writer.draft("tides")
text = await writer.revise(["too long"])        # knows the draft
other = Writer(knows=writer)                    # somebody new, who begins with all that this one knows
```

| Setting | Meaning |
|---|---|
| `model` | `"provider/model"` or `"provider/model#variant"`. Without it, the one in your `opencode.json` |
| `tools` | What it may use of OpenCode. Without it: everything |
| `skills` | Folders with a `SKILL.md`, besides those you have in OpenCode |
| `principles` | Rules, see below |
| `uses` | The classes of the shared objects it uses, see below |
| `folder` | A name. Agents with the same one share a working folder |
| `harness` | `OpenCode(config={...})`, laid over your own settings. All agents of a run share one, so set it on a common parent class |

`skills`, `principles` and `uses` add up with those of the parent class. `Writer(model="...")` changes a setting for one agent.

Parameters and results can be text, numbers, `bool`, `None`, `Literal`, lists, dicts, dataclasses, Pydantic models and `File`. A result that does not fit goes back to the agent. With `-> None` you only learn that it calls the task done, so better ask for a result.

If the agent says that it cannot do the task, or falls silent, or its model refuses, your flow gets a `GaveUp`:

```python
try:
    text = await Writer().draft("tides")
except GaveUp as e:
    text = await Writer(model="provider/larger-model").draft(f"tides. Somebody has given up on this: {e.reason}")
```

Say in a task what to deliver when there is nothing, or some will give up. In a `gather` one `GaveUp` stops the others too, unless you catch it around each call.

## A flow

It is an async function, with loops, conditions, exceptions and all of asyncio. `gather` is `asyncio.gather`, except that the first error stops the others. `run(main(...), at_once=32)` lets so many agents work at the same time, the others queue. In a notebook write `await asyncio.to_thread(run, main(...))`.

What is not the same every time (a clock, chance, the network, a question to a person) goes into a function with `@tool`. It is done once, and the next run gets the same answer again:

```python
@tool
def changed(since: str) -> list[str]:
    """Files that have changed since this commit."""
    return subprocess.run(["git", "diff", "--name-only", since], capture_output=True, text=True, check=True).stdout.split()
```

A `def` with `@tool` stops everything else while it runs. What takes longer is an `async def`.

## Stop, go on, change the program

A run keeps everything in `.teem/<program>-<flow>-<hash of the arguments>/`. The same command goes on where it stopped, also after a crash: what is done is not done again, and whoever was at work goes on in the same conversation. A run that is over gives its result again. Finished results come in the order in which they came the first time, so `as_completed`, `wait` or a queue decide the same way again.

When you change the program in between:

- A task is done again if its text, its types or its inputs have changed, and so is everything that uses its result. A `File` has changed when its content has; behind a path nobody looks.
- So is what comes later in the flow and uses shared objects or a shared folder, because it may have seen what the old one left there.
- A changed check looks at the old results again, and those it refuses go back to their authors. A `@tool` function is done again if its code has changed.
- A changed model, class text or rule of a class redoes nothing. A changed setting of one instance does, and so does a rule of a `scope` without a check.
- A `GaveUp` that your flow has caught stays. One that ended the program is tried again.

What is done again is done by somebody new, who knows what the old one knew before that task. What the old one left in shared objects is still there. If it should not be, make another object, by giving it another text: `Glossary("French, second try")`.

To give a finished run more to do, add a line to the flow, say `text = await writer.revise(["shorter"])`, and start it again: the writer still knows what it wrote. Other arguments are another folder, which starts from nothing, unless you name it yourself: `run(main(...), folder=".teem/tides")`.

## Objects that agents share

Methods with `@tool` become tools of all agents that use the object. The object is ordinary Python; its attributes are saved after each call and are there again in the next run, except those that begin with `_`. `__init__` runs on every start, so a random number or the time comes in as an argument, from a `@tool` function: `Game(secret())`.

```python
class Glossary(Shared):
    """How we translate names and terms. Look here before you translate one, and add what is missing."""

    def __init__(self, language: str):
        self.language, self.words = language, {}

    @tool
    def add(self, word: str, translation: str):
        """Decide for everybody how word is translated."""
        if word in self.words:
            raise ValueError(f"already decided: {self.words[word]}")        # the agent reads this
        self.words[word] = f"{translation} ({caller()})"

    @tool
    def read(self) -> dict[str, str]:
        """All words so far, and who has decided them."""
        return self.words


class Translator(Agent):
    uses = [Glossary]

    @task
    async def translate(self, chapter: str, language: str) -> str:
        """Translate this chapter."""
```

A `scope` says which object they get, and which rules hold for everybody inside, also for those who are hired there:

```python
with scope(glossary := Glossary("French"), principles=["Short sentences."]):
    chapters = await gather(*(Translator().translate(c, "French") for c in ("The brig sank.", "A diver found the brig.")))
    words = glossary.read()
```

Inside a tool, `caller()` is the name of the agent, `caller().folder` where it works, `caller().inputs` what its task was given. `tell(agent, "...")` says something to somebody, also by name, who hears it at the next step or is woken by it. In the flow `agent.name` is there from its first task on.

An object can define `joined(who)`, which runs when somebody begins a task and may return a text for them, and `left(who)`, when that is over. If agents should not get all of its tools, define `tools(self)` and return a list of those they get, as in [hunt.py](examples/hunt.py).

In the flow, call a `@tool` method, as above: that answer is kept. An attribute read there may be another one in the next run.

## An agent that leads others

`start()` in a tool lets somebody work while the caller goes on. When it is over, the caller is told the result.

```python
class Team(Shared):
    """People who work for you. Hand out what you can, then wait: you are told every result."""

    def __init__(self):
        self.people = {}

    @tool
    def hire(self, part: str) -> str:
        """Somebody new does this part. Returns their name."""
        worker = Worker()
        start(worker.build, part)
        self.people[worker.name] = worker
        return worker.name

    @tool
    def more(self, name: str, part: str):
        """Give somebody you have hired another part. They remember what they did."""
        start(self.people[name].build, part)

    @tool
    def say(self, name: str, text: str) -> bool:
        """Tell somebody something while they work. False: they are done, and hear it with their next part."""
        return tell(self.people[name], text)


class Worker(Agent):
    @task
    async def build(self, part: str) -> str:
        """Do this part, and say what others need to know about it."""


class Lead(Agent):
    uses = [Team]

    @task
    async def reach(self, goal: str) -> str:
        """Split goal, let your team do it, and put the results together."""


async def lead(goal: str) -> str:
    with scope(Team()):
        return await Lead().reach(goal)
```

`start()` also takes `Worker.build` (somebody new each time), an async function of a module, or an async method of the object. It returns an id for `stop()`. An agent cannot deliver while work it has started is going on. If the object defines `ended(job)`, that runs instead of telling the caller: `job.result` or `job.error` says how it ended, `job.who` who did it, `job.by` for whom, and `super().ended(job)` tells them.

[examples/tasks.py](examples/tasks.py) makes such tools out of any classes, [examples/team.py](examples/team.py) puts a team to work on one git repository.

## Rules that are checked

A principle is a text the agent always has in mind. With a check it is a function that runs on every result:

```python
def tests_pass(result):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=caller().folder, capture_output=True, text=True)
    return None if p.returncode == 0 else (p.stdout + p.stderr)[-3000:]


class Coder(Agent):
    principles = ["Leave no TODO.", Principle("All tests pass.", check=tests_pass)]

    @task
    async def fix(self, file: File, bugs: list[str]) -> File:
        """Deliver this file without these bugs. Write a test for each."""
```

None is fine, and so is an empty text. Any other text or an exception is the reason why not: the agent reads it, corrects and delivers again. After ten refusals it counts as given up. A check may take its time, it runs beside the flow.

## Files

Where a type says `File`, the agent delivers a path, and whoever gets the file finds it in their own folder:

```python
class Analyst(Agent):
    @task
    async def plot(self, data: File) -> File:
        """Make a picture of data."""


picture = await Analyst().plot(File("numbers.csv"))
Path("numbers.png").write_bytes(picture.bytes())    # also .text(), .name, and .path, where it can only be read
```

## What an agent can do

Everything OpenCode can do on your machine: files, shell, commands in the background, web search, web pages, helpers of its own, your skills, MCP servers, plugins and instructions. What you have forbidden in OpenCode stays forbidden. Where OpenCode would ask for permission, the answer is no, because nobody is there.

What you have once told OpenCode about web search holds here too. If it has never asked you, the searches of an agent go to one of the services it knows, picked at random. `"websearch": {"provider": "exa"}` in your `opencode.json` names one, `"websearch": false` turns it off.

`tools = ["read", "grep"]` allows only these; the names are those of [OpenCode's permissions](https://opencode.ai/docs/permissions), where `edit` also writes new files. `tools = ["*", "question"]` lets it ask a person as well.

This has a price for every agent. OpenCode's own tools are about 4,600 tokens of every prompt, a list of 164 skills was another 18,000. A local MCP server is one process per agent, and a few for the run. Leave out what a program does not need:

```python
class Lean(Agent):
    harness = OpenCode(config={
        "permissions": [{"action": "skill", "resource": "*", "effect": "deny"}],
        "mcp": {"servers": {"browser": {"type": "local", "command": ["none"], "disabled": True}}},      # your entry `browser`, replaced
    })
```

## Looking and speaking

```bash
teem                                # the newest run in .teem: who works, who waits, who needs you
teem show worker-3                  # what it was told, what it did, what it delivered
teem tell worker-3 "Use SQLite"     # it hears this at its next step
teem enter worker-3                 # its OpenCode session: talk to it, interrupt it. Also when the run is over
teem web                            # all of this in a browser
teem -r .teem/bugs-main-1a2b3c4d show reader-1    # not the newest run, but this one
```

An agent you have interrupted waits until you speak to it. If the run ends while you are in a conversation, the screen says `Connection lost`: leave it with Ctrl-C and enter again.

To see the page of a server at home: `teem web --port 8700` there, `ssh -L 8700:127.0.0.1:8700 SERVER` here, then open the address it has printed.

In your own code `look()` has the same: `.state`, `.tokens`, `.cost`, `.result` of the flow, and `.agents`, each with `.name`, `.state`, `.doing`, `.tokens` and how its last `.result` begins. Tokens that a provider reads from its cache are not counted, though often they are most of them; `.cost` has them, if OpenCode knows the price.

## How to write common things

There are no ready votes, debates, roles, graphs, budgets or schedules, on purpose: they are a few lines each, and yours will have other rules.

| | |
|---|---|
| One after the other | `await Editor().edit(await Writer().draft(topic))` |
| All at the same time | `await gather(*(Reader().find(f) for f in files))` |
| At most four of a kind | `four = asyncio.Semaphore(4)` once, then `async with four:` around each call |
| Vote | `Counter(await gather(*(Voter().choose(question) for _ in range(5)))).most_common(1)` |
| Write, review, revise | [review.py](examples/review.py) |
| Research on the web, every claim checked at its source | [report.py](examples/report.py) |
| Search in several ways, let skeptics check, until nothing new comes | [search.py](examples/search.py) |
| Compete for the best score, until the time is over | [pool.py](examples/pool.py) |
| A lead and a team in one repository | [team.py](examples/team.py) |
| A lead who writes the flow himself | [script.py](examples/script.py) |
| A queue that grows while it is worked on, with long computations | [hunt.py](examples/hunt.py) |
| Talk until all agree | [board.py](examples/board.py) |
| A person decides | [ask.py](examples/ask.py) |
| Hand over to a specialist, with the whole conversation | `await Billing(knows=desk).solve()` |
| Go on in three ways from the same point | `await gather(*(Worker(knows=scout).build(way) for way in ways))` |
| Take turns with the same files | `folder = "site"` in all classes that do |
| A stronger model for the next task | `worker.model = "provider/larger-model"` |

The first good one wins, the others stop:

```python
async def first(*work):
    tasks = [asyncio.ensure_future(w) for w in work]
    try:
        for t in asyncio.as_completed(tasks):
            with suppress(GaveUp):
                return await t
    finally:
        for t in tasks:
            t.cancel()

text = await first(Writer().draft("tides"), Writer(model="provider/other").draft("tides"))
```

What is there after half an hour, or after two million tokens:

```python
@tool
async def over(minutes: float, tokens: int):
    """Wait until one of the two is used up."""
    for _ in range(int(minutes * 12)):
        if look().tokens < tokens:
            await asyncio.sleep(5)

work = [asyncio.ensure_future(Worker().build(part)) for part in ("roof", "door")]
asyncio.ensure_future(over(30, 2_000_000)).add_done_callback(lambda _: [w.cancel() for w in work])
ready = [r for r in await asyncio.gather(*work, return_exceptions=True) if isinstance(r, str)]
```

Whoever has delivered by then counts, the others are stopped in the middle of their work. After a stop the half hour begins again, the tokens do not.

The [examples](examples) are not in the package: clone the repository, copy the one that is closest and change it. `tasks.py`, `repo.py`, `compute.py` and `board.py` are objects to take along; `team.py` needs the first two, `hunt.py` the others.

## Limits

- One machine. OpenCode's server is one process and takes in about two agents a second. The largest runs so far, on a busy machine, held to eight cores: 3,000 agents with a pretend model, two steps each, 24 minutes and 2.3 GB of memory; 651 agents with a real model, 64 at a time, 30 minutes of work and 11 million tokens.
- One run at a time in one Python process. A service that needs several starts each as a program of its own.
- It is not a sandbox. Agents have the rights of your user, and they make mistakes: in our largest run two of 651 ended a program of another agent, and three started Docker containers nobody had asked for. [One command](SECURITY.md#a-fence) keeps them inside your folder and away from Docker.
- Agents can read the folders of all others and `run.db`, where shared objects keep their state, also with `tools = ["read", "grep"]`. If they must not, give them `tools = []`: then they have only the tools of your objects.
- Ctrl-C ends everything an agent has started, except containers and what runs with an emptied environment (`env -i`). After `kill -9` of the program, what an agent has detached with `setsid` goes on until you start the same run again.
- Agents like to use the whole machine. `nice taskset -c 0-7 python program.py` holds everything they start to eight cores.
- The folder of a run holds your keys and all conversations. Do not pass it on, and do not continue or enter one that somebody has sent you. The address that `teem web` prints is as good as a shell on your machine: keep it to yourself.
- Names of `@task` and `@tool` methods, of their parameters and of `Shared` classes are ASCII.
- Type checkers complain that a `@task` returns nothing. Write `raise NotImplementedError` into it or switch the rule off: `empty-body` in mypy, `reportReturnType` in pyright, `invalid-implicit-return-in-function-with-stub-body` in ty.

## Versions

Until 1.0 a new minor version (0.2) may break your code and refuse older runs; [CHANGELOG.md](CHANGELOG.md) says what to change. A patch version (0.1.1) does neither.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT licence](LICENSE)
