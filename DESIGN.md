# How it works inside

For people who change the code. What users see is in the README and in [docs/guide.md](docs/guide.md).

| File | What it does |
|---|---|
| `agent.py` | `Agent`, `task`, `Principle`, `GaveUp`: what an agent is. Only data |
| `values.py` | `File`, `Who`, `Spec`: values that travel. Checking, storing, hashing, showing them |
| `shared.py` | `Shared`, `tool`, `caller`, `tell`, `start`, `stop`: objects of several agents, how their state is kept, and `Step`, one piece of work with them |
| `store.py` | one SQLite file per run |
| `run.py` | `run`, `scope`, `gather`: opening, closing, the asyncio tasks of the flow |
| `rows.py` | which stored row belongs to a line of the flow, and whether its answer still holds |
| `turns.py` | one call from beginning to end: turns, slots, messages, what agents can do |
| `jobs.py` | what `start()` has started |
| `tools.py` | the tools of the agents over MCP. Only the protocol |
| `harness.py` | what a run needs of the program its agents live in, and `OpenCode` |
| `look.py`, `cli.py`, `web/` | how a run stands. They only read |
| `graph.py`, `things.py`, `sketch.py` | for the page: how the tasks hang together, what is in the shared objects, and what the flow is going to do |
| `now.py` | context variables: in which run, for whom, on which line the running code is |

## Rules that hold everywhere

1. The database is the only truth. What must survive a kill is committed before anybody is told about it.
2. What is said to an agent is a row in `messages` with an id. The harness drops an id it has seen, so saying a row twice does no harm.
   But an id seen before wakes nobody: after a restart something new has to be said as well.
3. What a tool or hook does between two awaits (a stretch) is one transaction: state of the objects, jobs, messages. If it raises, all of it is undone,
   and the attributes get back what was stored. A sync tool is one stretch.
4. Agents never poll. They end their turn, and a message wakes them.
5. One asyncio task per open call (`Turns.drive`) talks to the harness about an agent. Everybody else changes rows and flags and rings its bell.
6. Only `harness.py` knows OpenCode. Exceptions: `web/` knows that OpenCode's page is at `/` as well, with a query, and that `/sw.js` is its service worker;
   `tools.py` knows where a call says from which session it comes; the names in `tools` are OpenCode's.

## Words

**agent**: an instance, one session, a row in `agents`, named `worker-1`. **call**: one `await agent.task(...)`. **turn**: from being spoken to until it falls silent; a call
takes one or more. **slot**: the right to run a turn; there are `at_once`. **step**: a `@tool` called from the flow. **job**: what `start()` has started.
**branch**: one asyncio task of the flow. **root**: where a call belongs: `flow`, `job:<id>`, or `tool:<call>:<random>` inside of a tool or check of that call:
what is asked for there is not found again after a kill.
**thing**: what several agents can change: a shared object or a shared folder.

## Which row belongs to which line

`run()` sets a task factory. A new asyncio task gets the path `<parent>/<function>:<hash of its arguments>#<how many of these before>`, read from the coroutine before it starts.
So the paths are the same on every run, and a new branch does not rename the others.

A call has the key `hash(task: qualified name, text, types; arguments; settings given to this instance, with the call named by knows=; ids of the objects it uses;
texts of the principles around it that have no check)`. Settings and text of the class are not in it.

Rows that fit have the same key, the same root and the same `prev` (the call this instance did before), are not `replaced`, and have not been taken in this run. The one at the same place comes
first, then the oldest. If its answer still holds, or if it is open, it is taken. Otherwise there is a new row, and the old one at this place becomes `replaced`,
with all that the same agent did after it. Everything up to the first await must not depend on timing.

An agent that a shared object keeps is known by its name instead: which of its calls came before is not the same after a restart. An agent cannot be given work that it itself waits for.

A step has no choice: its place holds the object, the name, the arguments and the type of the result, and for a function the hash of its source.

Who does a new row (`staff`): the instance goes on in its session. If that session already went on to another task, a new agent gets a fork of it that ends before that task, and works
in the same folder. An instance without a past gets a new agent; with `knows=`, one whose session is a fork of the other's.
In a tool the other one may be in the middle of a task, and the fork has all up to that moment. The flow does not get that: how far somebody is depends on the time.

A shared object is found by `<branch path>/<class>:<hash of its text arguments>#<number>`, fixed where the object is made. Keyword arguments are settings and may change.

## Does a stored answer still hold

