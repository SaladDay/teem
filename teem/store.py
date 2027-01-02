"""Everything a run knows, in one SQLite file. Written by the run only; the command line and the web read it."""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

VERSION = 8  # of the tables: change it with them
TABLES = """
create table meta(k text primary key, v text) without rowid;
create table agents(
    name text primary key, cls text, harness text default '', model text default '', folder text, session text default '', fork text default '', parent text default '',
    state text default 'idle', note text default '', since real, heard real, tokens integer default 0, cost real default 0) without rowid;
create table calls(
    id integer primary key, key text, root text default 'flow', place text, by integer, agent text default '', prev integer, task text,
    args text, state text default 'open', result text, checks text default '{}', uses text default '[]',
    joined text default '{}', inside text default '{"scope": "", "rules": [], "after": []}', born real, taken integer default 0, made real, told real, ended real);
create index calls_key on calls(key, root);
create index calls_root on calls(root);
create index calls_place on calls(place);
create index calls_by on calls(by);
create index calls_agent on calls(agent);
create index calls_prev on calls(prev);
create table pieces(shared text, attr text, n integer, kind text, data blob, primary key(shared, attr, n)) without rowid;
create table jobs(
    id integer primary key, shared text, scope text default '', by integer, fn text, args text, state text default 'open', agent blob);
create index jobs_by on jobs(by);
create table things(thing text primary key, run integer) without rowid;
create table messages(
    n integer primary key, id text unique, agent text, call integer, sender text default '', kind text, text text, state text default 'new', made real);
create index messages_new on messages(agent, state);
create table events(id integer primary key, at real, kind text, agent text default '', data text);
create index events_agent on events(agent);
"""


class Store:
    def __init__(self, path: Path, write: bool = False):
        self.path = path
        if write:
            self.db = sqlite3.connect(path, isolation_level=None)
        else:
            if not path.exists():
                raise FileNotFoundError(f"no run at {path.parent}")
            self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        empty = not self.one("select 1 from sqlite_master")
        if empty and not write:  # it is just being made
            raise FileNotFoundError(f"no run at {path.parent}")
        if empty:
            self.db.executescript(f"pragma journal_mode=wal; begin; {TABLES} pragma user_version={VERSION}; commit;")
        if self.one("pragma user_version")[0] != VERSION:
            raise ValueError(f"{path.parent} was made by another version of teem")
        self.db.execute("pragma synchronous=normal")  # with WAL a kill loses nothing, only a power failure may take the last moments
        self._begin, self._deep = "begin immediate" if write else "begin", 0

    def close(self):
        self.db.close()

    @contextmanager
    def together(self):
        "All or nothing. Can be nested; only the outermost one commits."
        if not self._deep:
            self.db.execute(self._begin)
        self._deep += 1
        try:
            yield
        except BaseException:
            self._deep -= 1
            if not self._deep:
                self.db.execute("rollback")
            raise
        self._deep -= 1
        if not self._deep:
            self.db.execute("commit")

    def all(self, sql: str, *a) -> list[sqlite3.Row]:
        return self.db.execute(sql, a).fetchall()

    def one(self, sql: str, *a) -> sqlite3.Row | None:
        return self.db.execute(sql, a).fetchone()

    def add(self, table: str, **row) -> int:
        cols = ",".join(row)
        return self.db.execute(f"insert into {table}({cols}) values({','.join('?' * len(row))})", tuple(row.values())).lastrowid

    def set(self, table: str, key, **row):
        k = "name" if table == "agents" else "id"
        self.db.execute(f"update {table} set {','.join(c + '=?' for c in row)} where {k}=?", (*row.values(), key))

    def meta(self, **kv):
        for k, v in kv.items():
            self.db.execute("insert into meta values(?,?) on conflict do update set v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))

    def know(self, k: str):
        r = self.one("select v from meta where k=?", k)
        return json.loads(r["v"]) if r else None

    def event(self, kind: str, agent: str = "", **data):
        self.add("events", at=time.time(), kind=kind, agent=agent, data=json.dumps(data, ensure_ascii=False))
