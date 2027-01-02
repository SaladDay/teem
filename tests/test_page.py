"What the web page calculates before it draws: what is in the picture, where it stands, the list, the past. Run with node, without a browser."
import json
import random
import re
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

import teem.web
from teem.graph import Given, Scope
from teem.look import STATES
from teem.things import Entry, Thing

HTML = Path(teem.web.__file__).with_name("index.html").read_text(encoding="utf-8")
PLAN, REST = re.findall(r"<script[^>]*>(.*?)</script>", HTML, re.DOTALL)
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="there is no node")
NOW = 10_000
DRAW = """
const all = {run: run.run, ...Object.fromEntries(PARTS.map(p => [p, new Map(Object.entries(run[p]))]))}
const draw = (wide, high) => {
  const {page, people, inside, things} = scene(all, 100), out = arrange(split(order(page.kids)), wide, high, {few: people.length <= FEW, inside})
  return {page, people, inside, things, ...out}
}
"""


def js(code: str, run=None, **given):
    "What `code` returns, with the functions of the page and `given` at hand; of a run also `all`, as the page keeps it, and `draw`."
    values = "".join(f"const {k} = {json.dumps(v)};\n" for k, v in {**given, **({"run": run.all} if run else {})}.items()) + (DRAW if run else "")
    r = subprocess.run(["node", "-"], input=f"{PLAN}\nconst answer = (() => {{ {values}{code} }})()\nconsole.log(JSON.stringify(answer))",
                       capture_output=True, text=True, timeout=60, check=False)
    assert not r.returncode, r.stderr
    return json.loads(r.stdout)


class Run:
    "What the feed says of a run, one second between two tasks."

    def __init__(self, state="running", **more):
        self.run = {"state": state, "asked": {}, "folder": "x", "rules": [], "last": [], "plan": {}} | more
        self.all = {"run": self.run, "agents": {}, "tasks": {}, "scopes": {}, "things": {}, "sets": {}}

    def add(self, task="Worker.do", after=(), state="done", who="", **more):
        "Somebody is given a task when those of `after` are over. Gives it as the page knows it."
        id, at = str(len(self.all["tasks"]) + 1), float(len(self.all["tasks"]) + 1)
        who, over = who or f"{task.split('.')[0].lower()}-{id}", state in ("done", "gaveup")
        about = {k: more.pop(k) for k in tuple(more) if k in teem.web.PERSON}
        given = {"who": who, "task": task, "about": f"Job {id}", "state": state if over else "open", "result": '"It works."' if over else "", "made": at,
                 "told": at, "ended": at + 10 if over else 0, "knows": "", "by": "", "parts": [i[1:] for i in after], "after": [], "scope": "",
                 "rules": []} | more
        assert given.keys() == set(Given.__dataclass_fields__)
        person = {"name": who, "kind": task.split(".")[0], "state": state, "note": "", "doing": "", "since": at, "last": at, "tokens": 0, "cost": 0, "starter": ""}
        assert person.keys() == set(teem.web.PERSON)
        self.all["tasks"][id], self.all["agents"][who] = given, person | about
        return f"#{id}"

    def scope(self, *things, up="", rules=(), about=""):
        id = f"scope {len(self.all['scopes'])}"
        self.all["scopes"][id] = vars(Scope(up, list(things), list(rules), about))
        return id

    def thing(self, kind="Board", entries=()):
        "`entries`: title, state, who, and the titles of those it rests on."
        id = f"flow/{kind}:{len(self.all['things'])}"
        self.all["things"][id] = vars(Thing(kind, "", "", {title: vars(Entry(title, state, [who], list(ups))) for title, state, who, ups in entries}))
        return id


class Picture:
    "Where everything stands: `at` of each sign, `rooms` as left, top, right, bottom with who is inside, and the lines that are seen."

    def __init__(self, run, wide=1000, high=700):
        self.at, self.size, self.words, self.rooms, self.ways, self.fits, self.heads = js("""
            const p = draw(wide, high), signs = p.marks.filter(n => n.sort !== "knot"), names = r => r.kids.flatMap(k => k.sort === "room" ? names(k) : [k.id])
            const ways = p.ways.filter(w => !w.hid).map(w => [w.from.id, w.to.id, w.pts, !!w.same])
            return [Object.fromEntries(signs.map(n => [n.id, [n.x, n.y]])), p.S.size, signs.filter(n => n.wide).map(n => n.id),
              p.rooms.map(r => [r.x, r.y, r.x + r.w, r.y + r.h, names(r.room), r.title || ""]), ways, p.fits, p.heads.map(h => [h.text, h.x, h.y])]
            """, run, wide=wide, high=high)

    def rows(self):
        "The signs, row by row."
        out = {}
        for id, (x, y) in sorted(self.at.items(), key=lambda a: a[1][::-1]):
            out.setdefault(round(y), []).append(id)
        return [*out.values()]

    def x(self, *ids):
        return [round(self.at[i][0]) for i in ids]


