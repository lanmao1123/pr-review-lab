# PR 审批实践课

让团队用两个真实 PR 回答一个问题。AI 代码审查都通过了，为什么修改 6 个文件的变更拿到了 Claude 的批准，只改 1 个文件的变更还需要同事复核？

本项目是独立教学实现，适合小组练习和观察现有流程。公开运行记录、离线推演和真实 Claude Code 调用分开呈现。所有输出都只供人参考，程序没有发布评论、投批准票或合并 PR 的接口。

## 先跑一次，约 1 分钟

解压或克隆到本地，在仓库目录执行。需要 Python 3.10 或更高版本。下面的练习只用 Python 标准库，不联网、不需要账号或 API 密钥。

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

本地策略参考 [Anthropic SDK 审批配置](https://github.com/anthropics/claude-agent-sdk-python/blob/6194733ee06e0a032d1c34afaafe0363d23aeb1e/.claude/approvals.yml#L5-L55)。教学版增加了 CI、证据与特殊文件检查，只演示 1 人和 2 人两档。文中讨论的无人审查场景不在练习中开放。这里的 2 人建议不等于已有两张有效票，也不能抵消失败的测试。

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

## 带到自己的团队

- [本地 Git 观察与自定义策略](TEAM.md)给出团队接入步骤、信号边界、样本格式与评估方法。
- [Claude Code 和托管 Approvals](CLAUDE_INTEGRATION.md)说明如何显式选择联网练习，或查看独立的原生配置模板。默认不会激活任何工作流。
- [原始文章](https://claude.dev/blog/our-prs-doubled-every-45-days/#the-outer-loop-checking-that-quality-holds)介绍如何用真实上线结果持续调整分类器。

运行完整离线测试需要本地 Git。所有测试只读公开快照或使用临时合成数据，模型调用由测试替身代替。

```sh
python3 -m unittest discover -v
```
