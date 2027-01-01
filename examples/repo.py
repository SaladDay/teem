"""One git repository in which many agents write at the same time. A file to copy; team.py uses it.

    class Worker(Agent):
        uses = [Repo]

    with scope(Repo("./app", check="python -m pytest -q")):
        await gather(Worker().build("the import"), Worker().build("the export"))

Everybody has a copy. What they submit is merged and checked before it lands on the branch `teem` of ./app; your own branch and files stay as they are.
Commit first: changes that are not committed are not seen, and git will not merge over them. Attempts that compete get a branch each: Repo("./app", branch=f"try-{n}").
"""
import asyncio
import os
import secrets
import shutil
import signal
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from teem import Principle, Shared, Who, caller, tool


class Repo(Shared):
    """The code everybody works on, a git repository. You have a copy of your own in your folder; nobody sees what you change there until you land it
    with the submit tool of this repository. Land small pieces, early and often. Submitting without changes of your own gets you what others have landed."""

    def __init__(self, path: str | Path, *, check: Callable | str | None = None, branch: str = "teem"):
        """What agents land goes to `branch` of the repository at `path`; its other branches and its files on disk are not touched.
        `check` has to pass before anything lands: a shell command, or a function that gets the folder and answers like the check of a Principle."""
        self.at: list[Who] = []  # who has a copy
        self._path, self._branch = Path(path).expanduser().resolve(), branch
        self._check = Principle("The check of the repository has to pass.", _command(check) if isinstance(check, str) else check)
        self._landing, self._copies = asyncio.Lock(), {}

    async def joined(self, who: Who) -> str:
        copy = self._copy(who)
        async with self._busy(copy):
            if who not in self.at:
                self.at.append(who)
            if not copy.exists():
                await self._ready()
                async with self._aside(copy) as half:
                    await git(who.folder, "clone", "-q", "--shared", "-o", "origin", "--branch", self._branch, "-c", f"user.name={who}",
                              "-c", f"user.email={who}@teem.invalid", "-c", "pull.rebase=false", "-c", "status.showUntrackedFiles=normal", self._path, half)
                    half.rename(copy)
            elif await git(copy, "remote", "get-url", "origin") != str(self._path):
                raise RuntimeError(f"{who} uses two repositories in folders called {copy.name}. Rename one of them")
        return f"Your copy of the code is in {copy.name}/. That folder is the root of the repository."

    async def left(self, who: Who):
        "Copies with work that has not landed stay on disk."
        copy = self._copy(who)
        async with self._busy(copy):
            if who in self.at:  # not so if the run was killed after this had begun
                self.at.remove(who)
            if copy.exists() and copy not in [self._copy(w) for w in self.at] and await self._landed(copy):
                async with self._aside(copy) as half:
                    copy.rename(half)

    @tool
    async def submit(self, message: str) -> str:
        """Land everything you have changed in your copy. It is committed, brought together with what others have landed, and checked.
        On a conflict or a failed check nothing lands: put it right in your copy and submit again. `message` says what you did and why.
        If you have changed nothing, your copy is brought up to date."""
        copy = self._copy(caller())
        async with self._busy(copy):
            if left := await self._conflicts(copy):
                raise ValueError(f"these files still have conflict marks: {', '.join(left)}")
            await git(copy, "add", "-A")
            inner = [line.split("\t")[1] for line in (await git(copy, "diff", "--cached", "--raw")).splitlines() if line.startswith(":000000 160000")]
            if inner := [f for f in inner if (copy / f / ".git").is_dir()]:  # a submodule has a file there
                await git(copy, "reset", "-q")
                raise ValueError(f"these folders are repositories of their own, so their files would not land: {', '.join(inner)}. Remove their .git")
            if await git(copy, "status", "--porcelain") or (copy / ".git" / "MERGE_HEAD").exists():
                await git(copy, "commit", "-q", "-m", message)
            if await self._landed(copy):
                await self._merge(copy)
                return "There is nothing to land: you have no changes. Your copy has everything now that others have landed."
            checked, tries = "", 0
            while True:
                async with self._landing:
                    await self._merge(copy)
                    head = await git(copy, "rev-parse", "HEAD")
                    if tries == 3 and head != checked:  # others keep landing while the check runs: now they wait for it
                        await self._pass(copy)
                        checked = head
                    if not self._check.check or checked == head:
                        await git(copy, "push", "-q", "--recurse-submodules=check", "origin", f"HEAD:refs/heads/{self._branch}")
                        rest = await git(copy, "status", "--short")  # nothing is cleaned up here: it may be a colleague's work
                        return f"Landed as {head[:10]}." + (f" This has changed while the check ran, and has not landed:\n{rest}" if rest else "")
                await self._pass(copy)
                checked, tries = head, tries + 1

    async def landed(self, _=None) -> str | None:
        """For a rule that nobody leaves work behind: Principle("Land your work before you deliver.", check=repo.landed)"""
        if caller() not in self.at:  # it does not use the repository, or its copy is gone because all has landed
            return
        copy = self._copy(caller())
        async with self._busy(copy):
            if not await self._landed(copy):
                return "Your copy of the code has changes that have not landed. Submit them to the repository, or undo them."

    async def _pass(self, copy: Path):
        if why := await self._check.judge(copy):
            raise ValueError(f"Not landed, the check says:\n{why}")

    async def _merge(self, copy: Path):
        await git(copy, "fetch", "-q", "origin", f"refs/heads/{self._branch}")
        try:
            await git(copy, "merge", "-q", "--ff", "-m", "Merge what others have landed", "FETCH_HEAD")
        except GitError:
            files = await git(copy, "diff", "--name-only", "--diff-filter=U")
            if not files:
                raise
            raise ValueError(f"Conflict with what others have landed, in: {', '.join(files.splitlines())}\n"
                             "The files in your copy show both sides. Keep what both of you wanted, then submit again.\n"
                             "A file without conflict marks is your version only; `git show MERGE_HEAD:<file>` shows the other.") from None

    async def _conflicts(self, copy: Path) -> list[str]:
        "Files of an open merge in which nobody has put things right yet."
        files = (await git(copy, "diff", "--name-only", "--diff-filter=U")).splitlines()
        return [f for f in files if (copy / f).is_file() and b"\n<<<<<<< " in b"\n" + (copy / f).read_bytes()]

    async def _landed(self, copy: Path) -> bool:
        if await git(copy, "status", "--porcelain"):
            return False
        if not await git(self._path, "branch", "--list", self._branch):  # somebody has tidied it away
            await self._ready()
        await git(copy, "fetch", "-q", "origin", f"refs/heads/{self._branch}")
        return not await git(copy, "log", "-1", "--format=%h", "HEAD", "--not", "FETCH_HEAD")

    async def _ready(self):
        "The branch agents land on starts where the repository is now. If it is there already, it follows, unless both have gone their own way."
        async with self._landing:
            if up := await git(self._path, "rev-parse", "--show-cdup"):
                raise RuntimeError(f"{self._path} is a folder inside a repository. Give Repo the whole of it: {(self._path / up).resolve()}")
            if at := await git(self._path, "for-each-ref", "--format=%(worktreepath)", f"refs/heads/{self._branch}"):
                raise RuntimeError(f"{at} has the branch {self._branch} checked out. Check out another one, or give Repo another branch to land on")
            try:
                await git(self._path, "fetch", "-q", "--no-write-fetch-head", ".", f"HEAD:refs/heads/{self._branch}")
            except GitError as e:
                if not await git(self._path, "branch", "--list", self._branch):
                    raise RuntimeError(f"{self._path} has no commit to start from: {e}") from None

    def _copy(self, who: Who) -> Path:
        return who.folder / self._path.name

    @asynccontextmanager
    async def _aside(self, copy: Path):
        "Where a copy is while it is made or removed: what was cut off half way must not be taken for one."
        half = copy.with_name(f".{copy.name}.half")
        half.mkdir(exist_ok=True)
        try:
            yield half / secrets.token_hex(4)  # there may be files of another user in it that we cannot delete
        finally:
            await asyncio.to_thread(shutil.rmtree, half, ignore_errors=True)

    def _busy(self, copy: Path) -> asyncio.Lock:
        "One thing at a time in a copy: agents with the same `folder` share it."
        return self._copies.setdefault(str(copy), asyncio.Lock())


