# Design principles

Teem is a small language inside Python for writing multi-agent programs. Python brings control flow, types and modules. Teem adds the few operations Python does not have: give an agent a job, let several agents share an object, say something to an agent, go on after a stop. The program decides who does what, how they work together, and what counts as done.

This document is for decisions: whether a proposal belongs into Teem, and which of two reasonable designs to take. How to use Teem is in the [guide](guide.md), how it works inside in [DESIGN.md](../DESIGN.md).

## 1. The core holds only what a program cannot write

An ability enters the core if both are true:

1. It cannot be written with the public names, or only by losing a guarantee, such as going on after a kill.
2. What is missing is known to the framework alone: the conversation of an agent, who is running, what came first, the record of the run.

Whoever proposes it shows the version written with the public names, and where that fails. What can be written goes to `examples/`, to be copied and changed.

Take the smallest change that does it: a better text, an example, a limit lifted from a name that exists, and only then a new name. A public name is hard to take back once it is out. Delete before you add, and prefer one general rule to a special case.

## 2. Operations are atomic, and Python composes them

What the language has is used as it is:

| Python | In Teem |
|---|---|
| a class, an instance | a kind of agent, one agent with its memory |
| a method without a body | a task. The docstring is the job, the types are what goes in and what has to come out |
| `await`, `gather`, `if`, `while` | one after another, side by side, either or, again |
| `with scope(...)` | where shared objects and rules hold |
| an exception | somebody could not do it |

There is no syntax, graph or configuration format of our own. Each public operation does one thing and cannot be composed from the others. `gather` is the one exception, kept because programs read better with it. There is one way to write a thing, and there are no aliases.

The framework has the mechanism, the program has the policy. `start` puts an agent to work. Who may call it, how many there can be, and whether the same job may be given twice is written in the program's own tools. An agent without that tool does not have that power.

Names in the core are neutral, and the words of a trade belong to the program. The same `start` can be wrapped as `hire` and `assign` in a "company", and as `enter` in a contest.

The set of operations is complete when the usual ways of working together can be written with it and go on after a cut. The number of features says nothing about that.

## 3. Agents are whole, and equal

An agent is a whole OpenCode session and can do all that the user's own OpenCode can do. A program that wants less says so. The framework takes nothing away beforehand.

The agent that coordinates is not special. It differs from the others only in the tools it holds. A person can enter any agent, talk to it and interrupt it, and can still talk to it when the run is over.

## 4. Code decides what is done

A task declares the types of its input and output, and a `Principle` can carry a check. A result goes on only when its type fits and the checks pass. Otherwise it goes back to the agent with the reason. That an agent says it is done proves nothing.

The more agents there are, the more this matters. In one real run an agent copied 5 entries of a table wrongly, and those after it took them for the original and went on from there. What a program can verify should be verified at delivery.

Teem runs the checks, and the program says what they are. Tests, a compiler, a prover and the word of a person are the same to it.

## 5. Every channel says who sees it, when, and whom it disturbs

Agents pass information in five ways:

| Channel | Who sees it | When | Disturbs | Good for |
|---|---|---|---|---|
| arguments and results | the next task | when it begins | nobody | what has been delivered |
| a shared object | agents that have its tools | when they look | nobody | state that has to be claimed, compared and kept consistent |
| a shared folder | agents that can reach it | when they read | nobody | material, long texts, code |
| `tell` | the agent named | at its next step; one that waits is woken | takes room in its context | what somebody has to know or act on |
| a copy, `knows=` | the agent that asks | when the copy has answered, without waiting for the original | nobody | finding out at once what somebody knows, taking over with the whole background |

The framework delivers and wakes, so agents never poll. Boards, libraries, team wikis and the format of messages are built from these by the program.

## 6. Made for very many agents

What one agent costs does not grow with the number of all. The framework does not broadcast by itself, does not put a list of everybody into every context, and does not make everybody wait for one. In a run with 417 sessions the coordinator was sent 1,401 messages, about 1.12 million characters. A program must be able to narrow down who is told.