def test_the_page_is_one_file_and_writes_only_text():
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "src=", "@import", "url(http"):
        assert bad not in HTML, bad
    assert set(re.findall(r"https?://[\w./]+", HTML)) == {"http://www.w3.org/2000/svg"}
    assert max(len(line) for line in HTML.splitlines()) <= 160


@needs_node
def test_the_page_can_be_read_by_a_browser():
    r = subprocess.run(["node", "--check", "-"], input=PLAN + REST, capture_output=True, text=True, timeout=30, check=False)
    assert not r.returncode, r.stderr


@needs_node
def test_everything_is_said_in_both_languages():
    for key, words in js("return Object.fromEntries(Object.entries(WORDS).map(([k, w]) => [k, w.map(x => typeof x)]))").items():
        assert len(words) == 2 and words[0] == words[1], key
    said = set(re.findall(r'\bsay\("(\w+)"', HTML)) | set(re.findall(r'data-say="(\w+)"', HTML))
    kinds = {"t_" + k for k in ("told", "text", "human", "asks", "waits", "refused", "failed", "retry", "trouble", "error", "done", "gaveup", "does", "tool", "shortened")}
    over = {"over_" + s for s in ("done", "failed", "stopped", "killed")} | {"e_" + s for s in ("done", "working", "queued", "gaveup", "dropped", "paused")}
    assert not (said | set(STATES) | kinds | over) - {"t_", "e_", "over_"} - set(js("return Object.keys(WORDS)"))


# what is in the picture, and where

@needs_node
def test_what_came_after_stands_below_and_what_was_at_the_same_time_beside():
    run = Run()
    plan = run.add("Planner.plan")
    parts = [run.add(after=[plan]) for _ in range(3)]
    end = run.add("Writer.write", after=parts)
    p = Picture(run)
    assert p.rows() == [[plan], parts, [end]]
    assert p.x(plan, parts[1], end) == p.x(parts[1]) * 3  # the one in the middle stands exactly below
    assert p.fits and {w[:2] == [plan, x] for w in p.ways for x in parts} == {True, False}


@needs_node
def test_who_shares_something_stands_in_one_room_with_it():
    run = Run()
    squads = []
    for _ in range(3):
        board = run.thing(entries=[("Who begins?", "", "", []), ("I do.", "", "", ["Who begins?"])])
        here = run.scope(board, about="water")
        squads.append([board, *(run.add(scope=here) for _ in range(4))])
    end = run.add("Writer.write", after=[i for s in squads for i in s[1:]])
    p = Picture(run)
    assert [r[4] for r in p.rooms] == [s[1:] for s in squads]
    for (left, top, right, bottom, _, _), (board, *people) in zip(p.rooms, squads, strict=True):
        for id, (x, y) in p.at.items():
            assert (left < x < right and top < y < bottom) == (id in people or id.startswith(board)), id
        assert bottom < p.at[end][1]
    assert len(p.ways) == 2 * 3 or len({w[0] for w in p.ways}) == 3  # from each room one line, not one from everybody


@needs_node
def test_rooms_stand_side_by_side_if_somebody_was_in_both_at_the_same_time():
    run = Run()
    shop, inn = run.scope(run.thing()), run.scope(run.thing())
    ada, bo = run.add(scope=shop, who="ada"), run.add(scope=shop, who="bo", state="working")
    later, cy = run.add(scope=inn, who="ada", knows=ada[1:], state="working"), run.add(scope=inn, who="cy", state="working")
    at = Picture(run, 1300).at
    assert at[ada][1] == at[bo][1] == at[later][1] == at[cy][1]  # she has gone over, he is still there
    for id in (ada, bo):
        run.all["tasks"][id[1:]] |= {"state": "done", "ended": 2.5}
    at = Picture(run, 1300).at
    assert at[ada][1] == at[bo][1] < at[later][1] == at[cy][1]  # all of them had left before she came there


