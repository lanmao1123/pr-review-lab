# ReviewLab · 通用 PR 评审与风险分级

在一条 PR 上，哪些检查失败了，哪些风险需要人判断，新版本还要请谁看？发布后发现的缺陷，下一轮能否提前拦住？

本仓库把这两组问题分别做成可执行的检查和回测。支持本地 Git、GitHub.com 和 Gitea 只读采集，以及其他平台的 JSON 快照。适用于不同语言和项目。只需要 Python 3.10+ 标准库和 Git，隔离冲突检查需要 Git 2.38+。

## ReviewLab Ship

[使用说明](docs/ship.md) · [Gitea 接入与验收](examples/gitea/README.md) · [GitHub Actions 只读模板](examples/ship/README.md) · [代码和提示词来源](third_party/anthropic/NOTICE.md) · [MIT 许可证](LICENSE)

运行 `python3 -m reviewlab ship-demo`，看一次保存错误如何在两人已批准时仍被 CI 拦住，修复后为什么要重新计票。七个状态均为合成输入，不联网。

真实仓库用 `python3 -m reviewlab ship --help`。默认只读核对 PR，可选两路独立缺陷审查和一路影响分类，兼容 DeepSeek 等 OpenAI 协议模型。工具输出待办和独立复核人数，不代替人投票，也不会自动合并。已有 `run` 的策略口径不变，请给 Ship 单独的历史库。

