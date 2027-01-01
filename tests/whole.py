"""The program that test_whole.py runs, and kills: python whole.py <flow> <folder>. Everything is real but the model."""
import json
import os
import sys

from repo import Repo
from tasks import Tasks

from teem import Agent, OpenCode, gather, run, scope, task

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


class Planner(Base):
    "You split work."
    tools = ["read"]
    uses = [Tasks]

    @task
    async def plan(self, goal: str) -> str:
        "Split the goal and hand it out."


async def three():
    return await Writer().sum_up(await gather(Worker().build("roof"), Worker().build("door")))


async def one():
    return await Worker().build("slow")


async def odd():
    return [await Worker().build("emoji"), await Worker(model="fake/small").build("long NEEDLE")]


async def deep():
    with scope(Tasks(Planner, Worker)):
        return await Planner().plan("top")


async def conflict():
    with scope(Repo(os.environ["WHOLE_REPO"], check="! grep -q broken words.txt")):
        return await gather(Coder().code("left"), Coder().code("right"))


if __name__ == "__main__":
    print("RESULT", json.dumps(run(globals()[sys.argv[1]](), folder=sys.argv[2])), flush=True)
