"What the web page calculates before it draws: the column, the rows, the places. Run with node, without a browser."
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import teem.web
from teem.look import STATES, Seen

HTML = Path(teem.web.__file__).with_name("index.html").read_text()
PLAN = re.search(r'<script id="plan">(.*?)</script>', HTML, re.DOTALL)[1]
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="there is no node")
NOW = 10_000


def js(code: str, **given):
    "What `code` returns, with the functions of the page and `given` at hand."
    values = "".join(f"const {k} = {json.dumps(v)};\n" for k, v in given.items())
    r = subprocess.run(["node", "-"], input=f"{PLAN}\nconst answer = (() => {{ {values}{code} }})()\nconsole.log(JSON.stringify(answer))",
                       capture_output=True, text=True, timeout=30, check=False)
    assert not r.returncode, r.stderr
    return json.loads(r.stdout)


class Run:
    "Agents as the feed gives them, one second between two of them."

    def __init__(self):
        self.agents = []

    def add(self, kind, state="done", starter="", sources=(), **more):
        name = f"{kind.lower()}-{1 + sum(a['kind'] == kind for a in self.agents)}"
        at = float(len(self.agents))
        given = {"name": name, "kind": kind, "state": state, "note": "", "task": kind + ".go", "given": f"Job of {name}", "result": '"It works."',
                 "doing": "", "since": at, "last": at, "began": at, "told": at, "took": 10.0, "ended": at + 10, "tokens": 0, "cost": 0,
                 "starter": starter, "sources": list(sources)} | more
        assert given.keys() == set(Seen.__dataclass_fields__)
        self.agents.append(given | {"title": given["given"]})
        return name


def column(run, state="running", people=None, how="{}", **more):
    people = run.agents if people is None else people
    return js(f"return column(run, new Map(agents.map(a => [a.name, a])), {NOW}, {how})", run={"state": state, **more}, agents=people)


def test_the_page_is_one_file_and_writes_only_text():
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "src=", "@import", "url(http"):
        assert bad not in HTML, bad
    assert set(re.findall(r"https?://[\w./]+", HTML)) == {"http://www.w3.org/2000/svg"}
    assert max(len(line) for line in HTML.splitlines()) <= 160


@needs_node
def test_everything_is_said_in_both_languages():
    for key, words in js("return Object.fromEntries(Object.entries(WORDS).map(([k, w]) => [k, w.map(x => typeof x)]))").items():
        assert len(words) == 2 and words[0] == words[1], key
    said = set(re.findall(r'\bsay\("(\w+)"', HTML)) | set(re.findall(r'data-say="(\w+)"', HTML))
    states = set(STATES)
    kinds = {"t_told", "t_text", "t_human", "t_asks", "t_waits", "t_refused", "t_failed", "t_retry", "t_trouble", "t_error", "t_done", "t_gaveup",
             "t_does", "t_tool", "t_shortened"}
    over = {"over_" + s for s in ("done", "failed", "stopped", "killed")}
    assert not (said | states | kinds | over) - {"t_"} - set(js("return Object.keys(WORDS)"))


@needs_node
def test_the_column_begins_with_who_needs_you():
    run = Run()
    run.add("Reader", "done", result='"First line.\\nSecond line."', took=30.0)
    run.add("Coder", "gaveup", result='"no wood"')
    run.add("Coder", "working", told=NOW - 90.0, last=NOW - 20.0, doing="shell pytest -q")
    run.add("Coder", "working", last=NOW - 400.0, doing="read a.py")
    run.add("Coder", "asking", note="Red\nor blue?")
    run.add("Lead", "waiting")
    run.add("Coder", "queued", starter="lead-1")
    run.add("Coder", "trouble", note="429")
    run.add("Coder", "dropped")
    run.add("Coder", result="[]")
    rows = column(run)
    assert [r["group"] for r in rows if r["what"] == "group"] == ["you", "trouble", "working", "waiting", "queued", "gaveup", "dropped", "done"]
    at = {r["id"]: r for r in rows}
    assert at["coder-4"]["says"] == "Red\nor blue?" and at["coder-1"]["says"] == "no wood" and at["reader-1"]["says"] == "First line."
    assert at["lead-1"]["says"] == "waits for coder-5" and at["coder-8"]["says"] == "nothing"
    assert at["reader-1"]["age"] == "took 30s" and at["coder-7"]["age"] == ""
    assert [r["id"] for r in rows if r.get("sign") == "working"] == ["coder-3", "coder-2"]  # the longest silence first
    assert (at["coder-3"]["age"], at["coder-3"]["old"], at["coder-2"]["age"], at["coder-2"]["old"]) == ("silent 6m", True, "1m", False)


