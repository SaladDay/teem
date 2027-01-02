# Guide

How to write your own program, after the first one in the [README](../README.md). All names come from `teem` or from Python itself. [中文](guide.zh.md)

[Agents](#agents) · [The flow](#the-flow) · [Stop, go on, change](#stop-go-on-change) · [Shared objects](#shared-objects) · [Asking somebody who is at work](#asking-somebody-who-is-at-work) · [Agents that lead](#agents-that-lead) · [Rules that are checked](#rules-that-are-checked) · [Files](#files) · [What agents can do](#what-agents-can-do) · [Looking and talking](#looking-and-talking) · [Patterns](#patterns) · [Limits](#limits)

## Agents

A class is a kind of agent, and each `@task` a job for it:

```python
class Writer(Agent):
    """You write short texts for readers who know nothing about the subject."""    # who it is

    model = "provider/model"            # settings, see the table
    principles = ["No jargon."]

    @task
    async def draft(self, topic: str) -> str:
        """Write a page about topic."""

    @task
    async def revise(self, problems: list[str]) -> str:
        """Change your text so that these problems are gone."""
```

All the agent learns from you is these words and the values of the parameters. Say what to deliver when there is nothing, or some will give up.

An instance is one agent with one conversation:

```python
writer = Writer()
text = await writer.draft("tides")
text = await writer.revise(["too long"])        # knows the draft
other = Writer(knows=writer)                    # somebody new, who begins with all that this one knows
```

It works in `.teem/<run>/agents/<name>`, empty at first. A [`File`](#files) is copied there; with an absolute path it works on the original. For a git repository take [repo.py](../examples/repo.py).

Parameters and results are text, numbers, `bool`, `None`, `Literal`, lists, dicts, dataclasses, Pydantic models or `File`. What does not fit goes back to the agent. `-> None` only tells you that it calls the task done.

| Setting | Meaning |
|---|---|
| `model` | `"provider/model"` or `"provider/model#variant"` |
| `tools` | What it may use of OpenCode. Without it: [everything](#what-agents-can-do) |
| `skills` | Folders with a `SKILL.md`, besides those in your OpenCode |
| `principles` | [Rules](#rules-that-are-checked) |
| `uses` | Classes of [shared objects](#shared-objects) |
| `folder` | A name. Agents with the same one share a folder |
| `harness` | `OpenCode(config={...})`, laid over your settings. One for all agents of a run, so set it on a common parent class |

`Writer(model="...")` sets one for a single agent. `skills`, `principles` and `uses` add to those of the class and its parents.

`Writer(role="You check the dates.")` says who this one is, besides what the docstring of the class says of all. It keeps that for everything it is given to do.

If neither your agents nor your `opencode.json` name a `model`, OpenCode picks one, perhaps a free one on its own servers, and what your agents read goes there.

When an agent cannot do the task, falls silent, or its model refuses, the flow gets a `GaveUp`:

```python
try:
    text = await Writer().draft("tides")
except GaveUp as e:
    text = await Writer(model="provider/larger-model").draft(f"tides. Somebody has given up on this: {e.reason}")
```

## The flow

The flow is an async function, with all of asyncio. `run(main(...), at_once=32)` lets so many agents work at the same time. `gather` is that of asyncio, except that the first error stops the others. If they should go on, catch a `GaveUp` in each branch, as in the first program.

Every start runs the flow from its first line, with the answers that agents have given before. What may differ next time (the clock, chance, the network, a person's answer) or should happen only once (a mail, a pause) goes into a function with `@tool`. It is done once, and the next run gets the same answer:

```python
@tool
def changed(since: str) -> list[str]:
    """Files that have changed since this commit."""
    return subprocess.run(["git", "diff", "--name-only", since], capture_output=True, text=True, check=True).stdout.split()
```

A `def` holds up everything else while it runs; what takes longer is an `async def`. In a notebook write `await asyncio.to_thread(run, main(...))`.

## Stop, go on, change

After Ctrl-C, a closed terminal or a crash the same command goes on: what is done is not done again, and whoever was at work continues in the same conversation. A finished run gives its result again, or does what you have added to the flow.

```bash
nohup python program.py tides > tides.txt &       # over night
```

Everything is in `.teem/<program>-<flow>-<hash of the arguments>/`. When one of these changes, and one more file in `src/*.py` is enough, the run begins from nothing. Name the folder yourself, and only what is new is done: `run(main(...), folder=".teem/tides")`.

| You change | Done again |
|---|---|
| Name, class name, text, types or inputs of a task, settings of one instance, rules of a `scope` without a check | The task and what uses its result |
| The content of a `File` | The same. With only a path, nobody notices |
| Model, text, tools or rules of a class | Nothing |
| A check | Results that it refuses, by their author |
| A `@tool` function | The function. A change in what it calls, or in a method, goes unnoticed |

Somebody new does it, who knows what the old one knew before that task. If it used shared objects, everything later that uses any is done again too, because it may have seen the old work; the same goes for a shared folder. What the old one left in an object stays there. Another text, given by position, makes a new one: `Glossary("French, second try")`.

A `GaveUp` or an error of a `@tool` is tried again if it ended the program, and stays if the flow has caught it.

A model that fails is asked again for as long as it takes. An unknown model, a missing key or an expired login ends the run. Opening OpenCode renews a login.

## Shared objects

Agents can share an ordinary Python object. Its methods with `@tool` become their tools, and its attributes are kept from run to run.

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

In a tool or a check, `caller()` is the agent's name, `caller().folder` where it works, `caller().inputs` what its task was given. `tell(agent, "...")`, also with a name, is heard at the next step and wakes whoever waits.

In the flow, too, use only the `@tool` methods: their answers are kept. An attribute may differ in the next run, and a change made there is made again on every start.

`__init__` runs on every start, so a random number or the time comes in as an argument, from a `@tool` function: `Game(secret())`. Attributes that begin with `_` are not saved.

`joined(who)` runs when somebody begins a task and may return a text for them, `left(who)` when that is over. `tools(self)` returns the tools agents get, if not all: see [hunt.py](../examples/hunt.py).

`shown(self)` returns what the [page](#looking-and-talking) shows of the object, in place of its longest list: a list of entries, or a dict with a key for each. In an entry it recognizes `state`, the names of agents, and the keys of other entries.

## Asking somebody who is at work

What you say with `tell` is heard at the next step. For an answer at once, ask a copy: in a tool, `knows=` also takes an agent that is at work, or its name.

```python
class Colleagues(Shared):
    """Those who work here. To learn what somebody knows, look up who it is, then ask."""

    def __init__(self):
        self.here = {}

    def joined(self, who):
        self.here[who] = who.inputs

    def left(self, who):
        self.here.pop(who, None)

    @tool
    def find(self) -> dict[str, dict]:
        """Who is at work now, and on what."""
        return self.here

    @tool
    async def ask(self, name: str, question: str) -> str:
        """Ask a colleague. You get an answer at once, also if they are busy."""
        answer = await Expert(knows=name).answer(question)
        tell(name, f"{caller()} has asked your copy: {question}\nIt said: {answer}")
        return answer


class Expert(Agent):
    uses = [Colleagues]

    @task
    async def study(self, part: str) -> str:
        """Study this part. Where it touches the work of others, ask them."""

    @task
    async def answer(self, question: str) -> str:
        """Answer from what you know already, and do not go on with the work. If you do not know, say so."""
```

The copy knows all that the other one knew at that moment. The other one goes on undisturbed and does not notice, so the tool above tells it. Every message takes room in its context: leave it out if there is nothing in it that it has to know.

Take the same class for the copy. Then its tools and system prompt are the same too, and the provider's cache still holds; otherwise the whole conversation is read anew. When there are more agents than slots, a copy that a tool waits for is the first in the line.

An agent that has not begun a task cannot be asked, and the tool fails. In the flow, `knows=` takes only somebody who has done a task: how much a copy of one at work knows depends on the moment, and the next run would not find the same again.

## Agents that lead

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

An agent cannot deliver while work it has started is going on. `start()` returns an id, and `stop(id)` ends that work. It also takes `Worker.build` (somebody new each time), an async function of a module, or an async method of the object.

[hire.py](../examples/hire.py) is a team to take along. Whoever hires has to fill in five things: name, role, boundary, goal and stop. Role and boundary stay with the person; the next piece of work has a name, a goal and a stop of its own. The name is what you see in the picture, and no two are the same.

A method `ended(job)` runs instead of telling the caller: `job.result` or `job.error` says how it ended, `job.who` who did it, `job.by` for whom. `super().ended(job)` tells them.

Somebody can be given more tools later. They have them from their next task on, and are still the same one with the same memory:

```python
class Office(Team):
    """People who work for you. Some of them can hire others as well."""

    @tool
    def promote(self, name: str, part: str):
        """Give somebody a larger part. From now on they can hire people themselves."""
        worker = self.people[name]
        worker.uses = [*worker.uses, Office]
        start(worker.build, part)
```

In the middle of a task the tools stay as they are. What is to be allowed only then is there from the beginning and refuses: a tool knows its `caller()` and can raise a `ValueError` until that one may use it. Tell them when it is so.

## Rules that are checked

A principle is a text the agent always has in mind. With a check, every result has to pass it:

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

`None`, `True` or an empty text is fine. `False`, any other text or an exception sends the result back, and the agent reads why. Ten refusals are a `GaveUp`. A check may take its time.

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

## What agents can do

What OpenCode can do on your machine: files, shell, commands in the background, web search, web pages, helpers of its own, your skills, MCP servers, plugins and instructions. What you have forbidden there stays forbidden. Where it would ask you, the answer is no.

`tools = ["read", "grep"]` allows only these. The names are in [OpenCode's permissions](https://opencode.ai/docs/permissions); `edit` also writes new files. `tools = ["*", "question"]` lets it ask a person as well.

Tools of [shared objects](#shared-objects) are called from code. The agent writes a short script (OpenCode's Code Mode) in which it calls several of them, in a row or side by side, and only what the script returns goes into its conversation. A list or a dataclass arrives there as data, a `ValueError` as an exception. So an object can offer small operations, and needs no tool for every combination of them. An agent with narrowed `tools` is offered them one by one, unless `"execute"` is among these.

This has a price for every agent: OpenCode's own tools and the list of your skills, the larger part if it is long, are in each of its requests, and a local MCP server runs once per agent. Leave out what a program does not need:

```python
class Lean(Agent):
    harness = OpenCode(config={
        "permissions": [{"action": "skill", "resource": "*", "effect": "deny"}],
        "mcp": {"servers": {"browser": {"type": "local", "command": ["none"], "disabled": True}}},      # takes the place of your `browser`
    })
```

Web searches go to the service you have chosen in OpenCode, or else to a random one. `"websearch": {"provider": "exa"}` in your `opencode.json` names one, `"websearch": false` turns it off.

## Looking and talking

In the folder where you started the program:

```bash
teem                                # who works, who waits, who needs you
teem show worker-3                  # what it was told, did and delivered
teem tell worker-3 "Use SQLite"     # it hears this at its next step
teem enter worker-3                 # into its OpenCode session, also after the run: talk, interrupt
teem web                            # all of this in a browser. On a server it also prints the ssh command
teem -r .teem/tides show writer-1   # in an older run
```

An agent you have interrupted waits until you tell it to go on.

The page draws the run as a graph, whose form follows from your program:

- A round sign is a task, a square one an entry of a shared object: a note, a job, a theorem. A frame is a `scope` in which something is shared. What everybody shares stands beside the graph or below it.
- What comes after something stands below it, and what goes on at the same time stands beside it. When somebody says something to another one, a line runs there and is gone again. A dotted bow or bracket ties those who have talked.
- A dotted sign is something the program is going to do. This is read from the source before the first agent begins, so where there are loops and conditions it is a guess.
- Click on a sign to see what was asked, done and delivered, and to enter the conversation while the run goes on. The strip at the bottom takes you back to any moment.

`look()` tells your own code the same, in the flow from inside a `@tool`: `.state`, `.tokens`, `.cost`, `.result` and `.agents`, each with `.name`, `.state`, `.doing`, `.tokens` and how its `.result` begins. Tokens read from a provider's cache are not counted, though often they are most; `.cost` has them, if OpenCode knows the price.

## Patterns

Most ways of working together are a few lines of your own. The simplest ones are in the [README](../README.md#any-way-of-working-together), and here are some more:

| You want | You write, or take |
|---|---|
| At most four of a kind | `four = asyncio.Semaphore(4)` once, then `async with four:` around each call |
| Vote | `Counter(await gather(*(Voter().choose(question) for _ in range(5)))).most_common(1)` |
| Hand over with the whole conversation | `await Billing(knows=desk).solve()` |
| Shared material, a team wiki | a shared object whose `joined` returns the absolute path of a folder; everybody reads and writes the files there |
| A stronger model for the next task | `worker.model = "provider/larger-model"` |
| Write, review, revise | [review.py](../examples/review.py) |
| Research on the web, every claim checked | [report.py](../examples/report.py) |
| Search in several ways until nothing new comes | [search.py](../examples/search.py) |
| Compete until the time is over | [pool.py](../examples/pool.py) |
| A lead and a team in one repository | [team.py](../examples/team.py) |
| A lead who writes the flow himself | [script.py](../examples/script.py) |
| A queue that grows, and long computations | [hunt.py](../examples/hunt.py) |
| Talk until all agree | [board.py](../examples/board.py) |
| A person decides | [ask.py](../examples/ask.py) |

The examples are not in the package: copy the closest one and change it. `hire.py`, `repo.py`, `compute.py` and `board.py` are objects to take along: `team.py` needs the first two, `hunt.py` the others.

The first good one wins, and the others stop:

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

After a stop the half hour begins again, the tokens do not.

## Limits

- Teem is not a sandbox. Agents have the rights of your user, and they make mistakes: in our largest run some ended programs of others or started Docker containers nobody had asked for. On Linux [one command](../SECURITY.md#a-fence) lets them write only into your folder and keeps them away from Docker.
- They can read each other's folders, and the state of shared objects in `run.db`, also with `tools = ["read", "grep"]`. With `tools = []` they have only the tools of your objects.
- The folder of a run holds your keys and all conversations, and the address of `teem web` is as good as a shell on your machine: keep both to yourself. Do not continue or enter a run that somebody has sent you.
- Ctrl-C ends all that agents have started, except containers, what runs with an emptied environment (`env -i`), and on macOS system programs such as `bash` left in the background. After `kill -9`, detached programs go on until you start the run again.
- Agents like to use the whole machine. On Linux `nice taskset -c 0-7 python program.py` holds them to eight cores.
- One machine. The most we have tried is 3,000 agents with a pretend model, 50 at once: 24 minutes and 2.3 GB of memory on eight cores. On macOS the tests pass, but nobody has worked with it yet.
- One run at a time in a Python process: a service starts each as a program of its own.
- Type checkers miss a return in a `@task`: write `raise NotImplementedError` into it, or switch that rule off.
- Until 1.0 a minor version (0.2) may break your code and refuse older runs; the [changelog](../CHANGELOG.md) says what to change. A patch version (0.1.1) does neither.