Waiting takes no slot. Whoever waits for a colleague, a computation or a person lets others work. A task that the tool of an agent is waiting for goes before those that have not begun.

There is no limit on the number of agents, and `at_once` says how many work at the same time. What has been tried is under "Limits" in the guide. A change that touches every agent has to be tried with thousands of them before it is taken.

The framework sees to it that they can work together. Whether more of them are faster depends on how the program divides the work and uses what has been done.

## 7. The record is the only truth

A thing is written to the record before anybody hears of it. The process can be killed at any moment, and what somebody has been told must still hold after the restart.

The commands that show a run, the page and `look()` read the same record and never write it. Whether they are open makes no difference to the run, and they cannot contradict each other. A new way of looking is a new way of reading the record. It needs no new concept in the execution.

## 8. What is done stays done, and a second run takes the same path

Stop, change, start again is normal use. A task is known by its name, text, types, inputs and the shared objects it uses, never by its line in the source. A change touches only the tasks it concerns, and the other results are taken as they are.

For that, the flow has to decide the same way when it runs again. The time, chance, the network and the answer of a person may differ, so they enter the flow only through `@tool` steps, whose results are recorded. A mechanism that lets timing change the path of the flow and leaves no record does not enter the core.

When it is not certain that an old result still holds, the work is done once more. An answer that may be out of date is not given out.

## 9. Bad news is told at once, and as it is

Agents decide by what the framework tells them, and a vague answer turns into a long wait. `tell` to an agent that has delivered returns `False` right away. An early version of the board example did not pass that on, and the sender waited more than 10 minutes for somebody who had left.

Nothing is cut off, dropped or stopped silently. Trouble that may pass is tried again, where people can see it. A task that cannot be done ends in `GaveUp` with the reason. What is known not to work is under "Limits" in the guide.

## 10. The page follows from the program and the record

Whoever has written a program has a page, with nothing to register or lay out. The page knows no way of working together. It has a few kinds of signs and a few rules for setting them. When a picture is not good, a rule is repaired, and no case is added for one program.

The page is there to show how a run is built and how far it is. Beauty comes second. It opens with the whole, details come with a click, and what needs a person stands first.

## Scope

A run lives on one machine, its record in one folder. Scheduling across machines, services that are always up, and isolation of permissions are out of scope. The last is for the operating system and containers.

## Cases

Proposals that were decided with these principles. For a similar question, look here first.

| Proposal | Where | Why |
|---|---|---|
| positions, business cards, the right to hire, handover lists | example | 1, 2. All of them can be tools of a shared object |
| a form for hiring: name, role, boundary, goal, stop | example | 1, 2. To hire is `start`, and the form is its arguments, which differ from program to program. [hire.py](../examples/hire.py) is there to be taken along |
| say who somebody is when they are hired | core | 1. An instance can be given every setting of its class except the docstring, so there is `role=` |
| a field for the title of a sign in the picture | no | 2. The name can be an argument of the task |
| rename `start` to `hire` | no | 2. The tool a program gives its agents can be called `hire` |
| claiming tasks, dependencies, priorities, finding duplicates | example | 1. A sync tool of a shared object runs to its end, so only one agent gets a piece of work |
| a shared folder, a team wiki | example | 1, 5. Give agents the same `folder`, or wrap a folder in a shared object |
| ask a copy of an agent that is at work | core | 1. It takes a copy of a conversation in progress, which no program can make. `knows=` was widened, no name was added |
| tell the original what its copy has said | example | 2, 6. The program decides whether that is worth the room in its context |
| one Teem tool from which an agent calls all others, by code | no | 1. OpenCode has a Code Mode, and the tools of shared objects are offered in it |
| an event bus, `@on("...")` callbacks | no | 2, 8. The same as `joined`, `left` and `ended`, and the flow would depend on timing |
| scheduling across machines | no | out of scope |