An agent has seen what those before it left in shared things. If one of them was done with its work after this agent had begun (it was done anew, or it ran out of time and was finished later,
or the line was moved in front), what the agent has delivered rests on something that is no longer so. Three columns tell:

- `made`: when the row began. An open row that is outdated goes on, but the agent is told to look again, and counts as begun now.
- `born`: when its work was new to those after it, so when it was done. Empty: not yet. 0: not yet, and the flow has gone on without it (cancelled, out of time, or it gave up and is tried
  again), so those after it are not asked again on every run, but once when it is done. 0 also stands for a step that has changed nothing.
- `taken`: the last run in which it was a part of the flow. Each start of a run has a number (`meta.number`).

`things` has, for each thing, the last run in which somebody worked on it. A branch has `news`: for each thing, the latest `born` before this line. Children start with a copy,
and hand theirs back when they end, or when somebody awaits them. What goes through an `asyncio.Event` or `Queue` is not seen.

A row marks all objects of the run if it used one (a tool may use others), its shared folder if it has one, and all shared folders if it has started jobs.

An answer no longer holds if `news` of one of its things is later than its `made`, or if `things`, as it was when this run started, has a number above its `taken`. The second means that somebody
has worked in a run without it: an edit was made and taken back. A run that was cut before this line looks the same, and then one asks once too often. Because no flag is kept, a run killed
in the middle of redoing loses nothing, and a program without changes asks nobody. The clock of a run never goes back (`Rows.time`).

Then the type and the checks: a stored result that does not fit its type any more, or that a new or edited check refuses, opens the call again. A stored `gaveup` is raised again. A GaveUp or
an error of a step that nobody caught ends the run and is tried again by the next one.

The flow gets its answers one at a time, the next one when everybody has gone on as far as it can, in the order of `ended` (`Rows.in_turn`): those that come from the agents as well as those
from the store. So `as_completed`, `wait` and a `Queue` decide the same way again. For this reason the flow has to do everything that may differ inside of steps, also its pauses
(`asyncio.sleep`), and `look()` refuses to work outside of one.

## A call

1. Take a row or insert one (above). A stored answer ends it here.
2. `drive` waits until the call before has wound down, gets a slot, seats the agent (`enter`, for each call, because tools and rules may be others), runs `joined`, and says the opening.
3. Turns, until somebody closes the call. What happens between them:

| What happened | What the run does |
|---|---|
| there are messages | get a slot, say them |
| it called `wait`, its jobs are open, or its own commands or helpers run | `waiting`, until something comes |
| it called `ask` | `asking`, until a human speaks to it |
| a human interrupted it | `held`, until a human speaks to it |
| the turn failed | "Continue." after 60, 120, 300, 600, 600 ... seconds, state `trouble`, without end |
| `HarnessError` | the same step again after 2, 4, 8 ... 60 seconds. After ten in a row the run ends |
| unknown model, no key | the run ends |
| the model refuses the request, three times | GaveUp |
| the history was shortened | the task is said again word for word, unless it was just done |
| the session was deleted | a new one, everything in this call is said again |
| the server died | it is started again, whoever was in a turn is told to go on |
| silence, nothing delivered | a reminder. After three, GaveUp |

4. `submit` is refused while something said has not been read, another tool of the agent is at work, or its jobs are open. Then the type, then the checks, without a slot.
   Ten refusals of one call by checks are a GaveUp. `give_up` is refused while jobs are open.
5. `close` stores the result; `left` hooks that are not async run in the same commit. The caller goes on at once. Behind it the agent has 60 seconds for its last words, then async `left` hooks
   run and `leave` ends its processes. Its next call and the end of the run wait for that.

If nobody has worked for 10 minutes, those who wait are reminded, then after 20, 40 ... minutes. If nothing is left that could wake them (no command, step, hook, check, started function,
human or new try), it is 30 seconds, 60, 120 ...

A cancelled call is paused: the agent is stopped, its jobs too, `left` runs, and the row stays open and can be taken again, in this run or the next. Leaving a `scope` pauses what is still open in it.
Ctrl-C, SIGTERM and SIGHUP (if the program does not handle them itself) stop everybody and change no call. Whoever is taken up again is told so, with the answers of tools that went through although the answer was lost.
If it was waiting, asking or held, nothing is said.

Slots belong to agents, so taking or giving twice does no harm. The line is ordered by the id of the call, but those a tool or check waits for (root `tool:`) come first. A human who wakes an agent takes a slot even if none is free. An async tool gives the
slot back while it runs.

## Objects and jobs

