"""A pretend model. Tests write `brain(turn) -> str | Call | list[Call]`; no real model is ever contacted."""
import asyncio
import inspect
import itertools
import json
from dataclasses import dataclass, field

from aiohttp import web


@dataclass
class Call:
    tool: str  # full name, or the end of it
    args: dict = field(default_factory=dict)


@dataclass
class Refusal:
    "Instead of an answer: an HTTP status, or 0 for a turn that ends with stop_reason `refusal`."
    status: int = 0
    message: str = "Provider says no"


@dataclass
class Turn:
    model: str
    system: str
    messages: list
    tools: dict  # name -> schema

    @property
    def users(self) -> list[str]:
        "What was said to the agent, tool results left out."
        out = []
        for m in self.messages:
            if m["role"] == "user":
                c = m["content"]
                t = c if isinstance(c, str) else "\n".join(b["text"] for b in c if b["type"] == "text")
                if t.strip():
                    out.append(t)
        return out

    @property
    def said(self) -> str:
        return self.users[-1] if self.users else ""

    @property
    def results(self) -> list[str]:
        "Tool results since the agent was last spoken to, oldest first."
        out = []
        for m in reversed(self.messages):
            if m["role"] != "user":
                continue
            c = m["content"]
            if isinstance(c, str):
                break
            got = [_text(b.get("content", "")) for b in c if b["type"] == "tool_result"]
            out[:0] = got
            if any(b["type"] == "text" and b["text"].strip() for b in c):
                break
        return out

    @property
    def all_results(self) -> list[str]:
        return [_text(b.get("content", "")) for m in self.messages if m["role"] == "user" and not isinstance(m["content"], str)
                for b in m["content"] if b["type"] == "tool_result"]

    def has(self, tool: str) -> bool:
        return any(n == tool or n.endswith("_" + tool) for n in self.tools)


def _text(c):
    return c if isinstance(c, str) else "".join(b.get("text", "") for b in c)


class FakeModel:
    def __init__(self, brain):
        self.brain, self.turns, self.open = brain, [], 0
        self._n = itertools.count(1)

    async def __aenter__(self):
        app = web.Application(client_max_size=1 << 28)
        app.router.add_post("/v1/messages", self._serve)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0, backlog=4096)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"
        return self

    async def __aexit__(self, *_):
        await self._runner.cleanup()

    @property
    def providers(self) -> dict:
        "The provider entry that makes OpenCode talk to this server. Use any model name listed here as fake/<name>."
        return {"fake": {"name": "fake", "env": ["FAKE_KEY"], "package": "@opencode/ai/providers/anthropic",
                         "settings": {"baseURL": self.url, "apiKey": "none"}, "models": {**{n: {"name": n} for n in ("m", "m2", "m3")}, "small": {"name": "small", "limit": {"context": 24000, "output": 2000}}}}}

    async def _serve(self, req):
        b = await req.json()
        sys = b.get("system", "")
        turn = Turn(b["model"], _text(sys), b["messages"], {t["name"]: t.get("input_schema") for t in b.get("tools", [])})
        size = len(await req.read()) // 4 if turn.model == "small" else 1  # what decides when a conversation is too long
        self.turns.append(turn)
        self.open += 1
        out = self.brain(turn)
        if isinstance(out, Refusal) and out.status:
            self.open -= 1
            return web.json_response({"type": "error", "error": {"type": {400: "invalid_request_error", 401: "authentication_error"}.get(out.status, "permission_error"), "message": out.message}}, status=out.status)
        r = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await r.prepare(req)

        async def ev(kind, **d):
            await r.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **d})}\n\n".encode())

        try:
            await ev("message_start", message={"id": "m", "type": "message", "role": "assistant", "content": [], "model": b["model"],
                                               "stop_reason": None, "usage": {"input_tokens": size, "output_tokens": 1}})
            if inspect.isawaitable(out):
                job = asyncio.ensure_future(out)
                while not job.done():
                    await asyncio.wait([job], timeout=.3)
                    try:
                        await ev("ping")
                    except BaseException:
                        job.cancel()
                        raise
                out = job.result()
            calls = [out] if isinstance(out, Call) else out if isinstance(out, list) else []
            if calls:
                for i, c in enumerate(calls):
                    name = next((n for n in turn.tools if n == c.tool or n.endswith("_" + c.tool)), c.tool)
                    if name not in turn.tools and "execute" in turn.tools:  # that of a shared object
                        name, c = "execute", Call("", {"code": f"return await tools.teem_shared.{c.tool}({json.dumps(c.args)})"})
                    await ev("content_block_start", index=i, content_block={"type": "tool_use", "id": f"toolu_{next(self._n):08d}", "name": name, "input": {}})
                    await ev("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": json.dumps(c.args)})
                    await ev("content_block_stop", index=i)
            else:
                await ev("content_block_start", index=0, content_block={"type": "text", "text": ""})
                await ev("content_block_delta", index=0, delta={"type": "text_delta", "text": "" if isinstance(out, Refusal) else str(out or "ok")})
                await ev("content_block_stop", index=0)
            await ev("message_delta", delta={"stop_reason": "tool_use" if calls else "refusal" if isinstance(out, Refusal) else "end_turn", "stop_sequence": None}, usage={"output_tokens": 5})
            await ev("message_stop")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.open -= 1
        return r