@needs_node
def test_a_long_group_is_cut_and_opens():
    run = Run()
    for _ in range(120):
        run.add("Auditor", "working", last=float(NOW))
    rows = column(run)
    assert rows[0]["count"] == 120 and len(rows) == 1 + 8 + 1 and rows[-1]["text"] == "… 112 more"
    assert len(column(run, how='{open: new Set(["working"])}')) == 1 + 120 + 1
    assert [r["id"] for r in column(run, how='{find: "auditor-77"}')] == ["#working", "auditor-77"]
    assert [r["what"] for r in column(run, how='{find: "nobody"}')] == ["none"]
    assert len(column(run, how='{find: "it works"}')) == 1 + 8 + 1  # what they delivered is found as well


@needs_node
def test_when_it_is_over_the_result_comes_first():
    run = Run()
    run.add("Coder")
    assert column(run, "done", result={"n": 1})[0] == {"id": "#over", "what": "over", "state": "done", "value": {"n": 1}}
    assert column(run, "failed", error="ValueError: no")[0]["error"] == "ValueError: no"
    assert column(run, "killed", error="")[0]["state"] == "killed"
    assert [r["what"] for r in column(run, "stopped", people=[], error="")] == ["over"]
    run.add("Coder", "paused")
    assert [r["age"] for r in column(run, "killed", error="", ended=500) if r["what"] == "agent"] == ["", "took 10s"]  # no clock goes on


def rows(run):
    row, before = js("""const r = rows(agents)
        return [Object.fromEntries(r.row), Object.fromEntries([...r.before].map(([k, v]) => [k, Object.fromEntries(v)]))]""", agents=run.agents)
    return row, {k: v for k, v in before.items() if v}


@needs_node
def test_who_uses_a_result_stands_below_those_started_for_it():
    run = Run()
    lead = run.add("Lead")
    coder = run.add("Coder", starter=lead)
    helper = run.add("Helper", starter=coder)
    judge = run.add("Judge", sources=[coder])
    late = run.add("Writer", starter=lead, sources=[judge, "nobody-1"])
    row, before = rows(run)
    assert row == {lead: 0, coder: 1, helper: 2, judge: 3, late: 4}
    assert before == {coder: {lead: "sent"}, helper: {coder: "sent"}, judge: {coder: "gave"}, late: {lead: "sent", judge: "gave"}}


@needs_node
def test_what_was_made_later_can_be_used_by_somebody_who_was_there_before():
    run = Run()
    coder = run.add("Coder", sources=["planner-1"])  # he has looked at the code, then somebody made a plan, then he built it
    planner = run.add("Planner")
    assert rows(run) == ({planner: 0, coder: 1}, {coder: {planner: "gave"}})
    run = Run()
    writer, judge = run.add("Writer", sources=["judge-1"]), run.add("Judge", sources=["writer-1"])  # there and back: the first way is drawn
    assert rows(run) == ({writer: 0, judge: 1}, {judge: {writer: "gave"}})


def big():
    "A list, many who read it, some who check, one who writes."
    run = Run()
    first = run.add("Lister")
    read = [run.add("Reader", sources=[first]) for _ in range(150)]
    check = [run.add("Checker", sources=[read[i * 5]]) for i in range(30)]
    edit = [run.add("Editor", sources=check[i::7]) for i in range(7)]
    run.add("Writer", sources=edit)
    return run