@needs_node
def test_in_a_room_all_have_their_names_or_nobody():
    run = Run()
    for _ in range(2):
        here = run.scope(run.thing(), about="water")
        for n in range(4):
            run.add(scope=here, about=f"The {n}. part of the work", state=("working", "done", "waiting", "working")[n])
    assert (Picture(run, 900, 200).words, len(Picture(run, 900, 500).words)) == ([], 8)


@needs_node
def test_a_lane_says_its_name_once():
    run = Run()
    lanes = []
    for topic in ("tides", "winds"):
        draft = run.add("Writer.draft", about=topic)
        lanes.append([draft, review := run.add("Critic.review", after=[draft], about=topic), run.add("Writer.revise", after=[review], about=topic)])
    assert Picture(run).words == [lane[0] for lane in lanes]


@needs_node
def test_a_scope_with_nothing_of_its_own_is_no_room_and_what_most_share_lies_open():
    run = Run()
    empty, board = run.scope(), run.thing()
    for _ in range(3):
        run.add(scope=empty)
    assert Picture(run).rooms == []
    shared = run.scope(board)
    for _ in range(4):
        run.add(scope=shared)  # more than half of all: a frame would only say who has no part in it
    assert Picture(run).rooms == [] and js("return draw(1000, 700).page.things", run) == [board]


@needs_node
def test_what_is_said_twice_is_said_once():
    run = Run()
    for _ in range(2):
        for _ in range(2):
            run.add(scope="scope 0" if len(run.all["tasks"]) < 2 else "scope 1")
        run.scope(run.thing(), about="the same")
    run.add(), run.add()
    assert [r[5] for r in Picture(run).rooms] == ["", ""]


@needs_node
def test_lines_that_say_the_same_meet():
    run = Run()
    first = [run.add("Adviser.advise") for _ in range(4)]
    run.all["sets"]["s1"] = [i[1:] for i in first]
    then = [run.add("Adviser.improve", parts="s1") for _ in range(5)]
    p = Picture(run)
    assert p.rows() == [first, then]
    assert sorted({w[0] for w in p.ways if w[0] in first}) == first and len(p.ways) == 4 + 5  # not twenty


@needs_node
def test_the_next_round_stands_below_the_last_one():
    run = Run()
    text = run.add("Writer.draft", who="writer")
    rounds = []
    for _ in range(3):
        rounds.append(run.add("Critic.review", after=[text]))
        text = run.add("Writer.revise", after=[rounds[-1]], who="writer", knows=text[1:])
    p = Picture(run)
    assert len(set(p.x(*rounds))) == 1 and len(set(p.x("#1", "#3", "#5", "#7"))) == 1 and p.x("#1") != p.x("#2")


@needs_node
def test_one_agent_in_many_branches_is_one_band():
    run = Run()
    old = [run.add("Reader.read") for _ in range(5)]
    last = ""
    for o in old:
        last = run.add("Veteran.explain", after=[o], who="veteran", knows=last[1:])
    p = Picture(run)
    assert len(p.rows()) == 2
    assert [w[:2] for w in p.ways if w[3]] == [["#6", "#10"]]  # from the first to the last, level


@needs_node
def test_those_who_are_alike_are_folded_if_there_are_many():
    run = Run()
    first = run.add("Lister.list")
    read = [run.add("Reader.read", after=[first]) for _ in range(150)]
    run.add("Writer.write", after=read)
    p = Picture(run)
    rows = p.rows()
    assert p.fits and rows[0] == [first] and len(rows[1]) > 10 and [i for row in rows[1:-1] for i in row] == read


def anything(seed):
    "A program that nobody would write: squads with boards, lone ones, and who comes after whom by chance."
    dice, run = random.Random(seed), Run()
    scopes = ["", *(run.scope(run.thing(entries=[(f"{n} {i}", "", "", []) for i in range(dice.randrange(9))])) for n in range(dice.randrange(4)))]
    for n in range(dice.randrange(6, 40)):
        here, known = dice.choice(scopes), [f"#{i + 1}" for i in range(n)]
        run.add(f"Kind{dice.randrange(3)}.do", after=dice.sample(known, min(n, dice.choice((0, 1, 1, 1, 2, 5)))), scope=here)
    return run


@needs_node
@pytest.mark.parametrize("seed", range(12))
def test_nothing_lies_on_something_else(seed):
    wide, high = [(1388, 680), (900, 700), (362, 1e5)][seed % 3]
    p = Picture(anything(seed), wide, high)
    spots = list(p.at.items())
    for i, (a, (x, y)) in enumerate(spots):
        assert not p.fits or (-20 <= x <= wide + 20 and 0 <= y <= high), a
        for b, (u, v) in spots[:i]:
            assert max(abs(x - u), abs(y - v)) >= 1.9 * p.size, (a, b)
    for i, a in enumerate(p.rooms):
        for b in p.rooms[:i]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)
        for id in p.at:
            x, y = p.at[id]
            assert id[0] != "#" or (a[0] < x < a[2] and a[1] < y < a[3]) == (id in a[4]), id