class GitError(ValueError):
    pass


async def git(folder: Path, *args) -> str:
    settings = "core.quotepath=off", "commit.gpgsign=false", "push.gpgSign=false", "core.hooksPath=/dev/null"
    code, out, err = await _run("git", *(x for s in settings for x in ("-c", s)), *map(str, args), cwd=folder)
    if code:
        raise GitError(f"git {args[0]}: {(err or out).strip()}")
    return out.strip()


def _command(line: str) -> Callable:
    async def check(folder: Path) -> str | None:
        code, out, err = await _run("sh", "-c", line, cwd=folder)
        return f"{line} (exit code {code})\n{(out + err)[-6000:]}" if code else None
    return check


async def _run(*args: str, cwd: Path) -> tuple[int, str, str]:
    # asyncio would kill git if it is cut off while it starts it
    p = subprocess.Popen(  # noqa: ASYNC220
        args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    over = asyncio.get_running_loop().run_in_executor(_threads, p.communicate)
    try:
        out, err = await asyncio.shield(over)
    except BaseException:
        if args[0] != "git":  # cut off, git would leave its lock files behind
            with suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
        await asyncio.wait([over])
        raise
    return p.returncode, out.decode(errors="replace"), err.decode(errors="replace")


_threads = ThreadPoolExecutor(1000)  # one for each process that runs, they only wait
