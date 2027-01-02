"""A planner splits the work, hires people for it and speaks with them. All of them write in one git repository, and what lands is tested.

    python examples/team.py ./app "Add an export to CSV"
    python examples/team.py ./site "Add a dark theme" "npm test"

./app has to be a git repository with a commit. Changes that are not committed are not seen, and what the tests write belongs into .gitignore.
The result is on its branch `teem`; your own branch and files stay as they are.

One run, with three parts: 5 agents, 88,000 tokens.
"""
import sys

from hire import Team
from repo import Repo

from teem import Agent, Principle, run, scope, task


class Worker(Agent):
    """You write code, together with others. You do the one thing you were hired for, and then you deliver."""

    uses = [Repo]

    @task
    async def build(self, name: str, goal: str, stop: str) -> str:
        """Reach goal, with tests, and land it. Say what you did and what the others need to know.
        If something has to be decided that you cannot know, give up and ask: you will get the answer and can go on."""


class Planner(Agent):
    """You split the work and answer for the whole. You read code but do not write it."""

    tools = ["read", "glob", "grep"]
    uses = [Repo, Team]

    @task
    async def plan(self, name: str, goal: str, stop: str) -> str:
        """Split goal into parts that do not touch the same places, and hire somebody for each. Read what has landed before you call a part done: if
        something is wrong, assign it to whoever wrote it. When goal is reached, sum up what there is now. For a big part hire another planner."""


async def main(path: str, goal: str, check: str = "python -m pytest -q") -> str:
    repo = Repo(path, check=check)
    landed = Principle("Land what you have changed before you deliver.", check=repo.landed)
    with scope(repo, Team(Worker, Planner), principles=[landed]):
        return await Planner().plan("Lead the work", goal, "When goal is reached, or when you know why it cannot be.")


if __name__ == "__main__":
    print(run(main(*sys.argv[1:])))