@needs_node
@pytest.mark.parametrize("seed", range(6))
def test_no_line_goes_through_somebody_else(seed):
    run = Run()
    dice = random.Random(seed)
    for n in range(30):
        run.add(after=[f"#{i + 1}" for i in dice.sample(range(max(0, n - 9), n), min(n, dice.choice((1, 1, 2))))])
    p = Picture(run, 1388, 900)
    for a, b, points, _ in p.ways:
        for (x, y), (u, v) in pairwise(points):
            for id, (s, t) in p.at.items():
                if id not in (a, b) and x == u:  # the parts that go down
                    assert abs(s - x) >= p.size or not min(y, v) < t < max(y, v), (a, b, id)


@needs_node
def test_nobody_moves_when_a_state_changes():
    was = Picture(anything(3)).at
    again = anything(3)
    for i, (t, a) in enumerate(zip(again.all["tasks"].values(), again.all["agents"].values(), strict=True)):
        t |= {"state": "open", "ended": 0}
        a |= {"state": ("waiting", "paused", "queued")[i % 3], "tokens": i, "last": 77.0}
    assert Picture(again).at == was


@needs_node
def test_who_waits_for_a_person_has_words_where_nobody_else_has_room_for_them():
    run = Run()
    first = run.add("Planner.plan")
    asks = [run.add(after=[first], state="asking" if n == 11 else "working", note="Red or blue?") for n in range(16)][11]
    p = Picture(run, 900, 500)
    assert p.words == [asks]


@needs_node
def test_a_large_run_has_words_where_it_matters():
    run = Run("done", last=["41"])
    lead = run.add("Planner.plan")
    for n in range(39):
        run.add(after=[lead], state="gaveup" if n == 7 else "done")
    end = run.add("Writer.write", after=[f"#{n}" for n in range(2, 41)])
    assert set(Picture(run).words) >= {lead, end} and len(Picture(run).words) < 6
    assert js("return draw(1000, 700).people.filter(n => n.made).map(n => n.id)", run) == [end]


def steps(*all):
    "A plan. Of each step: task, n, ups, phase, and what is not as usual."
    usual = {"by": "", "room": -1, "loops": [], "maybe": False}
    return [{"kind": task.split(".")[0], "task": task, "n": n, "ups": ups, "phase": phase} | usual | more for task, n, ups, phase, more in all]


@needs_node
def test_what_is_planned_stands_dotted_below_until_it_is_there():
    plan = steps(("Planner.plan", 1, [], 0, {}), ("Worker.do", 0, [0], 1, {"loops": [1]}), ("Writer.write", 1, [1], 2, {}))
    run = Run(plan={"steps": plan, "rooms": []})
    first = run.add("Planner.plan", state="working")
    shown = "return draw(1000, 700).people.map(n => [n.id, n.sign])"
    assert [s for _, s in js(shown, run)] == ["working"] + ["planned"] * 4  # nobody knows how many: three stand for them
    rows = Picture(run).rows()
    assert [len(r) for r in rows] == [1, 3, 1] and rows[0] == [first]
    for _ in range(5):
        run.add(after=[first], state="working")
    assert [s for _, s in js(shown, run)] == ["working"] * 6 + ["planned"]
    run.run["state"] = "done"
    assert len(js(shown, run)) == 6


@needs_node
def test_rooms_are_planned_as_well_and_give_way_to_those_that_are_there():
    "Three squads of two with a board each, and one library for all. Then a writer."
    plan = steps(("Worker.do", 6, [], 0, {"room": 1, "loops": [1, 2]}), ("Writer.write", 1, [0], 1, {"room": 0}))
    rooms = [{"up": -1, "things": ["Library"], "n": 1, "name": "", "loops": []}, {"up": 0, "things": ["Board"], "n": 3, "name": "squad", "loops": [1]}]
    run = Run(plan={"steps": plan, "rooms": rooms})
    seen = """const {page, things} = draw(1000, 700), rooms = page.kids.filter(k => k.sort === "room")
        return [page.things.map(t => things.get(t).kind), rooms.map(r => [!r.step, r.things.map(t => things.get(t).kind), r.kids.map(k => k.sign)])]"""
    squad = [False, ["Board"], ["planned", "planned"]]
    assert js(seen, run) == [["Library"], [squad] * 3]
    everybody = run.scope(run.thing("Library"))
    for n in (1, 2):
        there = run.scope(run.thing("Board"), up=everybody)
        for _ in range(2):
            run.add(scope=there, state="working")
        assert js(seen, run) == [["Library"], [[True, ["Board"], ["working", "working"]]] * n + [squad] * (3 - n)]


