# Teem

用普通的 Python 写多智能体程序。每个智能体都是一个完整的 [OpenCode](https://opencode.ai) 会话，在自己的目录里干活，能用 shell，能上网搜索，也能用你配好的模型、skill 和 MCP 服务。你可以进去和它说话，也可以打断它。

[English](README.md) · [手册](docs/guide.zh.md) · [例子](examples) · [设计原则](docs/principles.zh.md) · [内部怎么工作](DESIGN.md)

![浏览器里的一次运行](docs/page.png)

`teem web` 照着程序和运行记录画图，不用做任何设置。第一个智能体开工之前，整个计划已经在图上了；接下来谁在干活、谁在说话、谁在等，都看得到。上面这次运行有三个小队，各有一块留言板，性能测试排着队，评审没通过就退回去改，还有一个智能体在等你答复。

## 设计理念

- 智能体是对象。`Reader()` 是新来的一个，存进变量接着用，它就记得前面的事。谁知道什么，看代码就清楚。
- 任务是没有代码的方法。docstring 就是要做的事，类型写明交给它什么、要它交回什么。拿到手的就是 `bool` 或列表，不用再从一段话里找答案。
- 怎么配合，是你写的一个函数。小队、流水线、投票、带队，各是几行 Python，所以 Teem 不设这些模式，要 import 的名字一共 17 个。
- 共用的东西也是对象，比如留言板、队列、定理库。类由你来写，它的方法就是智能体的工具。
- 结果算不算数，代码说了算。类型要对，你写的检查要过，不合格就连同理由退给它，改好再交。
- 做完的不会重做。停下程序，改一改，再启动，只做没做完的和有变化的。

## 一个程序

每个文件由一个智能体读，它报告的每个 bug，再由另一个去试着重现：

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


print("\n".join(run(main(sys.argv[1:]), folder=".teem/bugs")))
```

```bash
python bugs.py src/*.py     # 五个小文件，用了 16 个智能体、79 秒
python bugs.py src/*.py     # 改了一个文件，又加了一个：只读这两个
teem web                    # 另开一个终端：谁在做什么，谁在等你
```

有个和它几乎一样的程序，读完了 Python 标准库里的 191 个文件：651 个智能体，同时 64 个，大约 30 分钟，1140 万个 token（缓存不算）。中途被杀掉一次，停过一次，做完的没有一件重做。Teem 只在一台机器上跑，用假模型试过 3000 个智能体，占了 2.3 GB 内存。

## 怎么配合都可以

| 想要 | 这样写 |
|---|---|
| 一个接一个 | `await Editor().edit(await Writer().draft(topic))` |
| 同时做 | `await gather(*(Reader().find(file) for file in files))` |
| 改到没人反对 | `while problem := await Critic().review(text): text = await writer.revise(problem)` |
| 三个里要有两个同意 | `sum(await gather(*(Skeptic().happens(file, bug) for _ in range(3)))) >= 2` |
| 从同一处分三路走 | `await gather(*(Worker(knows=scout).build(way) for way in ways))` |
| 小队共用一块留言板 | `with scope(Board(topic)): await gather(*(Member().look_into(part) for part in parts))` |
| 带队的自己找人 | `with scope(Team()): await Lead().reach(goal)` |

`Board` 和 `Team` 是你自己写的类。留言板的方法用 `tell(agent, "...")` 告诉别人，对方手里的活不用停就能听到；`Team` 的方法用 `start(Worker.build, part)` 叫一个新人开工。[例子](examples)里有现成的类可以复制：留言板、能派活的队伍、给长时间计算排的队、整个队伍共用的 git 仓库、比谁得分高的比赛。

## 安装

```bash
pip install git+https://github.com/SaladDay/teem
npm install -g @opencode/cli        # 2.7 以上。先启动一次 `opencode`，输入 /connect
```

Linux、macOS 和 WSL 都能用，Python 要 3.11 以上。想用哪个模型，写进 `opencode.json` 的 `model`，或者写在类里；不写的话 OpenCode 会自己挑一个，可能是它自家服务器上的免费模型，你的文件也就发到那里去了。智能体有你这个用户的全部权限，这意味着什么、怎么把它们关起来，见 [SECURITY.md](SECURITY.md)。

也可以让你的编程智能体来写程序并运行：用 `npx skills add SaladDay/teem` 装上 skill，再对它说“用 teem 找出 src 里真正的 bug”。

[更新记录](CHANGELOG.md) · [参与](CONTRIBUTING.md) · [MIT 许可](LICENSE)
