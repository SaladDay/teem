"""Values that travel between agents: checked, hashed, stored and shown."""
import dataclasses
import hashlib
import inspect
import json
import os
import shutil
import tempfile
import typing
from collections.abc import Iterator
from pathlib import Path

import pydantic
from pydantic_core import core_schema, to_jsonable_python

files: Path | None = None  # where contents are kept, set while a run is open


class Who(str):
    "The name of an agent, with its folder and the arguments of its present task."

    @property
    def folder(self) -> Path:
        from .now import running
        return running().turns.person(self).folder

    @property
    def inputs(self) -> dict:
        from .now import running
        return running().turns.person(self).inputs

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        return core_schema.no_info_after_validator_function(cls, core_schema.str_schema())


class File:
    """A file by its content. `File(path)` takes in a file from disk; it can be moved or changed afterwards.
    `File("report.txt", data="...")` makes one from text or bytes."""

    def __init__(self, path, data: str | bytes | None = None):
        path = Path(path)
        if data is not None:
            data = data.encode() if isinstance(data, str) else data
            self.name, self.sha, self._path = path.name, hashlib.sha256(data).hexdigest(), None
            self._data = data
            self._keep()
            return
        if not path.is_file():
            raise FileNotFoundError(f"no such file: {path}")
        self.name = path.name
        (self.sha, self._path), self._data = _take(path), None

    @classmethod
    def _of(cls, sha: str, name: str) -> "File":
        f = object.__new__(cls)
        f.sha, f.name, f._path, f._data = sha, name, files and files / sha, None
        return f

    @property
    def path(self) -> Path:
        "Where the content is kept. Read only."
        if files and (files / self.sha).exists():
            return files / self.sha
        if self._path and self._path.exists():
            return self._path
        raise FileNotFoundError(f"the content of {self.name} is not in this run")

    def text(self) -> str:
        return self.bytes().decode()

    def bytes(self) -> bytes:
        return self._data if self._data is not None else self.path.read_bytes()

    def put(self, folder: Path) -> str:
        "A copy inside an agent's folder. Returns the path the agent uses."
        rel = f"in/{self.sha[:8]}/{self.name}"
        to = folder / rel
        if not to.exists():
            to.parent.mkdir(parents=True, exist_ok=True)
            self._write(to, 0o644)
        return rel

    def _write(self, to: Path, mode: int):
        fd, tmp = tempfile.mkstemp(dir=to.parent)
        with os.fdopen(fd, "wb") as f:
            if self._data is not None:
                f.write(self._data)
            else:
                with open(self.path, "rb") as src:
                    shutil.copyfileobj(src, f, 1 << 20)
        os.chmod(tmp, mode)
        os.replace(tmp, to)

    def __eq__(self, other):
        return isinstance(other, File) and (self.sha, self.name) == (other.sha, other.name)

    def __hash__(self):
        return hash((self.sha, self.name))

    def __repr__(self):
        return f"File({self.name!r}, {self.sha[:8]})"

    def __reduce__(self):
        self._keep()
        return File._of, (self.sha, self.name)

    def _keep(self) -> dict:
        "Make sure the content is in the run, and give the stored form."
        if files and not (files / self.sha).exists():
            self._write(files / self.sha, 0o444)
        return {"$file": self.sha, "name": self.name}

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        def load(v, info):
            if isinstance(v, File):
                return v
            if isinstance(v, (str, Path)):
                folder = (info.context or {}).get("folder")
                try:
                    return cls(Path(folder, v) if folder else v)
                except FileNotFoundError:
                    raise ValueError(f"there is no file {v}" + (f" in {folder}" if folder else "")) from None
            raise ValueError("expected the path of a file")

        def dump(v, info):
            return _show_file(v, info.context) if info.mode == "json" else v

        return core_schema.with_info_plain_validator_function(
            load, serialization=core_schema.plain_serializer_function_ser_schema(dump, info_arg=True))

    @classmethod
    def __get_pydantic_json_schema__(cls, schema, handler):
        return {"type": "string", "description": "path of a file in your folder"}


def _show_file(f: File, context) -> object:
    folder = (context or {}).get("folder")
    return f.put(folder) if folder else f._keep()


def _take(path: Path) -> tuple[str, Path]:
    "Content hash of a file, and where it is. With an open run the content is kept at once, from the same bytes that were hashed."
    if not files:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest(), path.absolute()
    h = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=files)
    with open(path, "rb") as src, os.fdopen(fd, "wb") as dst:
        while block := src.read(1 << 20):
            h.update(block)
            dst.write(block)
    os.chmod(tmp, 0o444)
    os.replace(tmp, to := files / h.hexdigest())
    return h.hexdigest(), to


def jsonable(value, context=None):
    "Any plain value as JSON data. With context {'folder': ...} files become paths in that folder."
    def other(v):
        if isinstance(v, File):
            return _show_file(v, context)
        raise TypeError(f"{type(v).__name__} cannot be passed between agents; use plain data, dataclasses, pydantic models or File")
    return to_jsonable_python(value, context=context, fallback=other)


def revive(x):
    "The other way round: stored files become File again."
    if isinstance(x, dict):
        if set(x) == {"$file", "name"}:
            return File._of(x["$file"], x["name"])
        return {k: revive(v) for k, v in x.items()}
    return [revive(v) for v in x] if isinstance(x, list) else x