@needs_node
@pytest.mark.parametrize("size", [(1000, 740), (1480, 960), (330, 700)])
def test_nothing_lies_on_something_else(size):
    boxes = js("return plan(agents, ...size).boxes.map(b => [b.x - b.left, b.y, b.x + b.right, b.y + b.tall, b.names.length])", agents=big().agents, size=size)
    assert sorted(b[4] for b in boxes) == [1] * 9 + [30, 150]  # more than nine of a kind are one field
    for i, a in enumerate(boxes):
        assert a[0] >= -1 and a[2] <= size[0] + 1
        for b in boxes[:i]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)


@needs_node
def test_everybody_of_a_row_stands_in_one_line():
    run = Run()
    readers = [run.add("Reader") for _ in range(12)] + [run.add("Lister"), run.add("Judge")]
    for i in range(8):
        run.add("Editor", sources=readers[i:i + 2])
    boxes = js("return plan(agents, 1000, 740).boxes.map(b => [b.row, b.y])", agents=run.agents)
    assert len(boxes) == 1 + 2 + 8 and len({y for _, y in boxes}) == 2


@needs_node
def test_nobody_moves_when_a_state_changes():
    run = big()
    where = "return [...plan(agents, 1000, 740).spots].map(([n, s]) => [n, s.x, s.y])"
    was = js(where, agents=run.agents)
    for i, a in enumerate(run.agents):
        a |= {"state": ("working", "asking", "gaveup", "queued")[i % 4], "note": "else", "last": 77.0, "tokens": i}
    assert js(where, agents=run.agents[::-1]) == was


@needs_node
def test_the_way_of_one_agent():
    lit, wires = js("const t = trace(plan(agents, 1000, 740), 'checker-3'); return [[...t.lit], t.wires.map(w => w.id)]", agents=big().agents)
    assert set(lit) == {"lister-1", "reader-11", "checker-3", "editor-3", "writer-1"}
    assert set(wires) == {"lister-1>reader-11", "reader-11>checker-3", "checker-3>editor-3", "editor-3>writer-1"}
    assert js("return [...trace(plan(agents, 1000, 740), 'nobody').lit]", agents=big().agents) == []


@needs_node
def test_the_card_never_covers_what_it_is_about():
    covered = js("""const view = {w: 1060, h: 810}, card = {w: 440, h: 230}, bad = []
        for (let x = 0; x <= 1040; x += 40) for (let y = 0; y <= 780; y += 30) {
          const a = beside({x, y, w: 200, h: 52}, card, view)
          const covers = a.x < x + 200 && x < a.x + card.w && a.y < y + 52 && y < a.y + card.h
          if (covers || a.x < 0 || a.y < 0 || a.x + card.w > view.w || a.y + card.h > view.h) bad.push([x, y, a]) }
        return bad""")
    assert covered == []


@needs_node
def test_news_and_titles():
    run = Run()
    for kind in ("Finder", "Finder", "Writer"):
        run.add(kind, given="goal")
    for given in ('{"file": "/a/b.py", "line": 3, "what": "A [bad] line."}', "[urgent] fix a[0]", '["Red", "blue"]', ""):
        run.add("Judge", given=given)
    first = {a["name"]: a for a in run.agents} | {"": {"state": "running"}}
    then = {"": {"state": "running"}, "finder-2": None, "judge-4": None}
    one, two, three = js("""const people = new Map()
        return all.map(([news, fresh]) => { apply(people, news, fresh); return Object.fromEntries([...people].map(([k, a]) => [k, a.title])) })""",
                         all=[[first, True], [then, False], [{"judge-1": first["judge-1"]}, True]])
    assert one == {"finder-1": "goal", "finder-2": "goal", "writer-1": "goal", "judge-1": "A [bad] line.", "judge-2": "[urgent] fix a[0]",
                   "judge-3": "Red, blue", "judge-4": "Judge.go"}
    assert two == {k: v for k, v in one.items() if k not in ("finder-2", "judge-4")} | {"finder-1": "goal"}  # nobody else is called so any more
    assert three == {"judge-1": "A [bad] line."}
    given = [{"dir": "/tmp/a", "goal": "Mend it."}, {"dir": "/tmp/a", "goal": "修好它"}, {"n": 3, "word": ""}, {}]
    assert js("return given.map(g => asked({asked: g, folder: 'x'}))", given=given) == ["Mend it.", "修好它", "n: 3", "x"]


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
