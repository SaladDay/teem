"""Write multi-agent programs in plain Python."""
from .agent import Agent, GaveUp, Principle, task
from .harness import OpenCode
from .look import look
from .run import gather, run, scope
from .shared import Shared, caller, start, stop, tell, tool
from .values import File, Who

__all__ = ["Agent", "File", "GaveUp", "OpenCode", "Principle", "Shared", "Who",
           "caller", "gather", "look", "run", "scope", "start", "stop", "task", "tell", "tool"]
