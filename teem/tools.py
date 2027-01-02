"""What agents can call, offered over MCP. Only the protocol; what a tool does is in turns.py."""
import json
import secrets
from collections.abc import Awaitable, Callable

from aiohttp import web

from .values import digest, loads


class ToolServer:
    def __init__(self, call: Callable[[str, str, dict], Awaitable[tuple[str, bool]]]):
        "`call(session, tool, arguments)` returns the text for the agent and whether it went wrong."
        self.call = call
        self.sets: dict[str, tuple[list[dict], str]] = {}  # digest -> tools as MCP lists them, and what is said about them
        self.key = secrets.token_urlsafe(24)

    async def open(self):
        app = web.Application(client_max_size=1 << 28)
        app.router.add_route("*", f"/{self.key}/{{set}}", self._serve)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0, backlog=4096).start()
        self.url = f"http://127.0.0.1:{self.runner.addresses[0][1]}/{self.key}"

    def offer(self, tools: list[dict], about: str = "") -> str:
        "The address where these are."
        self.sets[set := digest(tools)] = tools, about
        return f"{self.url}/{set}"

    async def close(self):
        await self.runner.shutdown()
        await self.runner.cleanup()

    async def _serve(self, req: web.Request) -> web.Response:
        if req.method != "POST":
            return web.Response(status=405)
        msg = loads(await req.read())
        if "id" not in msg:
            return web.Response(status=202)
        method, params, (tools, about) = msg.get("method"), msg.get("params") or {}, self.sets.get(req.match_info["set"], ([], ""))
        if method == "initialize":
            out = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                   "serverInfo": {"name": "teem", "version": "1"}, "instructions": about}
        elif method == "ping":
            out = {}
        elif method == "tools/list":
            out = {"tools": tools}
        elif method == "tools/call":
            session = (params.get("_meta") or {}).get("ai.opencode/sessionID", "")
            text, bad = await self.call(session, params["name"], params.get("arguments") or {})
            out = {"content": [{"type": "text", "text": text}], "isError": bad}
        else:
            return _json(msg["id"], error={"code": -32601, "message": f"unknown method {method}"})
        return _json(msg["id"], result=out)


def _json(id, **body) -> web.Response:
    return web.json_response({"jsonrpc": "2.0", "id": id, **body}, dumps=lambda x: json.dumps(x, ensure_ascii=False))