@needs_node
def test_each_round_of_a_loop_has_its_own_way_as_soon_as_it_is_there():
    "Squads, nobody knows how many. Each writes a patch, which is reviewed, and revised if it has to be. Then there is a release."
    loop = {"loops": [1]}
    plan = steps(("Member.look", 0, [], 0, {"room": 0, "loops": [1, 2]}), ("Writer.patch", 0, [0], 1, loop), ("Judge.review", 0, [1], 2, loop),
                 ("Writer.revise", 0, [1, 2], 2, {**loop, "maybe": True}), ("Lead.release", 1, [1, 3], 3, {}))
    run = Run(plan={"steps": plan, "rooms": [{"up": -1, "things": ["Board"], "n": 0, "name": "squad", "loops": [1]}]})
    ways = """const {people} = draw(1400, 900), name = n => n.t ? n.id : n.what.split(".")[1]
        return people.filter(n => !n.t).map(n => [name(n), n.up.map(u => name(people.find(p => p.id === u)))])"""
    assert js(ways, run) == [["look", []]] * 3 + [["patch", ["look"] * 3], ["review", ["patch"]], ["revise", ["review"]], ["release", ["revise"]]]
    squads = []
    for _ in range(2):
        there = run.scope(run.thing("Board"))
        squads.append([run.add("Member.look", scope=there, state="working", about="") for _ in range(2)])
    own = [*(["patch", s] for s in squads), *[["review", ["patch"]]] * 2, *[["revise", ["review"]]] * 2, ["release", ["revise"] * 2]]
    assert js(ways, run) == own  # two squads, two ways
    patch = run.add("Writer.patch", after=squads[0])
    review = run.add("Judge.review", after=[patch], state="working")
    assert js(ways, run) == [["patch", squads[1]], ["review", ["patch"]], ["revise", [review]], ["revise", ["review"]], ["release", ["revise"] * 2]]
    run.all["tasks"][review[1:]] |= {"state": "done", "ended": 1.0}  # a while ago: nothing had to be revised
    assert js(ways, run) == [["patch", squads[1]], ["review", ["patch"]], ["revise", ["review"]], ["release", [review, "revise"]]]
    end = run.add("Lead.release", after=[review], state="working")
    assert end and js(ways, run) == []  # the program is further already


@needs_node
def test_a_rule_stands_over_those_for_whom_it_holds():
    run = Run(rules=[["Be kind.", False], ["Name your source.", True]])
    board = run.thing()
    inside = run.scope(board, rules=[1])
    for n in range(6):
        run.add(rules=[0], scope=inside if n < 2 else "")
    assert js("const {page} = draw(1000, 700); return [page.rules, page.kids.filter(k => k.sort === 'room').map(r => r.rules)]", run) == [[0], [[1]]]


@needs_node
def test_what_is_in_a_shared_object():
    run = Run()
    run.add(who="a", about="lemma one"), run.add(who="b", about="lemma two")
    library = run.thing("Library", [("base", "done", "", []), ("lemma", "done", "a", ["base"]), ("goal", "working", "b", ["lemma", "base"])])
    jobs = run.thing("Jobs", [("lemma one", "done", "a", []), ("lemma two", "working", "b", [])])
    notes = run.thing("Board", [("Mind the gap", "", "a", [])])
    seen = js("""return Object.fromEntries([...draw(1000, 700).inside].map(([id, list]) =>
        [id, [list.map(n => [n.key, n.sign, [...n.rel.keys()].map(u => u.key)]), !!list.twice]]))""", run)
    assert seen[library] == [[["base", "done", []], ["lemma", "done", ["base"]], ["goal", "working", ["lemma", "base"]]], False]
    assert seen[jobs][1]  # these are the tasks that one sees already
    assert seen[notes] == [[["Mind the gap", "plain", []]], False]
    assert js("return order(draw(1000, 700).inside.get(id)).map(n => n.ups.map(u => u.key))", run, id=library) == [[], ["base"], ["lemma"]]  # the long way says it