def digest(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def source(f) -> str:
    try:
        return inspect.getsource(f)
    except (OSError, TypeError):
        return getattr(f, "__qualname__", type(f).__qualname__)


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def loads(text: bytes):
    "JSON from outside. Models cut emojis in two, and half a one can be neither stored nor sent."
    return json.loads(json.dumps(json.loads(text), ensure_ascii=False).encode(errors="replace"))


def show(value, folder: Path) -> str:
    "A value as text for the agent that works in this folder."
    if isinstance(value, str):
        return value
    return json.dumps(jsonable(value, {"folder": folder}), ensure_ascii=False, indent=2)


class Spec:
    "What a function says about itself: name, description, parameters, return type."

    def __init__(self, fn):
        self.fn, self.name = fn, fn.__name__
        for n in (fn.__name__, *inspect.signature(fn).parameters):
            if not n.isascii():
                raise TypeError(f"{fn.__qualname__}: {n} becomes the name of a tool or an input, and models take only a-z, 0-9 and _ there")
        self.doc = inspect.cleandoc(fn.__doc__ or "")
        self.method = next(iter(inspect.signature(fn).parameters), "") == "self"
        self._made = None

    def _make(self):
        if self._made:
            return self._made
        try:
            hints = typing.get_type_hints(self.fn, include_extras=True)
        except NameError as e:
            raise TypeError(f"{self.fn.__qualname__}: {e}. Types in signatures must be importable where the function is defined") from None
        sig = inspect.signature(self.fn)
        params = list(sig.parameters.values())[1 if self.method else 0:]
        fields = {}
        for p in params:
            if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD, p.POSITIONAL_ONLY):
                raise TypeError(f"{self.fn.__qualname__}: write out every parameter, {p} cannot be filled in by an agent")
            fields[p.name] = (hints.get(p.name, typing.Any), ... if p.default is p.empty else p.default)
        # Aliases keep pydantic away from the names: a parameter may be called "copy" or "_x".
        model = pydantic.create_model(self.name, __config__=pydantic.ConfigDict(extra="forbid"),
                                      **{f"p{i}": (t, pydantic.Field(d, alias=n)) for i, (n, (t, d)) in enumerate(fields.items())})
        out = hints.get("return", typing.Any)
        self._made = (sig.replace(parameters=params), list(fields), model, pydantic.TypeAdapter(out), out)
        return self._made

    @property
    def returns_nothing(self) -> bool:
        return self._make()[4] is type(None)

    def schema(self) -> dict:
        s = self._make()[2].model_json_schema(by_alias=True)
        s.pop("title", None)
        for p in s.get("properties", {}).values():
            p.pop("title", None)
        return s

    def result_schema(self) -> dict:
        return self._make()[3].json_schema()

    def bind(self, args, kwargs) -> dict:
        "Arguments by name, defaults filled in. Raises TypeError like a normal call."
        sig = self._make()[0]
        try:
            b = sig.bind(*args, **kwargs)
        except TypeError as e:
            raise TypeError(f"{self.fn.__qualname__}: {e}") from None
        if late := [k for k, v in b.arguments.items() if inspect.isawaitable(v)]:
            raise TypeError(f"{self.fn.__qualname__}: {late[0]} is not there yet. Write await before the call it comes from")
        b.apply_defaults()
        return dict(b.arguments)

    def check(self, given: dict, folder: Path | None = None) -> dict:
        "Arguments that fit the declared types, or ValueError with a readable reason."
        _, names, model, _, _ = self._make()
        m = _explain(lambda: model.model_validate(given, context={"folder": folder}))
        return {n: getattr(m, f"p{i}") for i, n in enumerate(names)}

    def store(self, args: dict) -> dict:
        model = self._make()[2]
        m = model.model_construct(**args)
        return jsonable(steady(m.model_dump(by_alias=True, round_trip=True, warnings=False)))

    def load(self, stored: dict) -> dict:
        return self.check(revive(stored))

    def check_result(self, value, folder: Path | None = None):
        return _explain(lambda: self._make()[3].validate_python(value, context={"folder": folder}))

    def store_result(self, value):
        return jsonable(steady(self._make()[3].dump_python(value, by_alias=True, round_trip=True, warnings=False)))

    def load_result(self, stored):
        return self.check_result(revive(stored))

    @property
    def digest(self) -> str:
        return digest([self.fn.__qualname__, self.doc, self.schema(), self.result_schema()])


def fields(v) -> dict | None:
    "What a pydantic model or a dataclass is made of."
    if isinstance(v, pydantic.BaseModel):
        return dict(v)
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: getattr(v, f.name) for f in dataclasses.fields(v)}


def steady(v):
    "Sets have another order in every process: sort them, so that equal arguments have equal hashes."
    if isinstance(v, Iterator):
        raise TypeError(f"a {type(v).__name__} can be read only once: use a list, as a type as well")
    if (inside := fields(v)) is not None:
        v = inside
    if isinstance(v, dict):
        return {k: steady(x) for k, x in v.items()}
    if isinstance(v, (set, frozenset)):
        return sorted((steady(x) for x in v), key=lambda x: json.dumps(jsonable(x), sort_keys=True))
    return [steady(x) for x in v] if isinstance(v, (list, tuple)) else v


def plain(v):
    "What a value looks like in a hash. Of what is not plain data only the kind counts."
    try:
        return jsonable(steady(v))
    except Exception:
        return type(v).__name__


def _explain(f):
    try:
        return f()
    except pydantic.ValidationError as e:
        lines = [f"{'.'.join(str(p) for p in x['loc']) or 'value'}: {x['msg'].removeprefix('Value error, ')}" for x in e.errors(include_url=False)]
        raise ValueError("; ".join(lines)) from None
