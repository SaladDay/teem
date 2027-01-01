"""An orchestrator splits the work, hands it out and speaks with those who do it. All of them write in one git repository, and what lands is tested.

    python examples/team.py ./app "Add an export to CSV"
    python examples/team.py ./site "Add a dark theme" "npm test"

./app has to be a git repository with a commit. Changes that are not committed are not seen, and what the tests write belongs into .gitignore.
The result is on its branch `teem`; your own branch and files stay as they are.

One run, with three parts: 5 agents, 88,000 tokens.
"""
import sys

from repo import Repo
from tasks import Tasks

from teem import Agent, Principle, run, scope, task


class Worker(Agent):
    """You write code, together with others. You do the one thing you were given, and then you deliver."""

    uses = [Repo]

    @task
    async def build(self, part: str) -> str:
        """Do part, with tests, and land it. Say what you did and what the others need to know.
        If something has to be decided that you cannot know, give up and ask: you will get the answer and can go on."""


class Planner(Agent):
    """You split the work and answer for the whole. You read code but do not write it."""

    tools = ["read", "glob", "grep"]
    uses = [Repo, Tasks]

    @task
    async def plan(self, goal: str) -> str:
        """Split goal into parts that do not touch the same places, and hand them out. Read what has landed before you call a part done: if something is
        wrong, have it put right by whoever wrote it. When goal is reached, sum up what there is now. A big part can go to another planner."""


async def main(path: str, goal: str, check: str = "python -m pytest -q") -> str:
    repo = Repo(path, check=check)
    landed = Principle("Land what you have changed before you deliver.", check=repo.landed)
    with scope(repo, Tasks(Worker, Planner), principles=[landed]):
        return await Planner().plan(goal)


if __name__ == "__main__":
    print(run(main(*sys.argv[1:])))
