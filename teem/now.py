"""Where the running code is: in which run, on whose behalf, on which line of the flow."""
import typing
from contextvars import Context, ContextVar

from .values import Who, digest, plain

if typing.TYPE_CHECKING:
    from .run import Run, scope
    from .shared import Shared, Step

run: "Run | None" = None  # the open run of this process
CALLER: ContextVar[Who | None] = ContextVar("caller", default=None)
STEP: ContextVar["Step | None"] = ContextVar("step", default=None)
OWNER: ContextVar["Shared | None"] = ContextVar("owner", default=None)  # whose tool or hook runs
SCOPE: ContextVar["scope | None"] = ContextVar("scope", default=None)
BRANCH: ContextVar["Branch | None"] = ContextVar("branch", default=None)


def outside(ctx: Context) -> Context:
    "Not part of any tool or hook, but at the same place of the flow."
    for v in (STEP, OWNER, CALLER):
        ctx.run(v.set, None)
    return ctx


def running() -> "Run":
    if run is None:
        raise RuntimeError("this works only inside teem.run(...)")
    return run


class Branch:
    """One asyncio task of the flow. Its path is the same on every run, because it is made of what the task does, not of when it starts."""

    def __init__(self, path: str, root: str, starter: str = ""):
        self.path, self.root, self.starter = path, root, starter
        self.news: dict[str, float] = {}  # shared thing -> when somebody before this line was last done with his work on it
        self._count: dict[str, int] = {}
        self.last: frozenset[int] = frozenset()  # the calls with which all that came before this line was over. This is for who looks at the run
        self.base: frozenset[int] = frozenset()  # the same when this branch began

    def next(self, what: str) -> str:
        n = self._count[what] = self._count.get(what, -1) + 1
        return f"{self.path}/{what}#{n}"

    def child(self, coro) -> "Branch":
        name = getattr(coro, "__name__", "task")
        frame = getattr(coro, "cr_frame", None)
        b = Branch(self.next(f"{name}:{of_arguments(frame)}" if frame else name), self.root, self.starter)
        b.news.update(self.news)
        b.last = b.base = self.last
        return b

    def after(self, news: dict[str, float]):
        for k, at in news.items():
            self.news[k] = max(at or 0, self.news.get(k, 0))

    def back(self, other: "Branch"):
        "Another branch is over, and this line waited for it."
        if other.last != other.base:
            self.last = self.last - other.base | other.last


def of_arguments(frame) -> str:
    "Hash of the arguments of a coroutine that has not started yet. What it uses from around it is in its locals as well, but may change."
    given = {k: v for k, v in frame.f_locals.items() if k in frame.f_code.co_varnames}
    return digest({k: [plain(x) for x in v] if isinstance(v, tuple) else plain(v) for k, v in given.items()})[:8]