@needs_node
def test_all_that_somebody_has_to_do_with_lights_up():
    run = Run()
    a = run.add()
    b, c = run.add(after=[a]), run.add(after=[a])
    d = run.add(after=[b])
    e = run.add(after=[c], who="worker-2")  # b once more, elsewhere
    lit = """const spots = new Map(draw(1000, 700).marks.map(n => [n.id, n])), f = family(spots.get(id), spots); return [...f.lit].map(n => n.id).sort()"""
    assert js(lit, run, id=b) == [a, b, d, e] and js(lit, run, id=a) == [a, b, c, d, e] and js(lit, run, id=d) == [a, b, d]


@needs_node
def test_every_line_is_level_or_upright():
    for seed in range(4):
        for _, _, points, _ in Picture(anything(seed)).ways:
            assert all(a[0] == b[0] or a[1] == b[1] for a, b in pairwise(points)), points


@needs_node
def test_what_is_done_in_each_row_is_written_in_one_column_at_the_left():
    run = Run()
    plan = run.add("Planner.plan", about="")
    done = [run.add("Worker.build_part", after=[plan]) for _ in range(3)]
    run.add("Judge.choose", after=done, about="")
    p = Picture(run)
    assert [h[0] for h in p.heads] == ["build part"]  # who is alone and about nothing of his own says himself what he does
    assert js("return draw(1000, 700).people.map(n => n.text)", run) == ["plan", "Job 2", "Job 3", "Job 4", "choose"]
    for n in range(3):
        run.add("Judge.compare", after=[done[n]])
    heads = Picture(run).heads
    assert [h[0] for h in heads] == ["build part", "compare"] or {h[1] for h in heads} == {heads[0][1]}
    assert max(h[1] for h in heads) < min(x for x, _ in p.at.values())


@needs_node
def test_who_has_ended_a_run_that_failed_can_be_found():
    run = Run("failed", last=["3"])
    lead = run.add("Author.prove", state="gaveup")
    run.add("Author.prove", after=[lead])
    run.add("Author.prove", after=[lead], state="paused")  # its task is open again for the next run
    assert js("return draw(1000, 700).people.map(n => [n.sign, n.made])", run) == [["gaveup", False], ["done", False], ["gaveup", False]]


@needs_node
def test_a_note_says_who_wrote_it():
    run = Run()
    run.add(who="expert-1", about="what it costs"), run.add(who="expert-2", about="who pays"), run.add(who="expert-3", about="a subject that is much longer than a name")
    board = run.thing("Board", [("Who begins?", "", "expert-1", []), ("I do.", "", "expert-2", []), ("by nobody", "", "", [])])
    assert js("return draw(1000, 700).inside.get(id).map(n => n.by)", run, id=board) == ["what it costs", "who pays", ""]  # by the name one sees in the graph
    other = run.thing("Other", [("Who begins?", "", "expert-1", []), ("I do.", "", "expert-3", [])])
    assert js("return draw(1000, 700).inside.get(id).map(n => n.by)", run, id=other) == ["expert-1", "expert-3"]  # all of them in the same way
    library = run.thing("Library", [("lemma", "done", "expert-1", [])])
    assert js("return draw(1000, 700).inside.get(id).map(n => n.by)", run, id=library) == [""]  # there it is the one who has proved it: see the card


@needs_node
def test_those_who_talk_have_one_bracket():
    run = Run()
    ids = [run.add() for _ in range(4)]
    names = [f"worker-{n}" for n in range(1, 4)]
    told = [[n, "told", a, b, "Hello."] for n, (a, b) in enumerate((a, b) for a in names for b in names if a != b)]
    groups = js("""const spots = new Map(draw(1400, 700).marks.map(n => [n.id, Object.assign(n, {X: n.x, Y: n.y})])), past = nothing()
        remember(past, told)
        const seat = name => [...spots.values()].find(n => n.who === name)
        return chats(talks(past, seat, 0)).map(c => [c.list.map(n => n.id), c.next])""", run, told=told)
    assert groups == [[ids[:3], False]]  # three pairs, and one has not talked


# the list

def column(run, how="{}"):
    return js(f"return column(all, points(all), {NOW}, {how})", run)