`joined(who)` runs in the place of the agent when it starts a task, once per call; its text is told to the agent. `left(who)` runs when the task is over or paused. No agents in either, no `start()` in
`left`. `calls.joined` lists for whom `joined` ran and `left` did not: after a kill `left` runs for those nobody takes up again. A tool that raises tells its message to the
agent. A hook that raises ends the run.

An object saves its attributes after each stretch. Long lists and dicts are kept in pieces, so a post on a long board writes one piece. What `__init__` sets and nobody changed is not stored,
so new arguments take effect in the next run. Two attributes must not share one mutable object.

`start()` stores the job in the commit of the tool. It belongs to the call or step that made it (`jobs.by`) and goes on when that row is taken again. A started task of an instance stores the
instance; the agent has its name at once, so one can speak to it. A method of the object is a step, so what it changes is kept. The job is closed in the commit of `ended(job)`, so an open
job is one whose owner has not heard. Closing a call stops its jobs, without `ended`.

## Tools of every agent

`submit_<task>` for each task of the class, `give_up(reason)`, `wait(reason)`, `ask(question)` with `"question"` in `tools`, and those of its objects, `<class>_<method>`. The model
sees the first four as `<hand>_<tool>`; the hand is `teem`, or `teem_<6 of a digest of its tools>` for agents with a shared folder, because OpenCode keeps tool servers per folder.
The others are at an address of their own, `Seat.shared`, and OpenCode offers them in its Code Mode, as `tools.<hand>_shared.<tool>`: the model writes a script that calls them, and sees only
what that returns. So that it knows of them, each has a line in the system prompt. If `execute` is denied, as it is with narrowed `tools`, OpenCode lists them one by one.

Who is taken up again hears of every call of these that was carried out in a step that did not come to its end (`went_through`), with the answer. A script that was cut has lost what it had got.

## Harness

`Harness` in `harness.py` says what each method has to do. A run opens one of a class; two whose `repr` differ are an error. `door`, `page` and `speak` are called in another
process, on one made without arguments: all they know lies in its home. Errors of the server or of the way to it raise `HarnessError`.

What a harness tells (`Heard`):

| kind | data |
|---|---|
| `started`, `silent`, `stopped` | a turn began, ended, was interrupted by a human |
| `failed` | `{"message", "final"}`. final: `setup` (unknown model, no key), `request` (the model refuses it), or "" |
| `took` | id of the message the model has now read |
| `human` | `{"id", "text"}`: somebody spoke to the agent past the run. Not read until `took` |
| `tool`, `tool_done` | `{"name", "input"}`, `{"name", "error"}` of the harness's own tools |
| `text` | what the agent said |
| `retry` | an error after which the harness itself tries again |
| `usage` | `{"tokens", "cost", "model", "helper"}`: used since the last one, without what came from the cache, at the end of each step; the model that answers; was it a helper of the agent? |
| `shortened` | a summary has replaced the older part of the history |
| `lost` | without a session: the server died and runs again, nobody is seated. With one: this conversation was deleted |
| `broken` | the error. Nothing will be heard any more, the run ends |

OpenCode, one server per run with a password. It chooses its port itself and tells it, so that nobody else can be there first, and ends when its
standard input does (`--stdio`), so together with the program, however that ends. (Only if that is killed while processes it has forked live on, they hold the input open. The next run ends the server.)

- It reads the user's own settings, skills, plugins and MCP servers. Laid over them: `OURS` (no sharing, no updates, no snapshots, no questions, nothing that moves or outlives an agent), then
  `config=`. Sessions, state and cache are in `<run>/home/opencode`, plugins the user has installed as hard links. The user's keys and logins are read from the database, or from a copy of it while
  OpenCode is open, and given to the server, logins without the token that renews them: that one may be used only once, and belongs to the user's own OpenCode.
- A permission question is answered with no, a form is deleted: nobody is there. Permissions of a session are written only for narrowed `tools`, our own tools and skills; for the tools
  named there the user's rules are repeated behind the permission.
- Helpers (subagents) are OpenCode's own. What they do and cost is told as their agent's. They have no slot, and our tools send them back to their agent.
- Each process has `TEEM_MARK=<mark>/<agent>` in its environment, so that everything an agent has started can be found and killed, also after the run was killed. The mark is made of the inode
  of the run's folder: it stays when that is moved, and a copy has another one.
- It wants a git repository in each agent's folder, or rules of the folders above would reach the agent.

## Database: `run.db`

