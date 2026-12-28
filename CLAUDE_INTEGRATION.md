# 三种方式如何选择

| 要做的事 | 入口 | 联网与权限 |
|---|---|---|
| 对照历史结果、推演规则、评估漏判 | `python3 lab.py demo` | 完全离线 |
| 让官方 Claude Code 审查一段固定的教学补丁 | `python3 lab.py claude --send-example` | 选择执行后会发送固定示例并可能产生费用 |
| 评估官方托管审批策略 | [examples/approvals.observe.yml](examples/approvals.observe.yml) | 默认不生效。需要组织权限、GitHub 集成和费用确认 |

## 可选练习一，用真实 Claude Code 看一个错误

先阅读 [合成补丁](examples/project-save.diff)和 [调用代码](reviewlab/claude.py)。异步函数等待期间切换工程，活动工程可能与原目标不同。试着自己写出验证步骤，再阅读模型建议。

1. 按[官方 CLI 文档](https://code.claude.com/docs/en/cli-reference)安装 Claude Code，使用 `claude --version` 和 `claude --help` 核对版本与参数。此仓库对照 2.1.283 的参数，本地测试使用替身，不承诺模型一定找出问题。
2. 确认所在组织允许使用该服务、CLI 安装可信、环境中配置的服务端点符合要求。通过团队认可的密钥管理方式提供 `ANTHROPIC_API_KEY`。不要将密钥写入源码、命令历史或聊天。
3. 在确认下方外发范围后运行带参数的命令。若只运行 `python3 lab.py claude` 会直接停止。

```sh
python3 lab.py claude --send-example
```

[适配器](reviewlab/claude.py)将固定提示和经完整性检查的合成补丁交给官方 CLI。不接收自选路径或任意仓库补丁，也不把 `check` 的结果传给模型。它在空临时目录运行，禁用工具和技能、限制 MCP 加载、禁用会话持久化，使用 `--bare` 和 `--max-budget-usd 0.25`。该参数限制本次 CLI 的 API 预算，服务实际计费与数据保留遵循提供方和组织设置。模型输出只打印在本地，不参与审批。使用默认 CLI 服务配置前仍须确认组织政策。

可以追问两个业务问题。用户切换工程后，原操作究竟应当继续写入原工程，还是应取消？如果应取消，测试必须验证原工程和新工程都没有被更改。

## 可选练习二，阅读原生审批策略

[观察模板](examples/approvals.observe.yml)在普通示例目录，不会被自动加载。它依据[官方设置指南](https://code.claude.com/docs/en/approvals-setup)和 [SDK 仓库策略](https://github.com/anthropics/claude-agent-sdk-python/blob/6194733ee06e0a032d1c34afaafe0363d23aeb1e/.claude/approvals.yml#L5-L55)整理，示范三条规则，包括普通变更、大变更和敏感路径。

若要试点，请先在组织允许的隔离测试仓库中确认服务、预算和权限。经维护者复核后，通过单独 PR 放置到目标仓库的 `.claude/approvals.yml`。保留 `mode: observe` 及现有人工审批规则。观察模式也会触发计费的审查。在新的测试 PR 中核对判断结果，并按[策略参考](https://code.claude.com/docs/en/approvals-policy)检查路径、席位和规则冲突。此示例未通过真实托管服务验收。

原生模板与本地 JSON 的作用不同。托管服务使用自身分类器、权限判断及路径匹配，本地实验仅在已知输入上执行示范规则。两种配置不能直接互换。不要把模型文本解析成批准票。

## 继续阅读官方代码

- [Claude Code Action 的完整 PR 审查工作流](https://github.com/anthropics/claude-code-action/blob/a1c1ca95b1c7d4bc259239f197fef687e3c00ebf/examples/pr-review-comprehensive.yml)和 [Action 参数定义](https://github.com/anthropics/claude-code-action/blob/a1c1ca95b1c7d4bc259239f197fef687e3c00ebf/action.yml)。用于了解触发条件、提示和访问范围。本项目不安装 CI 工作流。
- [Claude Quickstarts 的 PR Review Crew 分级逻辑](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/triage.py#L433-L490)。这个独立示例计算作者之外需要多少人批准。SDK 的审批席位包括符合条件的作者，两种口径需分开比较。
- [Anthropic 关于研发流程的文章](https://claude.dev/blog/our-prs-doubled-every-45-days/)。真实生产系统还有历史评估、风险分类与持续监控。本项目仅演练其中可以公开说明的部分。
