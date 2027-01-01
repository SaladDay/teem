"examples/repo.py: one git repository in which many agents write."
import asyncio
import os
import re
import shutil
import subprocess
import time

import pretend
import pytest
from pretend import Call, Pretend, settled, submit, until
from repo import Repo
from repo import git as repo_git

from teem import Agent, GaveUp, Principle, gather, scope, task

h = Pretend("test_repo")


def go(flow, folder):
    return pretend.go(flow, folder, limit=12)


def git(at, *a):
    return subprocess.run(["git", "-C", str(at), *a], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def code(tmp_path):
    at = tmp_path / "code"
    at.mkdir()
    git(at, "init", "-q", "-b", "main")
    git(at, "config", "user.name", "me")
    git(at, "config", "user.email", "me@example.invalid")
    (at / "a.txt").write_text("one\ntwo\nthree\n")
    (at / "ünder.txt").write_text("x\n")
    git(at, "add", "-A")
    git(at, "commit", "-qm", "start")
    return at


class Coder(Agent):
    harness = h
    uses = [Repo]

    @task
    async def change(self, what: str) -> str:
        "Change it."


def test_changes_land_on_a_branch_of_their_own(tmp_path, code):
    def brain(t):
        n = t.name[-1]
        if not t.all_results:
            (t.folder / "code" / f"new-{n}.txt").write_text(n)
            return Call("repo_submit", {"message": f"add {n}"})
        return "ok" if len(t.all_results) > 1 else submit("change", t.all_results[0])
    h.plays(brain)

    async def flow():
        with scope(Repo(code)):
            return await gather(*(Coder().change(str(i)) for i in range(6)))
    assert all("Landed as" in r for r in go(flow(), tmp_path / "run"))
    assert git(code, "status", "--porcelain") == "" and git(code, "branch", "--show-current") == "main" and not (code / "new-1.txt").exists()
    assert git(code, "ls-tree", "--name-only", "teem").count("new-") == 6
    assert set(git(code, "log", "--no-merges", "--format=%an", "main..teem").split()) == {f"coder-{i}" for i in range(1, 7)}
    assert not list((tmp_path / "run").glob("agents/*/code"))  # all landed, so the copies are gone
    settled(tmp_path / "run")


def test_whoever_changes_nothing_gets_what_others_have_landed(tmp_path, code):
    here, landed = asyncio.Event(), asyncio.Event()

    async def brain(t):
        new, n = t.folder / "code" / "new.txt", len(t.results)
        if "what: read" in t.heard:
            here.set()
            await landed.wait()
            return [Call("repo_submit", {"message": "nothing"}), submit("change", f"{new.exists()} {t.results}"), "ok"][n]
        await here.wait()
        if n:
            landed.set()
        else:
            new.write_text("x")
        return [Call("repo_submit", {"message": "new"}), submit("change", "ok"), "ok"][n]
    h.plays(brain)

    async def flow():
        with scope(Repo(code)):
            return await gather(Coder().change("read"), Coder().change("write"))
    said = go(flow(), tmp_path / "run")[0]
    assert said.startswith("True") and "nothing to land" in said


def test_a_conflict_is_settled_by_the_later_one(tmp_path, code):
    both = asyncio.Event()

    async def brain(t):
        a, n = t.folder / "code" / "a.txt", t.name[-1]
        if len(t.all_results) == 0:
            a.write_text(f"one\ntwo by {n}\nthree\n")
            if n == "2":
                await both.wait()
            return Call("repo_submit", {"message": f"by {n}"})
        both.set()
        if "Conflict" in t.all_results[-1]:
            assert "a.txt" in t.all_results[-1] and "<<<<<<<" in a.read_text()
            return Call("repo_submit", {"message": "without a look"})
        if "conflict marks" in t.all_results[-1]:
            a.write_text("one\ntwo by both\nthree\n")
            return Call("repo_submit", {"message": "settled"})
        return "ok" if t.answers("submit_change") else submit("change", "ok")
    h.plays(brain)

    async def flow():
        with scope(Repo(code)):
            await gather(Coder().change("a"), Coder().change("b"))
    go(flow(), tmp_path / "run")
    assert git(code, "show", "teem:a.txt") == "one\ntwo by both\nthree"


@pytest.mark.parametrize("check", ["! grep -q wrong a.txt", lambda at: "wrong is wrong" if "wrong" in (at / "a.txt").read_text() else None])
def test_nothing_lands_that_fails_the_check(tmp_path, code, check):
    said = []

    def brain(t):
        a = t.folder / "code" / "a.txt"
        if len(t.all_results) < 2:
            a.write_text(["wrong", "right"][len(t.all_results)])
            return Call("repo_submit", {"message": "try"})
        said[:] = t.all_results
        return "ok" if len(t.all_results) > 2 else submit("change", "ok")
    h.plays(brain)

    async def flow():
        with scope(Repo(code, check=check, branch="work")):
            await Coder().change("a")
    go(flow(), tmp_path / "run")
    assert "Not landed, the check says" in said[0] and "Landed" in said[1]
    assert git(code, "show", "work:a.txt") == "right"


def test_nobody_leaves_work_behind(tmp_path, code):
    repo = Repo(code)

    class Tidy(Coder):
        principles = [Principle("Land your work before you deliver.", check=repo.landed)]

    def brain(t):
        if not t.all_results:
            (t.folder / "code" / "a.txt").write_text("new")
            return submit("change", "early")
        if "have not landed" in t.all_results[-1]:
            return Call("repo_submit", {"message": "now"})
        return "ok" if "Landed" not in t.all_results[-1] else submit("change", "late")
    h.plays(brain)

    async def flow():
        with scope(repo):
            return await Tidy().change("a")
    assert go(flow(), tmp_path / "run") == "late"
    assert git(code, "show", "teem:a.txt") == "new"


def test_the_branch_may_not_be_checked_out(tmp_path, code):
    h.plays(lambda t: submit("change", "ok"))

    async def flow():
        with scope(Repo(code, branch="main")):
            await Coder().change("a")
    with pytest.raises(RuntimeError, match="checked out"):
        go(flow(), tmp_path / "run")
    git(code, "branch", "teem")
    git(code, "worktree", "add", "-q", tmp_path / "look", "teem")
    with pytest.raises(RuntimeError, match="look has the branch teem checked out"):
        coded(tmp_path / "run2", code)


def lands(change=None, answer="ok"):
    "Somebody who changes something, lands it and delivers what that said."
    def brain(t):
        if not t.all_results:
            (change or (lambda at: (at / "new.txt").write_text("new")))(next(p for p in t.folder.iterdir() if p.name != "home" and (p / ".git").exists()))
            return Call("repo_submit", {"message": "mine"})
        return "ok" if t.answers("submit_change") else submit("change", t.all_results[-1])
    h.plays(brain)


def coded(folder, *a, **kw):
    async def flow():
        with scope(repo := Repo(*a, **kw)):
            return await Coder(principles=[Principle("Land your work.", check=repo.landed)]).change("a")
    return go(flow(), folder)


def test_the_folder_above(tmp_path, code, monkeypatch):
    (code / "scripts").mkdir()
    monkeypatch.chdir(code / "scripts")
    lands()
    assert "Landed" in coded(tmp_path / "run", "..") and git(code, "show", "teem:new.txt") == "new"


def test_a_folder_inside_a_repository_is_refused(tmp_path, code):
    (code / "app").mkdir()
    lands()
    with pytest.raises(RuntimeError, match="Give Repo the whole of it"):
        coded(tmp_path / "run", code / "app")
    assert "teem" not in git(code, "branch")


def test_an_empty_repository_is_refused(tmp_path):
    (tmp_path / "empty").mkdir()
    git(tmp_path / "empty", "init", "-q")
    lands()
    with pytest.raises(RuntimeError, match="has no commit to start from"):
        coded(tmp_path / "run", tmp_path / "empty")


def test_a_bare_repository(tmp_path, code):
    subprocess.run(["git", "clone", "-q", "--bare", code, tmp_path / "bare.git"], check=True)
    lands()
    assert "Landed" in coded(tmp_path / "run", tmp_path / "bare.git") and git(tmp_path / "bare.git", "show", "teem:new.txt") == "new"


def test_what_the_check_leaves_behind_and_the_settings_of_the_user_are_in_nobodys_way(tmp_path, code, monkeypatch):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("pre-push", "pre-commit"):
        (hooks / name).write_text("#!/bin/sh\nexit 1\n")
        (hooks / name).chmod(0o755)
    (tmp_path / "gitconfig").write_text(f"[core]\nhooksPath = {hooks}\n[merge]\nff = only\n[pull]\nff = only\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))

    async def flow():
        with scope(repo := Repo(code, check="echo junk > junk.txt")):
            rule = Principle("Land your work.", check=repo.landed)
            return await gather(*(Coder(principles=[rule]).change(x) for x in "ab"))

    def brain(t):
        if not t.all_results:
            (t.folder / "code" / f"{t.name}.txt").write_text("new")
            return Call("repo_submit", {"message": "mine"})
        if "Accepted" in t.all_results[-1]:
            return "ok"
        (t.folder / "code" / "junk.txt").unlink(missing_ok=True)
        return submit("change", t.all_results[0])
    h.plays(brain)
    assert all("Landed" in r and "?? junk.txt" in r for r in go(flow(), tmp_path / "run"))
    assert "junk" not in git(code, "ls-tree", "--name-only", "teem") and git(code, "ls-tree", "--name-only", "teem").count("coder-") == 2


def test_the_next_run_starts_from_what_the_user_has_now(tmp_path, code):
    lands()
    coded(tmp_path / "one", code)
    git(code, "merge", "-q", "teem")
    (code / "by-hand.txt").write_text("x")
    git(code, "add", "-A")
    git(code, "commit", "-qm", "by hand")
    lands(lambda at: (at / "seen.txt").write_text(" ".join(sorted(f.name for f in at.iterdir()))))
    coded(tmp_path / "two", code)
    assert "by-hand.txt" in git(code, "show", "teem:seen.txt")


def test_a_clone_that_was_cut_off_is_made_again(tmp_path, code):
    half = tmp_path / "run/agents/coder-1/.code.half"
    half.mkdir(parents=True)
    (half / "a.txt").write_text("half of it")
    lands()
    assert "Landed" in coded(tmp_path / "run", code) and not half.exists()


def test_killed_while_somebody_leaves(tmp_path, code):
    class Me(str):
        folder = tmp_path / "me"
    Me.folder.mkdir()

    async def flow():
        repo, me = Repo(code), Me("coder-1")
        await repo.joined(me)
        repo.at.clear()  # killed after this and before the copy was gone
        await repo.left(me)
        await repo.left(me)
    asyncio.run(flow())
    assert [*Me.folder.iterdir()] == [] and code.exists()


def test_a_check_does_not_touch_the_work_of_a_colleague(tmp_path, code):
    checking = tmp_path / "checking"

    @h.plays
    async def brain(t):
        n = len(t.all_results)
        if not n:
            if "back" in t.heard:
                await until(checking.exists)
            (t.folder / "code" / ("back.txt" if "back" in t.heard else "front.txt")).write_text("x")
        return [Call("repo_submit", {"message": "x"}), submit("change", "x"), "ok"][n]

    async def flow():
        with scope(Repo(code, check=f"touch {checking}; sleep .3")):
            await gather(*(Coder(folder="team").change(x) for x in ("front", "back")))
    go(flow(), tmp_path / "run")
    assert {"front.txt", "back.txt"} <= {*git(code, "ls-tree", "--name-only", "teem").split()}


@pytest.mark.parametrize("how", ["shallow", "branch deleted", "settings", "undeletable"])
def test_unusual_repositories(tmp_path, code, how, monkeypatch):
    if how == "shallow":
        git(code, "commit", "--allow-empty", "-qm", "second")
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{code}", tmp_path / "shallow"], check=True)
        code = tmp_path / "shallow"
    if how == "settings":
        (tmp_path / "gitconfig").write_text("[status]\nshowUntrackedFiles = no\n[clone]\ndefaultRemoteName = up\n[push]\ngpgSign = true\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))

    @h.plays
    def brain(t):
        if "Accepted" in "".join(t.results):
            return "ok"
        if t.results:
            return submit("change", t.results[-1])
        copy, name = t.folder / code.name, re.search(r"what: (.*)", t.said)[1]
        if name == "two" and how == "branch deleted":
            git(code, "merge", "-q", "teem")
            git(code, "branch", "-d", "teem")
        (copy / f"{name}.txt").write_text("x")
        if how == "undeletable":
            (copy / "build").mkdir()
            (copy / "build" / ".gitignore").write_text("*")
            (copy / "build").chmod(0o555)
        return Call("repo_submit", {"message": "x"})

    async def flow():
        with scope(repo := Repo(code)):
            rule = Principle("Land your work.", check=repo.landed)
            one = Coder(principles=[rule])
            return [await one.change("one"), await (one if how == "undeletable" else Coder(principles=[rule])).change("two")]
    try:
        assert all("Landed" in r for r in go(flow(), tmp_path / "run"))
    finally:
        for f in tmp_path.rglob("build"):
            f.chmod(0o755)
    assert {"one.txt", "two.txt"} <= {*git(code, "ls-tree", "--name-only", "teem").split()}


def test_a_repository_inside_the_copy(tmp_path, code):
    @h.plays
    def brain(t):
        site = t.folder / "code" / "site"
        if not t.all_results:
            site.mkdir()
            git(site, "init", "-q")
            (site / "page.txt").write_text("x")
            git(site, "add", "-A")
            git(site, "-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit", "-qm", "x")
            return Call("repo_submit", {"message": "x"})
        if len(t.all_results) == 1:
            shutil.rmtree(site / ".git")
            return Call("repo_submit", {"message": "x"})
        return "ok" if t.answers("submit_change") else submit("change", "\n".join(t.all_results))

    async def flow():
        with scope(Repo(code)):
            return await Coder().change("x")
    said = go(flow(), tmp_path / "run")
    assert "repositories of their own, so their files would not land: site" in said and git(code, "show", "teem:site/page.txt") == "x"


def test_work_inside_a_submodule_does_not_get_lost(tmp_path, code):
    lib, me = tmp_path / "lib", ["-c", "user.name=x", "-c", "user.email=x@example.invalid"]
    lib.mkdir()
    git(lib, "init", "-q")
    (lib / "a.txt").write_text("old")
    git(lib, "add", "-A")
    git(lib, *me, "commit", "-qm", "x")
    git(code, "-c", "protocol.file.allow=always", "submodule", "add", "-q", lib, "lib")
    git(code, *me, "commit", "-qm", "with a submodule")

    @h.plays
    def brain(t):
        copy, n = t.folder / "code", len(t.all_results)
        if n == 0:
            git(copy, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
            (copy / "lib" / "a.txt").write_text("new")
            git(copy / "lib", *me, "commit", "-qam", "x")
        if n == 1:
            git(copy, "reset", "-q", "--hard", "origin/teem")
            (copy / "site").mkdir()
            (copy / "site" / "b.txt").write_text("new")
            git(copy / "site", "init", "-q")
            git(copy / "site", "add", "-A")
            git(copy / "site", *me, "commit", "-qm", "x")
        return [Call("repo_submit", {"message": "x"}), Call("repo_submit", {"message": "x"}), submit("change", "\n".join(t.all_results)), "ok"][n]

    async def flow():
        with scope(Repo(code)):
            return await Coder().change("x")
    said = go(flow(), tmp_path / "run")
    assert "not be found on any remote" in said and "repositories of their own" in said and "Landed" not in said


def test_a_run_that_ends_while_somebody_leaves_the_repository(tmp_path, code):
    h.plays(lambda t: "I will not.")

    async def flow():
        with scope(Repo(code)):
            await Coder().change("x")
    begun = time.monotonic()
    with pytest.raises(GaveUp):
        go(flow(), tmp_path / "run")
    assert time.monotonic() - begun < 5


def test_git_is_not_cut_off_half_way(tmp_path, code, monkeypatch):
    slow = tmp_path / "bin" / "git"
    slow.parent.mkdir()
    slow.write_text(f"#!/bin/sh\nsleep .3\nexec {shutil.which('git')} \"$@\"\n")
    slow.chmod(0o755)
    monkeypatch.setenv("PATH", f"{slow.parent}:{os.environ['PATH']}")

    async def flow():
        t = asyncio.create_task(repo_git(code, "branch", "made"))
        await asyncio.sleep(.1)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    asyncio.run(flow())
    assert git(code, "branch", "--list", "made")


def test_a_rule_about_landing_leaves_alone_who_has_no_copy(tmp_path, code):
    h.plays(lambda t: "ok" if t.results else submit("think", "x"))

    class Thinker(Agent):
        harness = h

        @task
        async def think(self) -> str:
            "Think."

    async def flow():
        repo = Repo(code)
        with scope(repo, principles=[Principle("Land your work.", check=repo.landed)]):
            return await Thinker().think()
    assert go(flow(), tmp_path / "run") == "x"


def test_two_repositories_with_the_same_name(tmp_path, code):
    class Front(Repo):
        "The front."

    class Back(Repo):
        "The back."
    other = tmp_path / "other" / "code"
    subprocess.run(["git", "clone", "-q", code, other], check=True)
    h.plays(lambda t: submit("change", "x"))

    async def flow():
        with scope(Front(code), Back(other)):
            await Coder(uses=[Front, Back]).change("x")
    with pytest.raises(RuntimeError, match="two repositories in folders called code"):
        go(flow(), tmp_path / "run")
