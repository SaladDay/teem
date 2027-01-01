"""A loop: write, have it reviewed, revise. Every round a new reviewer, who does not know the earlier versions; the writer remembers everything.

    python examples/review.py "Explain in 200 words why the sky is blue"

One run: 2 agents, 16,000 tokens, 1 minute.
"""
import sys

from teem import Agent, run, task


class Writer(Agent):
    """You write short texts for readers who know nothing about the subject."""

    @task
    async def draft(self, topic: str) -> str:
        """Write the text that topic asks for. Deliver the text and nothing else."""

    @task
    async def revise(self, problems: list[str]) -> str:
        """Change the text you have just written so that these problems are gone. Deliver the whole new text."""


class Reviewer(Agent):
    """You review texts and name only what really bothers a reader."""

    @task
    async def review(self, topic: str, draft: str) -> list[str]:
        """Compare draft with topic and list what has to change. An empty list if nothing has to."""


async def main(topic: str) -> str:
    writer = Writer()
    text = await writer.draft(topic)
    for _ in range(3):
        problems = await Reviewer().review(topic, text)
        if not problems:
            break
        text = await writer.revise(problems)
    return text


if __name__ == "__main__":
    print(run(main(sys.argv[1])))
