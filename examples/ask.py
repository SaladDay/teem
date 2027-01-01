"""A person decides. Twice: an agent may ask when the task leaves something open, and the flow asks before it goes on.

    python examples/ask.py "Write the invitation to our summer party"

The flow asks right here. When the agent has a question, `teem` in another terminal says so; answer with
`teem tell writer-1 "On the 5th, in the garden"`, or walk in with `teem enter writer-1`.
"""
import asyncio
import select
import sys

from teem import Agent, run, task, tool


class Writer(Agent):
    tools = ["*", "question"]

    @task
    async def draft(self, what: str) -> str:
        """Write it. If you miss a fact that only a person can know, ask for it. Deliver the text."""

    @task
    async def revise(self, wish: str) -> str:
        """Change your text the way this wish asks for. Deliver the whole of it."""


@tool
async def decide(question: str) -> str:
    """Ask whoever sits at this terminal. A step of the flow, so nobody is asked the same thing again in the next run."""
    print(f"\n{question}\n> ", end="", flush=True)
    while not select.select([sys.stdin], [], [], 0)[0]:
        await asyncio.sleep(.2)
    return sys.stdin.readline().strip()


async def main(what: str) -> str:
    writer = Writer()
    text = await writer.draft(what)
    while wish := await decide(f"{text}\n\nWhat should be different? Just Enter: nothing."):
        text = await writer.revise(wish)
    return text


if __name__ == "__main__":
    print(run(main(sys.argv[1])))
