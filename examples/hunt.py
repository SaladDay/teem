"""A long hunt. Agents take leads from a queue and add the ones they come across, write down for everybody what they learn, and compute.
It ends when no lead is left and nobody is at work who might still add one.

    nice taskset -c 0-7 python examples/hunt.py "Statements about whole numbers that hold for a long time and then fail"

`taskset` holds the server, all shells and all computations to 8 cores; agents like to take the whole machine.
Stop it whenever you like, and start it again with the same command.

One small hunt: 9 agents, 690,000 tokens. Every lead may bring new ones, so nobody knows beforehand how long it takes.
"""
import asyncio
import sys
from dataclasses import dataclass

from board import Board
from compute import Compute

from teem import Agent, GaveUp, Shared, caller, gather, run, scope, task, tool


@dataclass
class Lead:
    what: str
    by: str
    seat: int = -1  # who follows it
    result: str | None = None


class Leads(Shared):
    """Leads that somebody should follow. Add what you come across and do not follow yourself: one thing each, so that somebody who knows nothing
    of your work can begin with it."""

    def __init__(self):
        self.leads: list[Lead] = []

    def tools(self):  # what agents get. The others are for the flow
        return [self.add, self.show]

    def shown(self):  # what the page gets, with a state that it understands
        return [{"what": x.what, "by": x.by, "state": "open" if x.seat < 0 else "running" if x.result is None else "done"} for x in self.leads]

    @tool
    def add(self, what: str) -> str:
        "Put a lead on the list. Look at the list first: nothing should be followed twice."
        if all(x.what != what for x in self.leads):
            self.leads.append(Lead(what, caller()))
        return f"{sum(x.seat < 0 for x in self.leads)} leads wait for somebody."

    @tool
    def show(self) -> list[Lead]:
        "All leads so far, and what has come of them."
        return self.leads

    @tool
    async def next(self, seat: int) -> str | None:
        "A lead for this seat. Waits for one as long as somebody else may still add some. None: it is over."
        while any(x.result is None for x in self.leads):
            mine = [x for x in self.leads if x.seat == seat and x.result is None]  # there is one if the program was changed in the middle
            if mine := mine or [x for x in self.leads if x.seat < 0]:
                mine[0].seat = seat
                return mine[0].what
            await asyncio.sleep(1)

    @tool
    def done(self, lead: str, result: str):
        "What has come of it."
        for x in self.leads:
            if x.what == lead:
                x.result = result


class Scout(Agent):
    tools = ["read", "glob", "grep", "websearch"]  # with a shell it would begin to follow them itself

    @task
    async def scout(self, goal: str) -> list[str]:
        """Think of the first leads for this goal, five or so, as different as possible. One or two sentences each. Others will
        follow them."""


class Hunter(Agent):
    """You are one of several hunters. You are exact: you say what you have checked and what you only believe."""

    uses = [Leads, Board, Compute]

    @task
    async def follow(self, goal: str, lead: str) -> str:
        """Follow this lead until you know what is in it for goal. The board has what others have learned: read it before you begin, and post
        what would have saved you time, dead ends as well. Deliver the result in a few sentences."""


class Writer(Agent):
    uses = [Leads, Board]

    @task
    async def report(self, goal: str) -> str:
        """The hunt is over. Report what was found for goal, how sure it is, and what remains open."""


async def hunter(leads: Leads, goal: str, seat: int):
    while lead := await leads.next(seat):
        try:
            result = await Hunter().follow(goal, lead)  # somebody new each time. What is worth keeping is on the board
        except GaveUp as e:
            result = f"given up: {e.reason}"
        leads.done(lead, result)


async def main(goal: str, hunters: int = 4) -> str:
    leads = Leads()
    with scope(leads, Board(), Compute(at_once=2)):
        for lead in await Scout().scout(goal):
            leads.add(lead)
        await gather(*(hunter(leads, goal, seat) for seat in range(hunters)))
        return await Writer().report(goal)


if __name__ == "__main__":
    print(run(main(sys.argv[1])))
