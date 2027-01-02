"""The program that test_whole.py runs, and kills: python whole.py <flow> <folder>. Everything is real but the model."""
import asyncio
import json
import os
import sys

from hire import Team
from repo import Repo

from teem import Agent, OpenCode, Shared, gather, run, scope, task, tool

config = json.loads(os.environ["WHOLE_CONFIG"])


class Base(Agent):
    harness = OpenCode(config=config)


class Worker(Base):
    "You build things."

    @task
    async def build(self, part: str) -> str:
        "Build one part."


class Writer(Base):
    @task
    async def sum_up(self, parts: list[str]) -> str:
        "Sum up the parts."


class Coder(Base):
    uses = [Repo]

    @task
    async def code(self, word: str) -> str:
        "Write the word into words.txt and land it."


class Mason(Base):
    "You build walls."

    @task
    async def wall(self, name: str, goal: str, stop: str) -> str:
        "Build this wall."


class Planner(Base):
    "You split work."
    tools = ["read"]
    uses = [Team]

    @task
    async def plan(self, name: str, goal: str, stop: str) -> str:
        "Split the goal and hire people."


class Ledger(Shared):
    "Every payment is in here."

    def __init__(self):
        self.paid = []

    @tool
    def pay(self, amount: int) -> dict[str, int]:
        "Pay it. Nobody gives it back."
        self.paid.append(amount)
        return {"payments": len(self.paid), "left": 100 - sum(self.paid)}

    @tool
    async def bank(self):
        "Wait for the bank."
        await asyncio.sleep(0 if os.environ.get("WHOLE_OPEN") else 60)


class Clerk(Base):
    uses = [Ledger]

    @task
    async def settle(self, bill: str) -> str:
        "Pay the bill."


async def script():
    with scope(Ledger()):
        return await Clerk().settle("7")


async def three():
    return await Writer().sum_up(await gather(Worker().build("roof"), Worker().build("door")))


async def one():
    return await Worker().build("slow")


async def odd():
    return [await Worker().build("emoji"), await Worker(model="fake/small").build("long NEEDLE")]


async def deep():
    with scope(Team(Planner, Mason)):
        return await Planner().plan("top", "A house.", "When it stands.")


async def conflict():
    with scope(Repo(os.environ["WHOLE_REPO"], check="! grep -q broken words.txt")):
        return await gather(Coder().code("left"), Coder().code("right"))


if __name__ == "__main__":
    print("RESULT", json.dumps(run(globals()[sys.argv[1]](), folder=sys.argv[2])), flush=True)