@needs_node
def test_the_list_begins_with_who_needs_you():
    run = Run()
    a = run.add(result='"First line.\\nSecond line."', ended=31)
    b = run.add(state="gaveup", result='"no wood"')
    c = run.add(state="working", told=NOW - 90.0, last=NOW - 20.0, doing="shell pytest -q")
    d = run.add(state="working", told=NOW - 900.0, last=NOW - 400.0, doing="read a.py")
    e = run.add(state="asking", note="Red\nor blue?")
    f = run.add(state="waiting", who="lead")
    g = run.add(state="queued", told=0, starter="lead", who="helper")
    run.add(state="trouble", note="429")
    i = run.add(result="[]")
    rows = column(run)
    assert [r["group"] for r in rows if r["what"] == "group"] == ["you", "trouble", "working", "waiting", "queued", "gaveup", "done"]
    at = {r["id"]: r for r in rows}
    assert at[e]["says"] == "Red\nor blue?" and at[b]["says"] == "no wood" and at[a]["says"] == "First line." and at[i]["says"] == "nothing"
    assert at[f]["says"] == "waits for helper" and at[a]["age"] == "took 30s" and at[g]["who"] == "helper"
    assert [r["id"] for r in rows if r.get("sign") == "working"] == [d, c]  # the longest silence first
    assert (at[d]["age"], at[d]["old"], at[c]["age"], at[c]["old"]) == ("silent 6m", True, "1m", False)


@needs_node
def test_a_long_group_is_cut_and_opens():
    run = Run()
    for _ in range(120):
        run.add("Auditor.look", state="working", last=float(NOW), told=NOW - 5.0)
    rows = column(run)
    assert rows[0]["count"] == 120 and len(rows) == 1 + 40 + 1 and rows[-1]["text"] == "… 80 more"
    assert len(column(run, '{open: new Set(["working"])}')) == 1 + 120 + 1
    assert [r["id"] for r in column(run, '{find: "auditor-77"}')] == ["#working", "#77"]
    assert [r["what"] for r in column(run, '{find: "nobody"}')] == ["none"] and column(run, '{only: "done"}') == []


@needs_node
def test_news_change_only_what_they_name():
    run = Run()
    run.add(about="one"), run.add(about="two")
    first = run.all
    after = js("""const known = {...Object.fromEntries(PARTS.map(p => [p, new Map()]))}
        return all.map(([news, fresh]) => { apply(known, news, fresh); return [known.run.state, [...known.tasks].map(([id, t]) => [id, t.about])] })""",
               all=[[first, True], [{"run": {"state": "done"}, "tasks": {"2": None}}, False], [{"tasks": {"3": {"about": "three"}}}, False], [first, True]])
    assert after == [["running", [["1", "one"], ["2", "two"]]], ["done", [["1", "one"]]], ["done", [["1", "one"], ["3", "three"]]],
                     ["running", [["1", "one"], ["2", "two"]]]]


# words

@needs_node
def test_what_is_called_how():
    texts = ['{"file": "/a/b.py", "line": 3, "what": "A [bad] line."}', "[urgent] fix a[0]", '["Red", "blue"]', ""]
    assert js("return texts.map(titled)", texts=texts) == ["A [bad] line.", "[urgent] fix a[0]", "Red, blue", ""]
    given = [{"dir": "/tmp/a", "goal": "Mend it."}, {"dir": "/tmp/a", "goal": "修好它"}, {"n": 3, "word": ""}, {"files": ["a", "b"]}]
    assert js("return given.map(g => asked({asked: g, folder: 'x'}))", given=given) == ["Mend it.", "修好它", "x", "x"]
    run = Run(asked={"goal": "Build a boat."})
    run.add("Builder.saw_wood", about="Build a boat."), run.add(about="the mast"), run.add(who="worker-2", about="", knows="2", scope=run.scope(run.thing()))
    assert js("return points(all).map(n => [n.title, n.about])", run) == [["saw wood", ""], ["the mast", "the mast"], ["the mast", "the mast"]]


@needs_node
def test_a_text_that_was_cut_reads_well():
    whole = json.dumps({"summary": "All is well.\nThen no.", "files": [{"$file": "a" * 64, "name": "report.md"}], "n": 3})
    said = js("return [...whole].map((_, i) => brief(whole.slice(0, i + 1)))", whole=whole)  # the feed may cut anywhere
    assert said[-1] == "summary: All is well.\nThen no. files: report.md, n: 3" and not [x for x in said if re.search(r'[{}"\[\]]|\$f', x)]
    texts = ['"It is', '"a\\', '"a\\u00', "null", '"x\\ny"', "true"]
    assert js("return texts.map(brief)", texts=texts) == ["It is", "a", "a", "", "x\ny", "true"]
    texts = ["\n\n# A head\nmore", "- point", "", "`a.py` is **good**, 2 ** 3 ** 4"]
    assert js("return texts.map(first)", texts=texts) == ["A head", "point", "", "a.py is good, 2 ** 3 ** 4"]
    assert js("return texts.map(step)", texts=['{"cmd": "ls -l"}\n-> a\nb', '{"a": 1, "b": 2}', "[1]", "no json\n-> x"]) == [
        {"given": "ls -l", "answer": "a\nb"}, {"given": {"a": 1, "b": 2}, "answer": ""}, {"given": [1], "answer": ""}, {"given": "no json\n-> x", "answer": ""}]


