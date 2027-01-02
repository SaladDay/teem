"""A queue for long commands, and for GPUs. A file to copy; hunt.py uses it.

    class Worker(Agent):
        uses = [Compute]

    with scope(Compute(at_once=2)):         # or Compute(gpus=[0, 1]): one command on each, which sees only that one
        await Worker().measure(...)

A command goes on when the program is stopped or killed. The next run waits for the same one and does not start it again.
"""
import asyncio
import fcntl
import os
import signal
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from teem import Shared, Who, caller, start, stop, tell, tool

SCRIPT = 'echo $$ > "$0/pid"; sh "$0/command" > "$0/log" 2>&1; echo $? > "$0/code"'


@dataclass
class Computation:
    by: str
    command: str
    folder: str  # its own, inside of that of the agent
    job: str = ""
    state: str = "waiting"  # running, over
    place: int = 0
    until: float = 0


class Compute(Shared):
    """Whatever computes for longer than a minute goes through here and not through your shell: many share this machine, so there is a queue.
    You are told when it is over. Until then do something else, or wait."""

    def __init__(self, *, at_once: int = 1, gpus: list[int] = []):
        "So many commands at the same time, or one on each of these GPUs."
        self.all: list[Computation] = []
        self._places, self._gpus = gpus or [*range(at_once)], bool(gpus)

    @tool
    def run(self, command: str, minutes: int = 60) -> str:
        "Queue a shell command. It runs in your folder and is ended after so many minutes. What it prints is in run-<number>/log there, also while it runs."
        n = len(self.all) + 1
        self.all.append(Computation(caller(), command, str(caller().folder / f"run-{n}")))
        self.all[-1].job = start(self._work, n, minutes)
        return f"This is computation {n}."

    @tool
    def stop(self, number: int):
        "End a computation of yours, or take it out of the queue."
        if not 0 < number <= len(self.all) or self.all[number - 1].by != caller():
            raise ValueError(f"you have no computation {number}")
        stop(self.all[number - 1].job)
        self._end(self.all[number - 1])

    def ended(self, job):
        tell(job.by, f"Computation {job.args['n']} is over. {job.error or job.result}")

    def left(self, who: Who):
        for c in self.all:
            if c.by == who:
                self._end(c)

    async def _work(self, n: int, minutes: int) -> str:
        c, before = self.all[n - 1], self.all[:n - 1]
        while c.state == "waiting" and (not (free := self._free()) or any(b.state == "waiting" for b in before)):
            await asyncio.sleep(1)
        if c.state == "waiting":
            c.state, c.place, c.until = "running", free[0], time.time() + minutes * 60
            await asyncio.sleep(0)  # this much is kept, whatever happens from here on
        at = Path(c.folder)
        if c.state == "running" and not (at / "pid").exists() and not _alive(at):
            _begin(at, c.command, {"CUDA_VISIBLE_DEVICES": str(c.place)} if self._gpus else {})
        while not _read(at / "code") and _alive(at) and time.time() < c.until:
            await asyncio.sleep(1)
        code = _read(at / "code") or (f"none, it took longer than {minutes} minutes" if time.time() >= c.until else "none, it was killed")
        self._end(c)
        return f"Exit code: {code}\n{_read(at / 'log')[-3000:]}"

    def _free(self) -> list[int]:
        return [p for p in self._places if p not in [c.place for c in self.all if c.state == "running"]]

    def _end(self, c: Computation):
        c.state = "over"
        if _alive(Path(c.folder)):
            with suppress(ProcessLookupError, ValueError):
                os.killpg(int(_read(Path(c.folder, "pid"))), signal.SIGKILL)


def _begin(at: Path, command: str, env: dict[str, str]):
    at.mkdir(exist_ok=True)
    (at / "command").write_text(command)
    with open(at / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # what is started inherits it and holds it until the last process is gone
        subprocess.Popen(["sh", "-c", SCRIPT, at.name], cwd=at.parent, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                         pass_fds=[lock.fileno()], start_new_session=True)


def _alive(at: Path) -> bool:
    "The lock tells, not the number of the process: that one may belong to somebody else by now."
    with suppress(FileNotFoundError), open(at / "lock") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _read(file: Path) -> str:
    with suppress(FileNotFoundError):
        return file.read_text(errors="replace").strip()
    return ""
