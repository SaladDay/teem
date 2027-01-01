"""Finders look for the same thing in different ways. Each finding is checked at once by three skeptics who know nothing of each other.
Rounds go on until one brings nothing new.

    python examples/search.py ./src "errors that are swallowed, so that nobody notices"

One run, on two short files: 15 agents, 165,000 tokens, 4 minutes.
"""
import sys
from dataclasses import dataclass
from pathlib import Path

from teem import Agent, gather, run, task

WAYS = ["file by file, from the first to the last", "from the places where the program is entered, following the calls", "with searches for typical patterns"]


@dataclass
class Finding:
    file: str
    line: int
    what: str


class Finder(Agent):
    """You search code and report only what you have seen with your own eyes."""

    tools = ["read", "glob", "grep"]

    @task
    async def find(self, what: str, folder: str, way: str, known: list[Finding]) -> list[Finding]:
        """Look in folder for what, in this way. Leave out what is known. An empty list is a good answer when there is nothing more."""


class Skeptic(Agent):
    """You try to show that others are wrong. What you cannot confirm yourself counts as wrong."""

    @task
    async def holds(self, what: str, folder: str, finding: Finding) -> bool:
        """Somebody has looked in folder for what and reports this finding. Is it true, and is it what was looked for? Change nothing in folder."""


async def main(folder: str, what: str) -> list[Finding]:
    known: dict[tuple, Finding] = {}
    kept: list[Finding] = []

    async def check(finding: Finding):
        votes = await gather(*(Skeptic().holds(what, folder, finding) for _ in range(3)))
        if sum(votes) >= 2:
            kept.append(finding)

    async def search(way: str) -> int:
        found = {(f.file, f.line): f for f in await Finder().find(what, folder, way, [*known.values()])}
        new = {place: f for place, f in found.items() if place not in known}
        known.update(new)
        await gather(*(check(f) for f in new.values()))
        return len(new)

    while any(await gather(*(search(way) for way in WAYS))):
        pass
    return kept


if __name__ == "__main__":
    for f in run(main(str(Path(sys.argv[1]).resolve()), sys.argv[2])):
        print(f"{f.file}:{f.line}  {f.what}")