@needs_node
@pytest.mark.parametrize(("value", "said"), [
    ({"path": "C:\\new\\table.txt"}, "path: C:\\new\\table.txt"), ({"code": 'x = a[0]; d = {"k": 1}'}, 'code: x = a[0]; d = {"k": 1}'),
    ([{"file": "a.py", "what": "It fails."}, {"file": "b.py", "what": "(items=[])"}], "file: a.py, what: It fails.\nfile: b.py, what: (items=[])"),
    (["one", ["two", None]], "one\ntwo, null"), ([], ""), ({"a": [], "b": 1.5}, "a: –, b: 1.5"), ({"$file": "b" * 64, "name": 'a "b".md'}, 'a "b".md')])
def test_the_words_of_an_agent_stay_as_they_are(value, said):
    assert js("return brief(text)", text=json.dumps(value)) == said


@needs_node
def test_small_words():
    assert js("return [5, 65, 3661, 90000].map(span)") == ["5s", "1m", "1h01m", "1d"]
    assert js("return [999, 1234, 56789, 2000000].map(short)") == ["999", "1.2k", "57k", "2.0M"]
    assert js("return gist({by: 'a', tries: [{proof: 'by simp'}], statement: 'n < n + 1'})") == "n < n + 1"


# the past

@needs_node
def test_any_moment_of_the_past_can_be_seen_again():
    rows = [[0, "anew"], [1, "begins", ""], [1, "asked", "a"], [2, "state", "a", "working"], [3, "does", "a", "read  x.py"], [5, "done", "a"],
            [5, "asked", "b"], [6, "state", "a", "idle"], [6, "state", "b", "working"], [7, "told", "b", "a", "Mind the gap."], [8, "spent", "a", 30],  # killed
            [50, "begins", ""], [51, "state", "b", "working"], [55, "refused", "b", "Be kind."], [60, "gaveup", "b"], [61, "state", "b", "idle"], [62, "ends", ""]]
    run = Run("done")
    run.add(who="a", made=1, told=2, ended=5), run.add(who="b", made=5, told=6, ended=60, state="gaveup")
    was, past, time, busy = js("""const past = nothing(), list = points(all)
        for (const r of rows) remember(past, [r])  // it comes in pieces
        const ran = clockwork(past), {told, used} = past, refused = past.of.get("b").refused
        return [Object.fromEntries([.5, 1, 3.5, 5.5, 9, 52, 99].map(t => [t, list.map(n => stood(n, past, t))])), {ran: past.ran, told, used, refused},
          [[0, 8, 20, 50, 62].map(ran), [0, 7, 12].map(s => moment(past, s, 62))], pulse(past, ran, 62, 19)]""", run, rows=rows)
    assert was == {"0.5": ["", ""], "1": ["queued", ""], "3.5": ["working", ""], "5.5": ["done", "queued"], "9": ["done", "paused"],
                   "52": ["done", "working"], "99": ["done", "gaveup"]}
    assert past == {"ran": [[1, 8], [50, 62]], "told": [[7, "a", "b"]], "used": [], "refused": [[55, "Be kind."]]}
    assert time == [[0, 7, 7, 7, 19], [1, 8, 55]]  # between two runs of it there is no time
    assert [round(x, 1) for x in busy] == [0, 1, 1, 1, 0, 1, 1, 0, *[1] * 9, 0, 0]


# the card

@needs_node
def test_the_card_never_covers_what_it_is_about():
    covered = js("""const view = {w: 1060, h: 810}, card = {w: 440, h: 230}, bad = []
        for (let x = 0; x <= 1040; x += 40) for (let y = 0; y <= 780; y += 30) {
          const a = beside({x, y, w: 200, h: 52}, card, view)
          const covers = a.x < x + 200 && x < a.x + card.w && a.y < y + 52 && y < a.y + card.h
          if (covers || a.x < 0 || a.y < 0 || a.x + card.w > view.w || a.y + card.h > view.h) bad.push([x, y, a]) }
        return bad""")
    assert covered == []
