"""The run in a browser. It only looks: everything comes from the store. Paths that are not ours go on to the web interface of the harness,
so one port is enough to look at the run and to talk to its agents."""
import asyncio
import contextlib
import errno
import importlib
import json
import os
import secrets
import time
import zlib
from pathlib import Path

import aiohttp
from aiohttp import web

from ..harness import HarnessError
from ..look import alive, past, person, story, whole
from ..store import Store
from ..things import things

HOP = {"connection", "keep-alive", "transfer-encoding", "te", "upgrade", "host", "content-length", "cookie", "authorization", "origin", "referer"}
PICTURES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif", ".webp": "webp"}  # nothing in them can run
STORY = 400  # so many of the last things an agent did go to the page
PERSON = ("name", "kind", "state", "note", "doing", "since", "last", "tokens", "cost", "starter")  # the rest is said of its tasks


class Web:
    def __init__(self, folder: Path):
        self.folder, self.key = folder, secrets.token_urlsafe(18)
        # A name of its own, because browsers give a cookie of 127.0.0.1 to all its ports, whoever listens there. They know that *.localhost is this machine.
        self.host = f"teem-{secrets.token_hex(3)}.localhost"
        self.store, self.inode = Store(folder / "run.db"), (folder / "run.db").stat().st_ino

    async def open(self, port: int = 0) -> int:
        app = web.Application(middlewares=[self.guard], client_max_size=1 << 28)
        app.router.add_get("/", self.page)
        app.router.add_get("/teem/run", self.run)
        app.router.add_get("/teem/entry", self.entry)
        app.router.add_get("/teem/agent/{name}", self.agent)
        app.router.add_get("/teem/enter/{name}", self.enter)
        app.router.add_get("/teem/file/{sha:[0-9a-f]{64}}/{name}", self.file)
        app.router.add_route("*", "/{path:.*}", self.pass_on)
        self.runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        port = self.runner.addresses[0][1]
        try:  # browsers look for *.localhost here first, so nobody else may have it
            await web.TCPSite(self.runner, "::1", port).start()
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                raise
        self.http = aiohttp.ClientSession(auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None), connector=aiohttp.TCPConnector(limit=0))
        return port

    async def close(self):
        await self.runner.cleanup()
        await self.http.close()

    @web.middleware
    async def guard(self, req: web.Request, handler):
        "Whoever comes through here can use the shell of an agent, so the key is asked for everywhere."
        def fits(key: str) -> bool:
            return secrets.compare_digest(key.encode(), self.key.encode())
        if req.path == "/" and fits(req.query.get("key", "")):
            r = web.HTTPFound("/")
            r.set_cookie(self.host, self.key, httponly=True, samesite="Lax", domain=self.host if self.by_name(req) else None)
            raise r
        if not fits(req.cookies.get(self.host, "")):
            raise web.HTTPForbidden(text="Use the address that `teem web` has printed.")
        return await handler(req)

    async def page(self, req: web.Request):
        if req.query_string:  # OpenCode's page is at / as well: /?session=...
            return await self.pass_on(req)
        return web.FileResponse(Path(__file__).with_name("index.html"), headers={"cache-control": "no-cache"})

    async def run(self, req: web.Request):
        "How things stand and what has happened, then whatever changes and happens."
        r = web.StreamResponse(headers={"content-type": "text/event-stream", "cache-control": "no-cache"})
        await r.prepare(req)
        last, version, known = {}, None, None
        while True:
            with contextlib.suppress(FileNotFoundError):
                if (inode := (self.folder / "run.db").stat().st_ino) != self.inode:  # deleted, and run again
                    self.store, self.inode, known = Store(self.folder / "run.db"), inode, None
            seen = self.inode, self.store.one("pragma data_version")[0], alive(self.folder)
            if seen != version:
                version, new, news = seen, self.look(), {}
                for part in new:  # null: no longer a part of the run
                    was, is_ = last.get(part, {}), new[part]
                    if changed := {k: is_.get(k) for k in {**was, **is_} if was.get(k) != is_.get(k)}:
                        news[part] = changed
                if news:
                    await r.write(f"id: {time.time()}\ndata: {plain(news)}\n\n".encode())  # the time here: the browser may be on another computer
                last, anew = new, [] if known else [[0, "anew"]]
                rows, known = past(self.store, known or (0, 0, 0))
                if anew or rows:
                    await r.write(f"event: past\ndata: {plain(anew + rows)}\n\n".encode())
            await asyncio.sleep(1)

    def look(self) -> dict[str, dict]:
        with self.store.together():
            (seen, graph), shared = whole(self.store), things(self.store)
        run, (tasks, scopes) = vars(seen), ({id: vars(x) for id, x in part.items()} for part in (graph.tasks, graph.scopes))
        people = {a.name: {k: getattr(a, k) for k in PERSON} for a in run.pop("agents")}
        boxes = {id: {**vars(t), "entries": {k: {n: v for n, v in vars(e).items() if n != "said"} for k, e in t.entries.items()}} for id, t in shared.items()}
        return {"run": {**run, "folder": self.folder.resolve().name, "last": graph.last}, "agents": people, "things": boxes, "tasks": tasks, "scopes": scopes, "sets": graph.sets}

    async def entry(self, req: web.Request):
        "All that a shared object says about one of its entries."
        thing = things(self.store, req.query.get("of", "-"), cut=20_000).get(req.query.get("of", ""))
        if not thing or req.query.get("key") not in thing.entries:
            raise web.HTTPNotFound
        return web.Response(content_type="application/json", text=plain(thing.entries[req.query["key"]].said))

    async def agent(self, req: web.Request):
        a = self.known(req)
        calls = [{"id": c["id"], "task": c["task"], "state": c["state"], "args": json.loads(c["args"]), "result": json.loads(c["result"] or "null")}
                 for c in self.store.all("select * from calls where agent=? and state!='replaced' order by id", a["name"])]
        steps = story(self.store, a["name"], STORY + 1)
        return web.Response(content_type="application/json", text=plain({
            "name": a["name"], "model": a["model"], "folder": str(self.folder.resolve() / a["folder"]), "session": bool(a["session"]),
            "calls": calls, "story": steps[-STORY:], "cut": len(steps) > STORY}))

    async def file(self, req: web.Request):
        "As text, if it is no picture: a page made by an agent must not run here, where one can command agents."
        at = self.folder / "files" / req.match_info["sha"]
        if not at.is_file():
            raise web.HTTPNotFound
        picture = PICTURES.get(Path(req.match_info["name"]).suffix.lower())
        kind = f"image/{picture}" if picture else "text/plain; charset=utf-8"
        return web.FileResponse(at, headers={"content-type": kind, "x-content-type-options": "nosniff"})

    def known(self, req: web.Request):
        try:
            return person(self.store, req.match_info["name"])
        except LookupError as e:
            raise web.HTTPNotFound(text=e.args[0]) from None

    # The harness's own pages

    def door(self, a) -> tuple[str, str, dict[str, str]]:
        if not a["session"] or not alive(self.folder):
            raise web.HTTPConflict(text=f"{a['name']} has not started yet." if alive(self.folder) else f"The run is over. In a terminal: teem enter {a['name']}")
        module, _, name = a["harness"].partition(":")
        try:
            return getattr(importlib.import_module(module), name)().page((self.folder / "home" / name.lower()).resolve(), a["session"])
        except HarnessError as e:
            raise web.HTTPConflict(text=str(e)) from None

    def by_name(self, req: web.Request) -> bool:
        return req.host.partition(":")[0] == self.host

    async def enter(self, req: web.Request):
        a = self.known(req)
        to = self.door(a)[1]
        if self.by_name(req):  # every tab keeps a connection, and a browser has only six for one name: so everybody gets his own
            to = f"http://{zlib.crc32(a['name'].encode()):x}.{req.host}{to}"
        raise web.HTTPFound(to)

    async def pass_on(self, req: web.Request):
        if req.path == "/sw.js":  # it would take over our own page as well
            raise web.HTTPNotFound
        a = self.store.one("select * from agents where session!='' limit 1")
        if not a:
            raise web.HTTPNotFound
        url, _, own = self.door(a)
        headers = {**{k: v for k, v in req.headers.items() if k.lower() not in HOP}, **own}
        try:
            if req.headers.get("upgrade", "").lower() == "websocket":
                return await self.socket(req, url + req.raw_path, headers)
            async with self.http.request(req.method, url + req.raw_path, data=await req.read() or None, allow_redirects=False, headers=headers) as got:
                r = web.StreamResponse(status=got.status, headers={k: v for k, v in got.headers.items() if k.lower() not in {*HOP, "set-cookie"}})
                await r.prepare(req)
                async for block in got.content.iter_any():
                    await r.write(block)
                return r
        except aiohttp.ClientError:
            raise web.HTTPBadGateway(text="OpenCode does not answer.") from None

    async def socket(self, req: web.Request, url: str, headers: dict[str, str]):
        "The terminal in the page of OpenCode."
        async with self.http.ws_connect(url, headers={k: v for k, v in headers.items() if not k.lower().startswith("sec-websocket-")}, max_msg_size=0) as there:
            here = web.WebSocketResponse(max_msg_size=0)
            await here.prepare(req)

            async def copy(a, b):
                async for m in a:
                    await (b.send_str(m.data) if m.type is aiohttp.WSMsgType.TEXT else b.send_bytes(m.data))
                await b.close()
            await asyncio.gather(copy(here, there), copy(there, here))
            return here


def plain(x) -> str:
    "JSON as browsers read it. Python writes NaN for a number that is none, there it can only be a word."
    try:
        return json.dumps(x, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return json.dumps(json.loads(json.dumps(x), parse_constant=str), ensure_ascii=False)


async def _serve(folder: Path, port: int):
    w = Web(folder)
    at = await w.open(port)
    print(f"http://{w.host}:{at}/?key={w.key}\nWhoever has this address has a shell as you: keep it to yourself.\n"
          f"If the browser does not find it, write 127.0.0.1 in place of {w.host}. Then only a few conversations can be\n"
          "open at once, and every other server on 127.0.0.1 that this browser visits gets the key as well.", flush=True)
    if os.environ.get("SSH_CONNECTION"):
        print(f"From your own computer: ssh -L {at}:127.0.0.1:{at} <this machine>, then open the address there", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await w.close()


def serve(folder: Path, port: int):
    asyncio.run(_serve(folder, port))
