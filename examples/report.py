"""A report from the web. One agent splits the question, others search, and each chapter is checked against its sources by somebody who has not written it.

    python examples/report.py "What has changed in batteries for cars since 2024?"

One run: 13 agents, 1.9 million tokens, 22 minutes. What a provider reads from its cache is not counted.
"""
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from teem import Agent, File, GaveUp, gather, run, task, tool


@dataclass
class Fact:
    claim: str
    source: str  # address of the page
    words: str  # what it says there, word for word


class Editor(Agent):
    """You make reports for readers who have little time and want to know what is certain."""

    @task
    async def split(self, question: str, today: str) -> list[str]:
        """Which four to six questions have to be answered first to answer question? They should not overlap."""

    @task
    async def finish(self, chapters: list[str]) -> File:
        """These are the chapters. Put the answer in front, in five sentences, and make one text of it, report.md. Take over the sources."""


class Researcher(Agent):
    """You search the web. You trust the page where something was said first, not those that repeat it."""

    @task
    async def find(self, part: str, today: str) -> list[Fact]:
        """Find what is known about part: at most five facts, each from a page you have opened yourself."""

    @task
    async def write(self, wrong: list[str]) -> str:
        """Write the chapter about your part, at most 200 words, with the sources as links. Leave out or correct what is wrong here."""


class Checker(Agent):
    @task
    async def wrong(self, facts: list[Fact]) -> list[str]:
        """Open the source of each fact. Which facts are not said there, or in another sense? Say what is wrong with each. An empty list if all are right."""


@tool
def today() -> str:
    """The date, the same one when the program goes on tomorrow."""
    return str(date.today())


async def chapter(part: str) -> str:
    author = Researcher()
    try:
        facts = await author.find(part, today())
        return await author.write(await Checker().wrong(facts))
    except GaveUp as e:
        return f"{part}\n\nNothing certain was found: {e.reason}"


async def main(question: str) -> File:
    editor = Editor()
    parts = await editor.split(question, today())
    return await editor.finish(await gather(*(chapter(part) for part in parts)))


if __name__ == "__main__":
    report = run(main(sys.argv[1]))
    Path("report.md").write_bytes(report.bytes())
    print(report.text())
