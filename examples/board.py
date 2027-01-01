"""A message board, and a talk of several experts on it who have to come to one answer. The board is meant to be copied; hunt.py uses it as well.

    python examples/board.py "Should a small team split its web shop into services?"

One run: 3 agents, 89,000 tokens, 2 minutes.
"""
import sys
import time
from dataclasses import dataclass, field

from teem import Agent, File, Shared, Who, caller, gather, run, scope, task, tell, tool


@dataclass
class Note:
    number: int
    by: str
    text: str
    reply_to: int = 0
    files: list[File] = field(default_factory=list)
    at: str = ""


class Board(Shared):
    """Everybody who works here can write notes and read them. Post what others can use: findings, dead ends, decisions, questions.
    Look here before you start something that somebody may have done already."""

    def __init__(self):
        self.notes: list[Note] = []
        self.here: list[Who] = []

    def joined(self, who: Who):
        self.here.append(who)
        return f"There are {len(self.notes)} notes on the board." if self.notes else None

    def left(self, who: Who):
        self.here = [w for w in self.here if w != who]

    @tool
    def post(self, text: str, to: list[str] = [], reply_to: int = 0, files: list[File] = []) -> str:
        """Put up a note. The first line should say what it is about. Everybody can read it, but only those named in `to` hear of it at once,
        and the author of the note you reply to. to=["all"]: everybody who is here now. Returns its number."""
        me, hear = caller(), dict.fromkeys(self.here if "all" in to else to)
        if reply_to:
            hear[self._note(reply_to).by] = None
        note = Note(len(self.notes) + 1, me, text, reply_to, files, time.strftime("%m-%d %H:%M"))
        self.notes.append(note)
        hear.pop(me, None)
        head = f"Note {note.number} on the board, from {me}{f', about note {reply_to}' if reply_to else ''}:"
        if gone := [who for who in hear if not tell(who, head, text, *files)]:
            return f"This is note {note.number}. Do not wait for {', '.join(gone)}: they have delivered and will not answer."
        return f"This is note {note.number}." + (" Nobody else is here now. Whoever comes later can read it." if to and not hear else "")

    @tool
    def search(self, text: str = "", after: int = 0) -> str:
        "The first lines of all notes that contain `text` and have a number above `after`. The newest 100 of them."
        found = [n for n in self.notes[after:] if text.lower() in n.text.lower()]
        lines = [f"{n.number}  {n.at}  {n.by}{f'  (reply to {n.reply_to})' if n.reply_to else ''}: {n.text.strip().partition(chr(10))[0][:200]}"
                 for n in found[-100:]]
        if len(found) > 100:
            lines.insert(0, f"{len(found) - 100} older ones left out.")
        return "\n".join(lines) or "No notes."

    @tool
    def read(self, number: int) -> dict:
        "A note in full, with everything it replies to and the replies to it."
        note, up = self._note(number), []
        while note.reply_to:
            note = self._note(note.reply_to)
            up.insert(0, note)
        return {"before": up, "note": self._note(number), "replies": [n for n in self.notes[number:] if n.reply_to == number]}

    def _note(self, number: int) -> Note:
        if not 0 < number <= len(self.notes):
            raise ValueError(f"there is no note {number}")
        return self.notes[number - 1]


class Expert(Agent):
    """You are one of several experts who talk on the board. You say what you know, ask what you do not, and change your mind when somebody is right."""

    uses = [Board]

    @task
    async def discuss(self, question: str, side: str) -> str:
        """Find the answer together with the others. You look at it from this side. Post your view to all, reply to theirs, and wait for replies
        until you agree, or know exactly what you do not agree on. Deliver the answer as all of you would sign it, in a few sentences."""


async def main(question: str) -> list[str]:
    with scope(Board()):
        return await gather(*(Expert().discuss(question, side) for side in ("what it costs", "what can go wrong", "what it makes possible")))


if __name__ == "__main__":
    print("\n\n".join(dict.fromkeys(run(main(sys.argv[1])))))  # once, if all of them sign the same