WAL, `user_version = store.VERSION`; another version is refused. Change the number with the tables.

    meta(k, v)               number, state, started, stopped, began (moved on by the time in which it did not run), error, asked, result;
                             only to look at: scopes, rules, plan, last (the calls whose work the flow has returned, or that ended it)
    agents(name, cls, harness, model, folder, session, fork, parent, state, note, since, heard, tokens, cost)
    calls(id, key, root, place, by, agent, prev, task, args, state, result, checks, uses, joined, inside, born, taken, made, told, ended)
    jobs(id, shared, scope, by, fn, args, state, agent)
    pieces(shared, attr, n, kind, data)
    things(thing, run)
    messages(n, id, agent, call, sender, kind, text, state, made)
    events(id, at, kind, agent, data)

- `calls`: `open`, `done`, `gaveup`, `replaced`. Without an agent it is a step; its `gaveup` is a pickled exception. `uses`: the calls whose results went into the arguments.
  `inside`: where this run has made it: its scope, the rules of its agent, and which calls were over when the flow went on to it. Only looked at.
  `by`: the step or tool in which the call was made. When a step gives its stored answer, whoever it has asked counts as taken as well.
- `agents`: `queued`, `working`, `waiting`, `asking`, `held`, `trouble`, `idle`. `heard` older than `meta.started`: this run has not taken it up. `folder` is relative to the run's.
- `messages`: `new`, `saying`, `sent`. Kinds: `opening`, `tell`, `remind`, `again`.
- `jobs`: `open`, `done`, `failed`, `stopped`.
- `events`: what has happened, only for looking back. `begins` and `ends` are those of the program, a kill leaves no `ends`. `spent`: the tokens of one request to the model.
- `pieces`: `n` -1 is what the program has made and nobody changed yet, and the attribute `shown()` what the object wants to show. Both are only looked at.

Beside it in the run's folder: `lock` (held as long as the run lives), `agents/<name>/`, `files/<sha256>`, `skills/`, `home/<harness>/`.

## Looking

`look.py` turns the tables into a `Look`. The command line, the page and `look()` all use it; whoever is alive is told by the lock. The page gets one feed, `/teem/run`: everything, then once a
second what has changed, and as `event: past` what has happened (`past()` in `look.py`), so that it can draw any moment. `/teem/agent/<name>` has one agent. All other paths go on to the harness with its password added, so one port is enough. The key in the address becomes a
cookie, and nothing is answered without it. Cookies do not tell ports apart, so each page has a host name of its own, `teem-<random>.localhost`.

## The picture

A program can take any form, so the page knows none. Everything in the picture is a block of one of four kinds:

| Block | What it is | Who finds it |
|---|---|---|
| task, a round sign | what one agent was asked for once | `graph.py`, from `calls` |
| entry, a square one | a note, a job, a theorem in a shared object | `things.py`, from the attributes alone: no class of the program is loaded |
| room, a frame | a scope, with all who were called in it, what they share, and its rules | `graph.py`, from `meta.scopes` |
| knot, not seen | where lines that would say the same meet | the page |

The rules for setting them:

- What came after something stands below it. What went on at the same time stands beside it, and so does what has nothing to do with it.
- Who shares something stands in one room with it, and a room is set like any other block. What more than half of all share lies open on the page: a frame would only say who has no part in it.
- What several have in common is drawn once: lines that meet, a rule above those who work under it, the name of a step at the left edge.
- All signs are of one size, the largest for which there is room, and stand on one grid. Words come after that: for all, or for the few who have something to say. The others have theirs on a click.
- The whole picture fits the window. Of the ways to do that (`arrange()`) the one wins that gives up least, and it stays until another one is clearly better. Who stood beside each other stays so.
- What is said runs as a line from one to the other and is gone again. Not more than 12 at once; the rest is only seen where it arrives. Using a shared object is no line.
- What is still to come is drawn dotted from the beginning. `sketch.py` reads the source of the flow before it starts: steps, rooms, loops, what may be left out. It runs nothing of the program,
  and whatever it does not understand is missing in the picture. What is in the same loop happens as often: if there are three squads, three reviews are planned.

In `web/index.html` the part `<script id="plan">` calculates all of this without touching the page, so the tests run it with node. The rest draws it: lines and signs on a canvas, words as elements.

## Tests

`tests/pretend.py` is a harness without a program: a Python function plays the model. `tests/fake.py` is a model behind the real OpenCode, for `test_opencode.py` and `test_whole.py`; these are
skipped if there is no OpenCode. `test_examples.py` runs all examples and all Python in the READMEs and the guides.
