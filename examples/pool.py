"""A shared object with a scoreboard: everybody hands in solutions, each is measured at once, and all go on from the best. When the time is over,
the best one counts.

    python examples/pool.py 5       # minutes

One run of 5 minutes: 4 agents, 290,000 tokens.
"""
import asyncio
import sys

from teem import Agent, File, Shared, caller, run, scope, task, tool

TEST = "import runpy, sys, time; f = runpy.run_path(sys.argv[1])['f']; t = time.time(); assert f(20000) == 224737, 'wrong answer'; print(time.time() - t)"


class Pool(Shared):
    """Solutions and their scores. Look at the best ones first, then find a way to beat them."""

    def __init__(self):
        self.items = []
        self._free = asyncio.Semaphore(4)  # at most 4 are measured at the same time

    @tool
    async def add(self, code: File) -> float:
        """Hand in a solution: a Python file in which f(n) returns the n-th prime number. Returns its score: seconds, less is better."""
        async with self._free:
            seconds = await measure(code)
        self.items.append((seconds, caller(), code))
        return seconds

    @tool
    def best(self, n: int = 3) -> list[tuple[float, str, File]]:
        """The best solutions: seconds, author, file."""
        return sorted(self.items, key=lambda x: x[0])[:n]


async def measure(code: File) -> float:
    p = await asyncio.create_subprocess_exec(sys.executable, "-c", TEST, code.path, stdout=-1, stderr=-1)
    try:
        out, err = await asyncio.wait_for(p.communicate(), 60)
    except TimeoutError:
        raise ValueError("more than 60 seconds") from None
    finally:
        if p.returncode is None:
            p.kill()
    if p.returncode:
        raise ValueError(err.decode()[-1000:])  # the agent gets to read this
    return float(out)


class Solver(Agent):
    uses = [Pool]

    @task
    async def improve(self) -> str:
        """Make f(20000) as fast as you can with nothing but the standard library. Hand in your first idea at once, so that others can build on it.
        Then take the best there is and make it faster, again and again. Stop when you see no way, and say what you have tried."""


@tool
async def pause(minutes: float):
    """Wait. A step of the flow, so the next run knows that this time is over."""
    await asyncio.sleep(minutes * 60)


async def main(minutes: float):
    pool = Pool()
    with scope(pool):
        solvers = [asyncio.ensure_future(Solver().improve()) for _ in range(4)]
        asyncio.ensure_future(pause(minutes)).add_done_callback(lambda _: [s.cancel() for s in solvers])
        await asyncio.wait(solvers)
        seconds, author, code = pool.best(1)[0]
    print(f"{author} {seconds:.4f} s\n{code.text()}")


if __name__ == "__main__":
    run(main(float(sys.argv[1])))
