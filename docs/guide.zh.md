# 手册

怎么写自己的程序，从 [README](../README.zh.md) 里那个程序往下讲。用到的名字除了 Python 自带的，都从 `teem` 导入。[English](guide.md)

[智能体](#智能体) · [流程](#流程) · [停下、接着跑、改程序](#停下接着跑改程序) · [共用对象](#共用对象) · [问正在干活的智能体](#问正在干活的智能体) · [带队的智能体](#带队的智能体) · [能检查的规矩](#能检查的规矩) · [文件](#文件) · [智能体能做什么](#智能体能做什么) · [查看和对话](#查看和对话) · [常见的写法](#常见的写法) · [边界](#边界)

## 智能体

一个类是一种智能体，里面每个 `@task` 是能交给它的一件事：

```python
class Writer(Agent):
    """你写短文，读者没有背景知识。"""    # 它是谁

    model = "provider/model"            # 设置，见下表
    principles = ["不用行话。"]

    @task
    async def draft(self, topic: str) -> str:
        """写一页关于 topic 的短文。"""

    @task
    async def revise(self, problems: list[str]) -> str:
        """修改你的短文，解决这些问题。"""
```

你告诉它的就是这些文字和参数的值，别的它都不知道。没有东西可交的时候该交什么，要写在任务里，不然有的智能体会直接放弃。

一个实例就是一个智能体，有自己的会话：

```python
writer = Writer()
text = await writer.draft("潮汐")
text = await writer.revise(["太长了"])          # 它记得刚才的初稿
other = Writer(knows=writer)                    # 另一个智能体，一开始就知道 writer 知道的一切
```

它在 `.teem/<运行>/agents/<名字>` 里工作，这个目录一开始是空的。交给它的 [`File`](#文件) 会复制进去；给它绝对路径，它动的就是原文件。要改 git 仓库，用 [repo.py](../examples/repo.py)。

参数和结果可以是文字、数字、`bool`、`None`、`Literal`、列表、字典、dataclass、Pydantic 模型和 `File`。结果的类型不对，会退回去让它改。写 `-> None`，你只知道它说做完了。

| 设置 | 含义 |
|---|---|
| `model` | `"provider/model"` 或 `"provider/model#variant"` |
| `tools` | 能用 OpenCode 的哪些工具。不写就是[全部](#智能体能做什么) |
| `skills` | 带 `SKILL.md` 的目录。你 OpenCode 里已有的照样能用 |
| `principles` | [规矩](#能检查的规矩) |
| `uses` | 用到的[共用对象](#共用对象)，写它们的类 |
| `folder` | 一个名字。名字相同的智能体共用一个工作目录 |
| `harness` | `OpenCode(config={...})`，叠加在你自己的设置上。一次运行里大家共用一个，所以写在共同的父类上 |

`Writer(model="...")` 只改这一个智能体的设置。`skills`、`principles`、`uses` 会和类里、父类里的加在一起。

`Writer(role="你负责核对日期。")` 写明这一个是谁，加在类的 docstring 后面。以后交给它的每件事，它都记得自己的角色。

智能体和你的 `opencode.json` 都没写 `model` 的话，OpenCode 会自己挑一个，可能是它自家服务器上的免费模型，智能体读到的内容也就发到那里去了。

智能体做不了、不出声了，或者模型拒绝了请求，流程就会收到 `GaveUp`：

```python
try:
    text = await Writer().draft("潮汐")
except GaveUp as e:
    text = await Writer(model="provider/larger-model").draft(f"潮汐。之前有人放弃了，原因是：{e.reason}")
```

## 流程

流程是一个 async 函数，asyncio 的一切都能用。`run(main(...), at_once=32)` 限定同时有几个智能体在工作。`gather` 就是 asyncio 的那个，只是有一个出错，其他的也停下。想让其他的继续，就像第一个程序那样，在每条分支里接住 `GaveUp`。

每次启动，流程都从第一行重新跑，智能体以前交过的结果直接拿来用。下次可能不一样的（时间、随机数、网络、人的回答），或者只该做一次的（发邮件、等一段时间），放进带 `@tool` 的函数。它只执行一次，下次运行拿到同样的答案：

```python
@tool
def changed(since: str) -> list[str]:
    """从这个提交以来改过的文件。"""
    return subprocess.run(["git", "diff", "--name-only", since], capture_output=True, text=True, check=True).stdout.split()
```

`def` 执行的时候，别的都停着等它；费时间的写成 `async def`。在 notebook 里写 `await asyncio.to_thread(run, main(...))`。

## 停下、接着跑、改程序

按了 Ctrl-C、关了终端或者崩溃以后，同一条命令再跑一次就接着做：做完的不再做，做到一半的接着原来的会话做。全部做完的，直接给出原来的结果；流程里新加了什么，就去做什么。

```bash
nohup python program.py 潮汐 > tides.txt &       # 跑一夜
```

所有记录都在 `.teem/<程序名>-<流程名>-<参数的哈希>/` 里。这三样有一样变了就从头开始，`src/*.py` 里多一个文件也算。自己给目录起个名字，就只做新增的部分：`run(main(...), folder=".teem/tides")`。

| 改了什么 | 重做什么 |
|---|---|
| 任务的名字、所在类的名字、文字、类型、输入，单个实例的设置，`scope` 里不带检查的规矩 | 这个任务，和用到它结果的 |
| `File` 的内容 | 同上。只给路径的话，改了也没人知道 |
| 类的模型、文字、工具、规矩 | 什么都不重做 |
| 检查函数 | 通不过的旧结果，由原来的智能体改 |
| `@tool` 函数 | 这个函数。它调用的代码改了，或者对象的方法改了，不会被发现 |

重做由新的智能体来做，旧的那个在这个任务之前知道什么，它就知道什么。用过共用对象的话，后面凡是用共用对象的也都重做，因为它们可能看过旧的那个留下的东西；共用目录也一样。旧的那个在对象里留下的东西还在。换一段文字（按位置传），就是一个新的对象：`Glossary("法语，第二次")`。

`GaveUp` 或 `@tool` 的错误，让程序停下的那种下次会再试，流程自己接住的就不再变。

模型出错会一直重试，直到它恢复。模型名不对、没有密钥、登录过期，运行就会结束。打开一次 OpenCode，登录就续上了。

## 共用对象

几个智能体可以共用一个普通的 Python 对象：带 `@tool` 的方法是它们的工具，属性从一次运行留到下一次。

```python
class Glossary(Shared):
    """人名和术语怎么译。翻译之前先来查，没有的就补上。"""

    def __init__(self, language: str):
        self.language, self.words = language, {}

    @tool
    def add(self, word: str, translation: str):
        """替大家定下 word 的译法。"""
        if word in self.words:
            raise ValueError(f"已经定了：{self.words[word]}")        # 智能体会读到这句话
        self.words[word] = f"{translation} ({caller()})"

    @tool
    def read(self) -> dict[str, str]:
        """目前所有的译法，以及是谁定的。"""
        return self.words


class Translator(Agent):
    uses = [Glossary]

    @task
    async def translate(self, chapter: str, language: str) -> str:
        """翻译这一章。"""
```

`scope` 说明里面的智能体用的是哪个对象，也可以给里面所有人定规矩，在里面派出来的也算：

```python
with scope(glossary := Glossary("法语"), principles=["句子要短。"]):
    chapters = await gather(*(Translator().translate(c, "法语") for c in ("那艘双桅船沉了。", "潜水员找到了那艘双桅船。")))
    words = glossary.read()
```

在工具和检查函数里，`caller()` 是智能体的名字，`caller().folder` 是它的工作目录，`caller().inputs` 是它这次任务的输入。`tell(agent, "...")` 对一个智能体说话，写名字也行，它在下一步就会听到，正在等待的会被叫醒。

在流程里也只用 `@tool` 方法，答案会被记住。属性下次运行时可能就不一样了；在流程里改属性，每次启动都会再改一遍。

`__init__` 每次启动都会执行，所以随机数和时间要从 `@tool` 函数里拿，再作为参数传进去：`Game(secret())`。名字以 `_` 开头的属性不保存。

`joined(who)` 在有人开始任务时执行，返回的文字会告诉它；`left(who)` 在这个任务结束时执行。不想把工具全给智能体，就定义 `tools(self)`，返回能给的那几个，例子见 [hunt.py](../examples/hunt.py)。

[网页](#查看和对话)上默认显示对象里最长的那个列表。想显示别的，就定义 `shown(self)`，返回一个列表，或者一个每项各有名字的字典。每一项里的 `state`、智能体的名字、别的项的名字，网页都认得。

## 问正在干活的智能体

用 `tell` 说话，对方走到下一步才会听到。想马上得到回答，就问它的副本：在工具里，`knows=` 可以接正在干活的智能体，写名字也行。

```python
class Colleagues(Shared):
    """一起工作的人。想知道别人手里的情况，先查是谁，再去问。"""

    def __init__(self):
        self.here = {}

    def joined(self, who):
        self.here[who] = who.inputs

    def left(self, who):
        self.here.pop(who, None)

    @tool
    def find(self) -> dict[str, dict]:
        """现在谁在工作，各自负责什么。"""
        return self.here

    @tool
    async def ask(self, name: str, question: str) -> str:
        """问一个同事。对方在忙，也会马上有回答。"""
        answer = await Expert(knows=name).answer(question)
        tell(name, f"{caller()} 问过你的副本：{question}\n副本回答：{answer}")
        return answer


class Expert(Agent):
    uses = [Colleagues]

    @task
    async def study(self, part: str) -> str:
        """研究这一部分。和别人有关的地方，去问他们。"""

    @task
    async def answer(self, question: str) -> str:
        """只根据你已经知道的回答，不要接着做原来的事。不知道就直说。"""
```

副本知道本人到这一刻为止的一切。本人手里的事不受影响，也不知道有人问过，所以上面用 `tell` 告诉它。每条消息都占用它的上下文，没有它需要知道的内容，就不用说。

副本和本人用同一个类，工具和系统提示就完全一样，模型服务商的缓存才用得上，不然整段对话要重新读一遍。智能体太多、要排队的时候，工具在等的副本排在最前面。

还没开始做任务的智能体没什么可问，工具会报错。在流程里，`knows=` 只接做完过任务的智能体：副本知道多少取决于问的时机，重跑时对不上。

## 带队的智能体

在工具里调用 `start()`，就能让别人去做事，派活的继续往下走。做完以后，派活的会收到结果。

```python
class Team(Shared):
    """为你做事的人。能派的都派出去，然后等着，每个结果都会告诉你。"""

    def __init__(self):
        self.people = {}

    @tool
    def hire(self, part: str) -> str:
        """找一个新人来做这一部分。返回他的名字。"""
        worker = Worker()
        start(worker.build, part)
        self.people[worker.name] = worker
        return worker.name

    @tool
    def more(self, name: str, part: str):
        """再给已经在队里的人派一件事。他记得自己做过什么。"""
        start(self.people[name].build, part)

    @tool
    def say(self, name: str, text: str) -> bool:
        """对正在做事的人说句话。返回 False：他已经做完，要到下一次派活时才听到。"""
        return tell(self.people[name], text)


class Worker(Agent):
    @task
    async def build(self, part: str) -> str:
        """做好这一部分，说明别人需要知道什么。"""


class Lead(Agent):
    uses = [Team]

    @task
    async def reach(self, goal: str) -> str:
        """把 goal 拆开，让你的队伍去做，再把结果合起来。"""


async def lead(goal: str) -> str:
    with scope(Team()):
        return await Lead().reach(goal)
```

派出去的事没做完，派活的不能交结果。`start()` 返回一个编号，交给 `stop()` 就能停掉那件事。`start()` 还可以接 `Worker.build`（每次找一个新的）、模块里的 async 函数、对象自己的 async 方法。

[hire.py](../examples/hire.py) 是一个可以直接拿走的团队。招人时必须填五项：名字、岗位、边界、目标、停止条件。岗位和边界跟着人走；下一份工作有自己的名字、目标和停止条件。图上显示的就是名字，不能重复。

对象有 `ended(job)` 方法的话，做完时执行的就是它，不再自动告诉派活的：`job.result` 或 `job.error` 是结果，`job.who` 是谁做的，`job.by` 是替谁做的。调用 `super().ended(job)` 就照常告诉。

工具可以以后再给。从下一个任务开始就有，人还是同一个，记得之前的一切：

```python
class Office(Team):
    """为你做事的人，其中有些也能自己招人。"""

    @tool
    def promote(self, name: str, part: str):
        """让他负责更大的一块。从现在起他可以自己招人。"""
        worker = self.people[name]
        worker.uses = [*worker.uses, Office]
        start(worker.build, part)
```

任务做到一半，工具不会变。要中途才放开的，一开始就给他，先让它拒绝：工具用 `caller()` 知道是谁在调用，还不允许的就抛出 `ValueError`。放开以后，用 `tell` 告诉他一声。

## 能检查的规矩

规矩是智能体始终记着的一段文字。带上检查函数，每个结果都要通过它：

```python
def tests_pass(result):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=caller().folder, capture_output=True, text=True)
    return None if p.returncode == 0 else (p.stdout + p.stderr)[-3000:]


class Coder(Agent):
    principles = ["不留 TODO。", Principle("测试全部通过。", check=tests_pass)]

    @task
    async def fix(self, file: File, bugs: list[str]) -> File:
        """交回去掉这些 bug 的文件。每个 bug 写一个测试。"""
```

返回 `None`、`True` 或空文字就是通过。返回 `False`、别的文字，或者抛出异常，结果会退回去，智能体会读到原因。退回十次，流程就会收到 `GaveUp`。检查慢一点没关系。

## 文件

类型写 `File` 的地方，智能体交的是路径，收到文件的在自己的目录里就能看到它：

```python
class Analyst(Agent):
    @task
    async def plot(self, data: File) -> File:
        """把 data 画成图。"""


picture = await Analyst().plot(File("numbers.csv"))
Path("numbers.png").write_bytes(picture.bytes())    # 还有 .text()、.name 和 .path，那里的文件只能读
```

## 智能体能做什么

OpenCode 在你机器上能做什么，它就能做什么：读写文件，用 shell，在后台跑命令，搜索网页，打开网页，自己找帮手，用你的 skill、MCP 服务、插件和指令文件。你在 OpenCode 里禁止的，这里也禁止；它本来要问你同不同意的，一律算不同意。

`tools = ["read", "grep"]` 只允许这两样。名字见 [OpenCode 的权限文档](https://opencode.ai/docs/permissions)，其中 `edit` 也管新建文件。`tools = ["*", "question"]` 让它还可以向人提问。

[共用对象](#共用对象)的工具是用代码调用的。智能体写一小段脚本（OpenCode 的 Code Mode），在里面连着调或者同时调好几个，只有脚本返回的内容才进入它的对话。工具返回的列表和 dataclass，在脚本里就是数据；`ValueError` 在脚本里是异常。所以对象只要提供小的操作，不必为每种组合各写一个工具。用 `tools` 收窄过的智能体，这些工具还是一个一个给它，除非里面写了 `"execute"`。

这些都有代价，每个智能体各付一份：OpenCode 自带的工具和你的 skill 清单，每次请求都要带上，清单长的话占大头；本地 MCP 服务也是每个智能体各开一份。程序用不到的就关掉：

```python
class Lean(Agent):
    harness = OpenCode(config={
        "permissions": [{"action": "skill", "resource": "*", "effect": "deny"}],
        "mcp": {"servers": {"browser": {"type": "local", "command": ["none"], "disabled": True}}},      # 替换掉你设置里叫 browser 的那一项
    })
```

网页搜索会发给你在 OpenCode 里选的那家，没选过就随机挑一家。在 `opencode.json` 里写 `"websearch": {"provider": "exa"}` 可以指定，写 `"websearch": false` 就是关掉。

## 查看和对话

在启动程序的那个目录里：

```bash
teem                                # 谁在做，谁在等，谁需要你
teem show worker-3                  # 它收到了什么，做了什么，交了什么
teem tell worker-3 "用 SQLite"      # 它在下一步就会听到
teem enter worker-3                 # 进入它的 OpenCode 会话，可以对话，可以打断。运行结束后也能进
teem web                            # 在浏览器里看这一切。在服务器上还会打印 ssh 命令
teem -r .teem/tides show writer-1   # 看更早的一次运行
```

被你打断的智能体会一直等着，直到你让它继续。

网页把一次运行画成一张图，图长什么样由你的程序决定：

- 圆的是任务，方的是共用对象里的一项，比如一条留言、一个排队的计算、一条定理。框是一个 `scope`，框里的智能体共用一些东西；所有人共用的，画在图的旁边或下面。
- 后做的在下面，同时做的并排。说过话的，用点线连着。
- 虚线的是程序接下来要做的。这是在第一个智能体开工之前从源代码里读出来的，遇到循环和条件就只能猜。
- 点开一个图标，能看到交给它什么、它做了什么、交回了什么；运行还没结束的话，可以从这里进入会话。拖动最下面那一条，可以回到任何时刻。

`look()` 把同样的内容交给你的代码，在流程里要放进 `@tool` 函数：`.state`、`.tokens`、`.cost`、`.result`，还有 `.agents`，每个智能体都有 `.name`、`.state`、`.doing`、`.tokens` 和 `.result` 的开头。模型服务商从缓存里读的 token 不算在内，它们常常占大头；`.cost` 里有这部分的钱，前提是 OpenCode 知道价格。

## 常见的写法

怎么一起工作，大多自己写几行就行。最简单的几种在 [README](../README.zh.md#怎么配合都可以) 里，这里再列一些：

| 想要 | 这样写，或者照这个例子 |
|---|---|
| 某一种最多同时四个 | 先建一个 `four = asyncio.Semaphore(4)`，再在每次调用外面加 `async with four:` |
| 投票 | `Counter(await gather(*(Voter().choose(question) for _ in range(5)))).most_common(1)` |
| 带着整段对话转交给别人 | `await Billing(knows=desk).solve()` |
| 共用资料、团队 Wiki | 一个共用对象，`joined` 返回那个目录的绝对路径，大家直接读写里面的文件 |
| 下一个任务换更强的模型 | `worker.model = "provider/larger-model"` |
| 写、审、改 | [review.py](../examples/review.py) |
| 上网查资料，每条说法都核对 | [report.py](../examples/report.py) |
| 从几个方向找，直到找不出新的 | [search.py](../examples/search.py) |
| 限时比谁的得分高 | [pool.py](../examples/pool.py) |
| 一个人带队，一起写一个仓库 | [team.py](../examples/team.py) |
| 带队的自己写流程 | [script.py](../examples/script.py) |
| 一边做一边变长的队列，加上很久的计算 | [hunt.py](../examples/hunt.py) |
| 讨论到一致为止 | [board.py](../examples/board.py) |
| 由人来定 | [ask.py](../examples/ask.py) |

例子不随包安装，挑最接近的一个复制出来改。`hire.py`、`repo.py`、`compute.py`、`board.py` 是可以直接拿走的共用对象，`team.py` 要用前两个，`hunt.py` 要用后两个。

谁先做成用谁的，其他的停下：

```python
async def first(*work):
    tasks = [asyncio.ensure_future(w) for w in work]
    try:
        for t in asyncio.as_completed(tasks):
            with suppress(GaveUp):
                return await t
    finally:
        for t in tasks:
            t.cancel()

text = await first(Writer().draft("潮汐"), Writer(model="provider/other").draft("潮汐"))
```

到了半小时，或者用掉两百万个 token，有多少算多少：

```python
@tool
async def over(minutes: float, tokens: int):
    """等到其中一样用完。"""
    for _ in range(int(minutes * 12)):
        if look().tokens < tokens:
            await asyncio.sleep(5)

work = [asyncio.ensure_future(Worker().build(part)) for part in ("屋顶", "门")]
asyncio.ensure_future(over(30, 2_000_000)).add_done_callback(lambda _: [w.cancel() for w in work])
ready = [r for r in await asyncio.gather(*work, return_exceptions=True) if isinstance(r, str)]
```

中途停下再跑，半小时重新算起，token 接着算。

## 边界

- Teem 不是沙箱。智能体有你这个用户的全部权限，也会犯错：我们最大的一次运行里，有的关掉了其他智能体的程序，有的启动了没人要的 Docker 容器。在 Linux 上，[一条命令](../SECURITY.md#a-fence)就能管住它们：只能往你的目录里写，碰不到 Docker。
- 它们能读彼此的目录，也能读 `run.db` 里共用对象的数据，只给 `tools = ["read", "grep"]` 也一样。写 `tools = []`，它们就只有你的对象提供的工具。
- 运行目录里有你的密钥和全部对话，`teem web` 打印的地址等于你机器上的一个 shell，两样都不要给别人。别人发来的运行目录，不要接着跑，也不要进去。
- 按 Ctrl-C，智能体启动的一切都会结束，除了容器、用空环境（`env -i`）启动的，还有 macOS 上留在后台的 `bash` 这类系统自带的程序。用 `kill -9` 杀掉程序以后，智能体放出去的后台进程会留着，直到你再次启动同一次运行。
- 智能体喜欢把整台机器占满。在 Linux 上，`nice taskset -c 0-7 python program.py` 把它们限制在八个核上。
- 只在一台机器上跑。试过最多的是 3000 个智能体，用的是假模型，同时 50 个：八个核，24 分钟，2.3 GB 内存。macOS 上测试能通过，但还没有人真正用过。
- 一个 Python 进程里同时只能有一次运行。做成服务的话，每次运行都作为单独的程序启动。
- 类型检查器会说 `@task` 没有返回值：在里面写一行 `raise NotImplementedError`，或者关掉那条规则。
- 1.0 之前，次版本号变了，比如 0.2，你的代码可能要改，旧的运行可能接不上，要改什么写在[更新记录](../CHANGELOG.md)里。只变最后一位，比如 0.1.1，两样都不会发生。
