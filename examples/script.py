"""An agent writes a flow as Python, and it is run. For work with many hands this is shorter than handing out tasks one by one.

    python examples/script.py "Portray each planet in two sentences, have every fact checked by somebody else, and make one text of it"

One run: 25 agents, 280,000 tokens, 8 minutes.

The code of the agent runs inside of this program. That gives it no more rights than its shell has, but an endless loop in it would stop everybody.
"""
import sys
import textwrap

from teem import Agent, Shared, gather, run, scope, start, task, tool


class Worker(Agent):
    @task
    async def do(self, what: str) -> str:
        """Do `what`."""


class Scripts(Shared):
    """Many hands for you. You write a flow in Python, it is run, and you are told what it returns."""

    @tool
    def run(self, code: str) -> str:
        """Run the body of an async function. In it:
            await Worker().do("...")        somebody new does this and answers with a text. They know only what you write here
            await gather(a, b, *more)       several at the same time; the results come in this order
            return x                        what you want to be told
        A Worker you keep in a variable remembers what it has done. All the rest is ordinary Python."""
        compile(_whole(code), "script", "exec")  # a mistake is told at once
        return f"Script {start(script, code)} runs."


async def script(code: str) -> str:
    space: dict = {"Worker": Worker, "gather": gather}
    exec(_whole(code), space)
    return str(await space["main"]())


def _whole(code: str) -> str:
    return "async def main():\n" + textwrap.indent(code, "    ")


class Lead(Agent):
    """You do not do the work yourself. You think about how it is best done, and write that down as a program."""

    uses = [Scripts]

    @task
    async def reach(self, goal: str) -> str:
        """Write one script or several, one after the other, until goal is reached. 30 calls of Worker().do in all have to be enough.
        Deliver the final text."""


async def main(goal: str) -> str:
    with scope(Scripts()):
        return await Lead().reach(goal)


if __name__ == "__main__":
    print(run(main(sys.argv[1])))