这是社区独立实现。部分代码和提示词来自 Anthropic 发布的 MIT 示例 [pr-review-crew](https://github.com/anthropics/claude-quickstarts/tree/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew)。托管版 Claude Ship 的完整后台、自动推送和线上监控不包含在本仓库内。

## 一分钟验证两个循环

在仓库根目录运行。Windows 可将 `python3` 换成 `py -3`。下面的演练全部使用合成输入，无网络调用，无需密钥。

```sh
python3 -m reviewlab demo
python3 -m reviewlab outcomes demo
python3 -m unittest discover -v
```

| 要核对的环节 | 输入与判断 | 继续阅读 |
| --- | --- | --- |
| 当前 PR | 从项目基线计算完整差异。检查 CI、安全扫描和模型结论，按风险决定真人要求。失败时即使票够仍会阻断 | [一条 PR 的全流程](docs/gate.md) |
| 更新与复查 | 记录版本、审批和发现。区分状态刷新、增量复查和全量重审，不把旧版票挪给新版 | [版本与审批](docs/gate.md#版本与审批) |
| 模型与修复 | OpenAI 兼容接口，可切换模型。定位新增行和删除行。修复建议独立授权，在临时 Git 对象库校验 | [模型配置](TEAM_MODEL.md) · [修复助手](docs/gate.md#修复助手) |
| GitHub | 核对当前候选 SHA、检查来源、审查资格及冲突。支持 Markdown、JSON 和供 CI 使用的退出码 | [GitHub 接入](docs/github.md) · [未启用的工作流模板](examples/github/reviewlab.yml) |
| 合并后 | 人工确认发布问题归因。冻结校准集和盲测集，分别对比审查漏报、误报、风险低估和高估 | [发布与基线回测](docs/outcomes.md) |

参考 [Anthropic 的工程复盘](https://claude.dev/blog/our-prs-doubled-every-45-days/)。这里使用独立实现。实际项目先配置[可信策略](data/gate.json)。默认未绑定任何 GitHub 检查来源，缺少可信结果会等待。工具不颁发批准票，不推送、不合并、不部署，保留项目已有的 CI 和发布流程。

## 原有教学练习

AI 审查都通过了，为什么修改 6 个文件的变更拿到了 Claude 的批准，只改 1 个文件的变更仍需要同事复核？这部分用公开记录、离线推演和团队练习回答这个问题。

下载仓库 ZIP 后解压，或克隆仓库，在包含 `cr.py` 的目录打开终端。Python 3.10 及以上即可，无需安装依赖或提供密钥。前两条命令均可断网使用。

| 想做什么 | macOS 或 Linux | Windows |
|---|---|---|
| 看一条真实教学 PR 怎样从发现问题到修复复验 | `python3 cr.py` | `py -3 cr.py` |
| 试审批规则，比较历史样本漏判 | `python3 lab.py demo` | `py -3 lab.py demo` |

第一次练习建议直接运行 `python3 cr.py`。你会看到 [GitHub 教学 PR #1](https://github.com/lanmao1123/pr-review-lab/pull/1) 的两版结果。初版在切换工程后把 12 mA 写进了 B，静态规则、真实模型审查记录和受控复现合并为一条问题。修复版把 12 mA 写给 A，B 保持 10 mA。这项回归已经复验，其他风险仍需人判断。

[模型与源码实测记录](VALIDATION.md)　[官方源码对应关系](CR_DESIGN.md)　[对自己的 PR 做只读审查](TEAM_MODEL.md)

## 审批策略练习

```sh
python3 lab.py demo
```

Windows 在仓库目录用 `py -3 lab.py demo`。终端若显示乱码可加 `-X utf8`，如 `py -3 -X utf8 lab.py demo`。

你会依次看到三段输出。

1. 两条真实记录中，#1663 只有作者一人计入席位，#1703 有作者和另一位审核者。
2. 普通路径且其余信号不变时，50 个文件的建议是 1 人，51 个是 2 人。4000 行与 4001 行也有同样变化。
3. 用 6 条合成样本评估写入目标校验。漏判从 3 项降到 1 项，仍有单位错配风险。程序保留零漏判基线未达标的结果，供团队继续练习。

运行 `python3 lab.py --help` 查看所有命令。除可选的 `claude` 命令外，各子命令均支持 `--json`。

## 第一轮，读懂审查与审批的区别

```sh
python3 lab.py replay
python3 lab.py replay --json
```

快照来自 Anthropic 的公开 Python SDK 项目。两项 Claude Approvals 检查都成功，Claude 只给第一条 PR 投了批准票。

| 公开变更 | Claude 代码审查 | Claude 的批准票 | 真人席位 | 执行证据 |
|---|---|---|---|---|
| [#1663 工具参数与消息处理](https://github.com/anthropics/claude-agent-sdk-python/pull/1663)，6 个文件，+150 / −2 | 通过 | 已批准 | 1 人，含作者 | [2026-12-16 的执行记录](https://github.com/anthropics/claude-agent-sdk-python/runs/153721013971) |
| [#1703 构建发布工作流](https://github.com/anthropics/claude-agent-sdk-python/pull/1703)，1 个文件，+16 / −3 | 通过 | 未投票 | 2 人，含作者 | [2026-12-22 的执行记录](https://github.com/anthropics/claude-agent-sdk-python/runs/157096598075) |

运行记录中的 `claude/code_review` 描述代码审查信号。审批策略再结合作者资格、规模和路径确定真人参与人数。分支保护和其他检查独立决定能否合并。#1663 的记录明确提示，当时该分支未把 Claude Approvals 设为必需检查。不能从已批准推断自动合并。

[公开快照](data/replay.json)保留了基础版本、候选版本、路径和检查编号。JSON 输出的 `simulation` 为单独推演，假定发起人为有写权限的真人且 CI 通过。它不重跑 GitHub 检查，也不能复原官方的全部判断过程。

## 第二轮，只改一个条件

```sh
python3 lab.py simulate --files 50
python3 lab.py simulate --files 51
python3 lab.py simulate --lines 4001
python3 lab.py simulate --files 1 --path .github/workflows/release.yml
python3 lab.py simulate --author external
python3 lab.py simulate --author bot
python3 lab.py simulate --review fail
python3 lab.py simulate --ci unknown
```

`simulate` 默认使用 6 个文件、120 行、普通代码路径、有写权限的真人、已通过的审查和 CI。只有首个路径会被 `--path` 指定，其余均为合成的普通文件。

本地策略参考 [Anthropic SDK 审批配置](https://github.com/anthropics/claude-agent-sdk-python/blob/6194733ee06e0a032d1c34afaafe0363d23aeb1e/.claude/approvals.yml#L5-L55)。早期的 `lab.py` 练习增加了 CI、证据与特殊文件检查，只演示 1 人和 2 人两档。通用入口 `python3 -m reviewlab demo` 覆盖 0、1、2 人和独立复核下限。这里的 2 人建议不等于已有两张有效票，也不能抵消失败的测试。

## 第三轮，复现一次检查漏判

```sh
python3 lab.py evaluate
python3 lab.py simulate --files 1 --path src/project/save.py --calibrated
python3 lab.py simulate --files 1 --path src/project/save.py --calibrated --proof target_verified
```

用户选中工程 A，将 10 mA 改为 12 mA。等待写入时切换到 B。错误实现使用当时的活动工程 B，返回成功，但实际改错了工程。[可执行反例](reviewlab/evaluation.py)对比了两种检查。

| 检查 | 观察 | 结论 |
|---|---|---|
| 是否有任意值变为 12 mA | B 等于 12 | 错误地通过 |
| A 是否为 12 mA，B 是否仍是 10 mA | A 为 10，B 为 12 | 发现错误 |

[校准规则](data/calibration.json)在写入路径额外要求 `target_verified`。使用这个参数前，要由测试或审核者确认目标工程的编号、重开后的持久化结果及其他工程未变。参数仅表示人工提供的证据声明，程序不会自动验证它的真实性。

[另 6 个合成样本](data/evaluation.json)中有 4 个应加强复核、2 个普通变更。漏判指应加强复核却只建议 1 人，误报指普通变更却建议 2 人。校准前后误报均为 0，仍漏掉一例单位错误。这是教学数据，不能推断真实项目效果。

**小组挑战**　编辑一份独立的校准规则，同时加入单位校验。为证据齐全的合法写入增加正例。比较漏判数和误报数，说明为什么要求所有变更都加人也可能是坏结果。

## 可选练习，用 OpenAI 兼容模型复核两份教学补丁

先执行 `python3 lab.py model --case before --preview` 预览请求。按[模型接入指南](MODEL.md)设置服务和凭据，明确选择发送后，分别审查修复前后的合成代码。默认不联网，结果不会写回 PR。

## 带到自己的团队

- [团队模型审查](TEAM_MODEL.md)演示如何预览自己的变更、逐次确认外发内容，再将带提交号的意见导入本地报告。
- [本地 Git 观察与自定义策略](TEAM.md)给出团队接入步骤、信号边界、样本格式与评估方法。
- [Claude Code 和托管 Approvals](CLAUDE_INTEGRATION.md)说明如何显式选择联网练习，或查看独立的原生配置模板。默认不会激活任何工作流。
- [原始文章](https://claude.dev/blog/our-prs-doubled-every-45-days/#the-outer-loop-checking-that-quality-holds)介绍如何用真实上线结果持续调整分类器。

运行完整离线测试需要本地 Git。所有测试只读公开快照或使用临时合成数据，模型调用由测试替身代替。

```sh
python3 -m unittest discover -v
```
