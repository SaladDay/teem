# Teem

用普通的 Python 写多智能体程序。一种智能体是一个类，流程是一个 async 函数，每个智能体背后是一个完整的 [OpenCode](https://opencode.ai) 会话，随时可以进去和它说话。

```python
import sys

from teem import Agent, File, GaveUp, gather, run, task


class Reader(Agent):
    """你读代码很仔细，只报告有把握的问题。"""

    @task
    async def find(self, file: File) -> list[str]:
        """列出这个文件里的 bug：在哪一行，错在哪里，什么输入会触发。没有就交空列表。"""


class Skeptic(Agent):
    @task
    async def happens(self, file: File, bug: str) -> bool:
        """有人报告了这个 bug。在你自己的目录里写个小程序，试着让它发生。是真的吗？"""


async def check(path: str) -> list[str]:
    file = File(path)
    try:
        bugs = await Reader().find(file)
        real = await gather(*(Skeptic().happens(file, bug) for bug in bugs))
    except GaveUp as e:  # 只丢掉这个文件，不影响整次运行
        return [f"{path}: {e}"]
    return [f"{path}: {bug}" for bug, ok in zip(bugs, real) if ok]


async def main(paths: list[str]) -> list[str]:
    return sum(await gather(*(check(path) for path in paths)), [])


print("\n".join(run(main(sys.argv[1:]))))
```

每个文件由一个智能体读，它报告的每个 bug 再由另一个智能体去重现。`@task` 方法里没有代码：说明文字就是任务，原样交给它，参数是交给它的东西，返回类型是它要交回来的东西。

```bash
python bugs.py src/*.py     # 随时可以停，同一条命令再跑一次就接着做。改过哪个文件，就重新看哪个
                            # 关掉终端也会停。要跑一夜：nohup python bugs.py src/*.py > bugs.txt &
                            # 先拿几个文件试：四个小文件用了 17 个智能体、两分钟、13 万个 token
teem web                    # 另开一个终端：谁在做什么，谁在等你
```

也可以让你的编程智能体来写程序并运行：把[这个 skill](skills/teem/SKILL.md) 交给它，或者用 `npx skills add SaladDay/teem` 装上，然后说“用 teem 找出 src 里真正的 bug”，或者别的活。只有几个文件的话，它自带的子智能体也一样好。这个包适合更长的活：要看着它做、要能停下再接着跑，或者结果要由代码来检查。

![浏览器里的一次运行](docs/page.png)

[English](README.md) · [例子](examples) · [内部怎么工作](DESIGN.md) · [更新记录](CHANGELOG.md)

## 安装

需要 Linux 或 macOS，Python 3.11 以上。Windows 只能在 WSL 里用。macOS 上测试能通过，但还没有人真正用过。在 macOS 上认不出 `bash`、`sleep` 这类系统自带的程序是谁启动的，智能体留在后台的这类程序，在它离开后会继续运行。

```bash
pip install git+https://github.com/SaladDay/teem
npm install -g @opencode/cli        # OpenCode 2.7 以上。先启动一次 `opencode`，输入 /connect
```

干活的是 [OpenCode](https://opencode.ai)，你接在它上面的模型这里都能用，不管是用密钥还是[用套餐登录](https://opencode.ai/docs/providers)。它的设置、模型、密钥和登录都只读取，不改动。登录如果在运行中途到期，这里不会续：打开一次 OpenCode，它会自己续上，再重新运行同一条命令。

想用哪个模型，请写进 `opencode.json` 的 `model`，或者写在智能体的类里。不写的话 OpenCode 会自己挑一个，可能是它自家服务器上的免费模型，智能体读到的内容也就发到那里去了。

## 智能体

```python
class Writer(Agent):
    """你写短文，读者没有背景知识。"""    # 它是谁

    model = "provider/model"            # 这些是设置，见下表
    principles = ["不用行话。"]

    @task
    async def draft(self, topic: str) -> str:
        """写一页关于 topic 的短文。"""

    @task
    async def revise(self, problems: list[str]) -> str:
        """修改你的短文，解决这些问题。"""
```

一个实例就是一个智能体，只有一个会话，记得自己做过什么，同时交给它两个任务，它就做完一个再做下一个。另建一个实例，就是另一个智能体。

每个智能体在自己的目录 `.teem/<运行>/agents/<名字>` 里工作，一开始是空的。交给它 `File`，它在那里拿到一份副本；交给它绝对路径，它动的就是原文件。要改一个 git 仓库，用 [repo.py](examples/repo.py)。

```python
writer = Writer()
text = await writer.draft("潮汐")
text = await writer.revise(["太长了"])          # 它记得刚才写的初稿
other = Writer(knows=writer)                    # 新的一个，一开始就知道 writer 知道的一切
```

| 设置 | 含义 |
|---|---|
| `model` | `"provider/model"` 或 `"provider/model#variant"`。不写就用 `opencode.json` 里的那个 |
| `tools` | 能用 OpenCode 的哪些工具。不写就是全部 |
| `skills` | 除了你 OpenCode 里已有的，再加哪些 skill，写带 `SKILL.md` 的目录 |
| `principles` | 规矩，见下文 |
| `uses` | 要用哪些共用对象，写它们的类，见下文 |
| `folder` | 一个名字。写同一个名字的智能体共用一个工作目录 |
| `harness` | `OpenCode(config={...})`，叠加在你自己的设置上。一次运行里大家共用一个，所以写在共同的父类上 |

`skills`、`principles`、`uses` 会和父类的加在一起。`Writer(model="...")` 只改这一个智能体的设置。

参数和结果可以是文字、数字、`bool`、`None`、`Literal`、列表、字典、dataclass、Pydantic 模型和 `File`。类型不对的结果会退回去让它改。写 `-> None`，你只知道它说做完了，所以最好让它交点什么回来。

它说做不了、不出声了，或者模型拒绝了请求，流程就会收到 `GaveUp`：

```python
try:
    text = await Writer().draft("潮汐")
except GaveUp as e:
    text = await Writer(model="provider/larger-model").draft(f"潮汐。之前有人放弃了，原因是：{e.reason}")
```

任务里要写明什么都没有的时候交什么，不然有的智能体会直接放弃。在 `gather` 里，一个 `GaveUp` 会让其他的也停下；不想这样，就在每个调用外面各自接住它。

## 流程

流程就是一个 async 函数，循环、条件、异常和 asyncio 的一切都能用。`gather` 就是 `asyncio.gather`，只多一点：有一个出错，其他的也停下。`run(main(...), at_once=32)` 限定同时工作的智能体数量，多出来的排队。在 notebook 里写 `await asyncio.to_thread(run, main(...))`。

每次跑都可能不一样的东西，比如时间、随机数、网络、向人提的问题，放进带 `@tool` 的函数。它只执行一次，下次运行直接拿到同样的答案：

```python
@tool
def changed(since: str) -> list[str]:
    """从这个提交以来改过的文件。"""
    return subprocess.run(["git", "diff", "--name-only", since], capture_output=True, text=True, check=True).stdout.split()
```

带 `@tool` 的 `def` 函数执行时，其他一切都停着等它。费时间的写成 `async def`。

## 停下、接着跑、改程序

一次运行的所有记录都在 `.teem/<程序名>-<流程名>-<参数的哈希>/` 里。同一条命令再跑一次，就从停下的地方继续，崩溃之后也一样：做完的不再做，做到一半的接着原来的会话做。全部做完以后再跑，直接给出原来的结果。做完的结果按第一次到达的先后给出，所以 `as_completed`、`wait` 和队列做出的选择也和上次一样。

中途改了程序：

- 任务的说明、类型或输入变了，这个任务重做，用到它结果的也重做。`File` 的内容变了就算输入变了；只给路径的话，文件改了不会被发现。
- 流程里排在它后面、又用到共用对象或共用目录的也重做，因为它们可能看过旧的那个留下的东西。
- 检查函数改了，就用新的检查再看一遍旧结果，不通过的退回原来的智能体。`@tool` 函数的代码改了，就再执行一次。
- 改类上的模型、说明文字或规矩，什么都不重做。改某一个实例的设置，或者改 `scope` 里不带检查函数的规矩，会重做。
- 流程自己接住的 `GaveUp` 保持不变，让程序停下的那种下次会再试一遍。

重做由新的智能体来做，它知道旧的那个在这个任务之前知道的一切。旧的那个在共用对象里留下的东西还在。不想要的话，创建对象时换一段文字，就是另一个空的：`Glossary("法语，第二次")`。

想让做完的运行再多做一点，就在流程里加一行，比如 `text = await writer.revise(["短一点"])`，再运行一次：它还记得自己写过什么。参数不同，目录就不同，也就从头开始，除非你自己给目录起名字：`run(main(...), folder=".teem/tides")`。

## 共用对象

带 `@tool` 的方法，会成为所有使用这个对象的智能体的工具。对象本身是普通的 Python，属性在每次调用后自动保存，下次运行时还在，名字以 `_` 开头的除外。每次启动都会重新执行 `__init__`，所以随机数和时间要从 `@tool` 函数里拿，再作为参数传进去：`Game(secret())`。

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

`scope` 说明里面的智能体用的是哪个对象，也可以给里面所有人定规矩，在里面被派出来的也算：

```python
with scope(glossary := Glossary("法语"), principles=["句子要短。"]):
    chapters = await gather(*(Translator().translate(c, "法语") for c in ("那艘双桅船沉了。", "潜水员找到了那艘双桅船。")))
    words = glossary.read()
```

在工具里，`caller()` 是调用者的名字，`caller().folder` 是它的工作目录，`caller().inputs` 是它这次任务的输入。`tell(agent, "...")` 对某个智能体说话，写名字也行，它在下一步就会听到，如果在等待就会被叫醒。流程里，一个智能体接到第一个任务之后就有了 `agent.name`。

对象还可以定义 `joined(who)`，在有人开始一个任务时执行，返回的文字会告诉它；`left(who)` 在这个任务结束时执行。如果智能体不该拿到全部工具，就定义 `tools(self)`，返回它们能拿到的那几个，例子见 [hunt.py](examples/hunt.py)。

流程里也像上面这样调用 `@tool` 方法，答案会被记住。直接读属性，下次运行时读到的可能就不一样了。

## 带队的智能体

在工具里调用 `start()`，就能让别人去做事，自己继续往下走。做完以后，派活的智能体会收到结果。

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

`start()` 也可以接 `Worker.build`，每次派一个新人；还可以接模块里的 async 函数，或者对象自己的 async 方法。它返回一个编号，交给 `stop()` 就能停掉。派出去的事没做完，派活的智能体不能交结果。如果对象定义了 `ended(job)`，做完以后执行的就是它，不再自动告诉派活的那个：`job.result` 或 `job.error` 是结果，`job.who` 是谁做的，`job.by` 是替谁做的，调用 `super().ended(job)` 就照常告诉它。

[examples/tasks.py](examples/tasks.py) 能把任何智能体类变成这样的派活工具，[examples/team.py](examples/team.py) 让一个队伍一起写同一个 git 仓库。

## 能检查的规矩

规矩是智能体始终记着的一段文字。带上检查函数，每次交结果时都会运行：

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

返回 None 或空文字就是通过。返回别的文字，或者抛出异常，就是不通过的理由，智能体会读到，改好再交。被拒十次，算它放弃。检查可以花时间，不会耽误流程。

## 文件

类型写 `File` 的地方，智能体交的是路径，拿到文件的智能体会在自己的目录里看到它：

```python
class Analyst(Agent):
    @task
    async def plot(self, data: File) -> File:
        """把 data 画成图。"""


picture = await Analyst().plot(File("numbers.csv"))
Path("numbers.png").write_bytes(picture.bytes())    # 还有 .text()、.name 和 .path，那里的文件只能读
```

## 智能体能做什么

OpenCode 在你机器上能做的都能做：读写文件，用 shell，在后台跑命令，搜索网页，打开网页，自己找帮手，用你装的 skill、MCP 服务、插件和指令文件。你在 OpenCode 里禁止的事，在这里也禁止。OpenCode 本来要问你同不同意的地方，一律算不同意，因为没有人在旁边回答。

你在 OpenCode 里对网页搜索做过的选择，这里照样有效。如果它还没问过你，智能体的搜索会发给它认识的几家服务之一，随机挑选。想指定一家，就在 `opencode.json` 里写 `"websearch": {"provider": "exa"}`；写 `"websearch": false` 就是关掉。

`tools = ["read", "grep"]` 只允许这几样，名字见 [OpenCode 的权限文档](https://opencode.ai/docs/permissions)，其中 `edit` 也管新建文件。`tools = ["*", "question"]` 让它还可以向人提问。

这些都有代价，而且每个智能体都要付一份。OpenCode 自带的工具在每次请求里约占 4,600 个 token，164 个 skill 的清单又占了 18,000 个。每个本地 MCP 服务会给每个智能体各开一个进程，另外还有几个是给整次运行的。程序用不到的就关掉：

```python
class Lean(Agent):
    harness = OpenCode(config={
        "permissions": [{"action": "skill", "resource": "*", "effect": "deny"}],
        "mcp": {"servers": {"browser": {"type": "local", "command": ["none"], "disabled": True}}},      # 替换掉你设置里叫 browser 的那一项
    })
```

## 查看和对话

```bash
teem                                # .teem 里最近一次运行：谁在做，谁在等，谁需要你
teem show worker-3                  # 它收到了什么，做了什么，交了什么
teem tell worker-3 "用 SQLite"      # 它在下一步就会听到
teem enter worker-3                 # 进入它的 OpenCode 会话，可以对话，可以打断。运行结束后也能进
teem web                            # 在浏览器里看这一切
teem -r .teem/bugs-main-1a2b3c4d show reader-1    # 不看最近一次，看这一次
```

被你打断的智能体会停在原地，等你开口。你正在会话里而运行结束了，屏幕会显示 `Connection lost`：按 Ctrl-C 出来，再进一次就行。

程序跑在服务器上，想在自己电脑上看网页：服务器上用 `teem web --port 8700`，自己电脑上用 `ssh -L 8700:127.0.0.1:8700 服务器`，再打开它印出来的地址。

在自己的代码里，`look()` 给出同样的内容：`.state`、`.tokens`、`.cost`、流程的 `.result`，还有 `.agents`，每个智能体都有 `.name`、`.state`、`.doing`、`.tokens` 和最近一次 `.result` 的开头。模型服务商从缓存里读的 token 不算在内，它们常常占大头；`.cost` 里有这部分的钱，前提是 OpenCode 知道价格。

## 常见的写法

这里有意不提供现成的投票、辩论、角色、流程图、预算和定时：它们各自只有几行，而且你想要的规则多半和别人不同。

| | |
|---|---|
| 一个接一个 | `await Editor().edit(await Writer().draft(topic))` |
| 全部同时做 | `await gather(*(Reader().find(f) for f in files))` |
| 某一种最多同时四个 | 先建一个 `four = asyncio.Semaphore(4)`，再在每次调用外面加 `async with four:` |
| 投票 | `Counter(await gather(*(Voter().choose(question) for _ in range(5)))).most_common(1)` |
| 写、审、改 | [review.py](examples/review.py) |
| 上网查资料，每条说法都到原网页核对 | [report.py](examples/report.py) |
| 从几个方向找，逐条质疑，直到找不出新的 | [search.py](examples/search.py) |
| 限时比谁的得分高 | [pool.py](examples/pool.py) |
| 一个人带队，一起写一个仓库 | [team.py](examples/team.py) |
| 带队的自己写流程 | [script.py](examples/script.py) |
| 一边做一边变长的队列，加上很久的计算 | [hunt.py](examples/hunt.py) |
| 讨论到一致为止 | [board.py](examples/board.py) |
| 由人来定 | [ask.py](examples/ask.py) |
| 带着整段对话转交给专人 | `await Billing(knows=desk).solve()` |
| 从同一个起点试三条路 | `await gather(*(Worker(knows=scout).build(way) for way in ways))` |
| 轮流改同一批文件 | 在这些类里都写 `folder = "site"` |
| 下一个任务换更强的模型 | `worker.model = "provider/larger-model"` |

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

到那时已经交了的算数，其余的做到一半就停下。停下再跑，半小时重新算起，token 接着算。

[examples](examples) 不随包安装：先把仓库 clone 下来，挑最接近的一个复制出来改。`tasks.py`、`repo.py`、`compute.py`、`board.py` 是可以直接拿走的共用对象，`team.py` 要用前两个，`hunt.py` 要用后两个。

## 边界

- 只在一台机器上跑。OpenCode 的服务是一个进程，每秒大约能接进两个智能体。目前跑过最大的两次，都在一台很忙的机器上，限制在八个核：用假模型跑了 3000 个智能体，每个两步，用了 24 分钟和 2.3 GB 内存；用真模型跑了 651 个，同时 64 个，干了 30 分钟，用了 1100 万个 token。
- 一个 Python 进程里同时只能有一次运行。服务里要同时跑几次，就把每次作为单独的程序启动。
- 它不是沙箱。智能体有你这个用户的全部权限，它也会犯错：我们最大的一次运行里，651 个智能体中有两个关掉了其他智能体的程序，三个启动了没人要的 Docker 容器。[一条命令](SECURITY.md#a-fence)就能把它们关在你的目录里，也碰不到 Docker。
- 智能体能读其他智能体的目录，也能读 `run.db`，共用对象的数据就在里面；只给 `tools = ["read", "grep"]` 也一样。不想让它们看到，就写 `tools = []`，那样它们只有你的对象提供的工具。
- 按 Ctrl-C，智能体启动的一切都会结束，容器和用空环境（`env -i`）启动的除外。如果用 `kill -9` 杀掉程序，智能体用 `setsid` 放到后台的进程会留着，直到你再次启动同一次运行。
- 智能体喜欢把整台机器占满。`nice taskset -c 0-7 python program.py` 能把它们启动的一切限制在八个核上。
- 运行目录里有你的密钥和全部对话，不要传给别人，也不要接着跑或者进入别人发来的运行目录。`teem web` 打印的地址等于你机器上的一个 shell，也不要给别人。
- `@task` 和 `@tool` 方法的名字、它们的参数名、`Shared` 类的名字只能用英文字母、数字和下划线。
- 类型检查器会抱怨 `@task` 没有返回值。在里面写一行 `raise NotImplementedError`，或者关掉那条规则：mypy 是 `empty-body`，pyright 是 `reportReturnType`，ty 是 `invalid-implicit-return-in-function-with-stub-body`。

## 版本

1.0 之前，次版本号变了，比如 0.2，你的代码可能要改，旧的运行可能接不上，要改什么写在 [CHANGELOG.md](CHANGELOG.md) 里。只变最后一位，比如 0.1.1，两样都不会发生。

[参与](CONTRIBUTING.md) · [安全](SECURITY.md) · [MIT 许可](LICENSE)
