"""What a type checker sees of us. Not run: `ty check` reads it. The ignored lines are mistakes that it has to find."""
from typing import assert_type

from teem import Agent, Shared, caller, gather, run, start, task, tool


class Worker(Agent):
    "You build."

    @task
    async def build(self, part: str) -> list[str]:
        "Build it."


class Jobs(Shared):
    "Work to hand out."

    @tool
    def hand_out(self, part: str) -> str:
        "Hand it out."
        return start(Worker.build, f"{part} for {caller()}")


async def flow(part: str) -> str:
    one = Worker(model="a/b")
    assert_type(await one.build(part), list[str])
    assert_type(await gather(one.build("a"), Worker().build("b")), tuple[list[str], list[str]])
    assert_type(await gather(*(Worker().build(p) for p in "abc")), list[list[str]])
    assert_type(Jobs().hand_out("a"), str)
    await one.build(3)  # ty: ignore[invalid-argument-type]
    await one.build()  # ty: ignore[missing-argument]
    return part


assert_type(run(flow("a")), str)
