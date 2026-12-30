# ReviewLab Ship

用一个真实 PR 回答三个问题。改动可能造成什么后果？本版缺少哪些检查和复核？如果修改后再推送，哪些证据仍然有效？

这是基于 [Anthropic 的研发实践](https://claude.dev/blog/our-prs-doubled-every-45-days/)和 [pr-review-crew 示例](https://github.com/anthropics/claude-quickstarts/tree/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew)开发的独立工具。上游 MIT 源码、提示词片段及修改见[归属说明](../third_party/anthropic/NOTICE.md)。无需 Claude 订阅。Python 3.10+、标准库、Git，隔离检查建议 Git 2.38+。

## 先跑一遍

在工具仓根目录运行。下列命令不联网。

```sh
python3 -m reviewlab ship-demo
python3 cr.py
python3 -m reviewlab outcomes demo
```

第一条用合成快照演练七个状态。第二条回放保存工程的固定案例，包含以前的模型记录和独立行为验证。第三条把合成的发布结果分成校准集和盲测集，比较策略变化。三者都不会发起付费请求。

| 合成输入 | 独立票数 | 结果 |
| --- | --- | --- |
| 普通文档，所有检查通过 | 0 / 0 | 满足本地策略 |
| 导出行为改变 | 0 / 1 | 等待复核 |
| 异步保存可能写错工程，CI 失败 | 2 / 2 | 继续阻断 |
| 修复后推送了新提交 | 0 / 2 | 旧版票失效，保留风险下限 |
| 作者、机器人、一位同事批准 | 1 / 2 | 等待另一位同事 |
| 两位同事对当前版本批准 | 2 / 2 | 满足本地策略 |
| 平台报告已合并 | 2 / 2 | 等待发布归因 |

## 只读检查 Gitea 上的 PR

使用 `--gitea owner/repo --gitea-url "$GITEA_SITE" --pr 1`，按[接入与验收说明](../examples/gitea/README.md)配置作者、复核名单和检查发布者。检查要求绑定 PR 编号、基线和当前候选提交。保留平台原生分支保护。

## 只读检查 GitHub 上的 PR

从可信工具目录运行。目标仓库只需包含基线和候选提交的 Git 对象，无需切换工作分支。下面用本仓的公开 PR 举例，执行时请换成仍开放的 PR。需要登录 gh。相同 PR 的后续复查沿用同一个私有目录。

```sh
repo=lanmao1123/pr-review-lab
pr=2
state=$(mktemp -d)
gh repo clone "$repo" "$state/target" -- --bare
git -C "$state/target" fetch origin "refs/pull/$pr/head"
base=$(gh pr view "$pr" --repo "$repo" --json baseRefOid --jq .baseRefOid)
head=$(gh pr view "$pr" --repo "$repo" --json headRefOid --jq .headRefOid)
git -C "$state/target" fetch origin "$base" "$head"

ship_pr() {
  python3 -m reviewlab ship --repo "$state/target" --github "$repo" --use-gh --pr "$pr" \
    --expect-base "$base" --expect-head "$head" --history "$state/ship.sqlite" "$@"
}
ship_pr --out "$state/first.json"
```

- 默认 [gate.json](../data/gate.json) 未信任任何 GitHub App。即使平台显示绿色，检查来源未经核实也会得到 `unknown`。从可信目录用 `--policy` 指定经维护者审核的策略，后续每条命令须使用同一份策略。不要信任候选自己提交的策略或工作流。
- 新 push 后更新两个 SHA 和本地对象。缺失、冲突或审查期间发生版本变化会阻止沿用旧结果。目标仓切换时也要切换采集参数与历史。不同命令的历史库分开保存。
- 其他平台可以用 `--snapshot` 代替 GitHub 参数，使用[受信采集器格式](../docs/github.md)。批准记录必须提供当前提交的 `approval_ids`，未提供编号的票在 Ship 中不计。快照真实性由采集器保证。
- `--json` 供程序读取，`--out` 独占创建新文件。默认退出 0 只表示完成观察。加 `--require-ready` 后未就绪返回 1，参数、采集或模型调用失败返回 2。需要持久记录的调用方应将非零退出、丢失报告或不匹配的 SHA 视作未通过。可参考[只读 Actions 模板](../examples/ship/README.md)。

## 可选的三路审查

支持 OpenAI 兼容 Chat Completions 接口。通过当前进程环境设置 `PR_LAB_BASE_URL` 为受信 HTTPS 网关，`PR_LAB_MODEL` 默认 `deepseek-flash`。通过密钥管理器注入 `PR_LAB_API_KEY`，或在交互终端按提示不回显输入。不要把凭据写进仓库、终端历史或 PR。

对同仓非草稿的开放 PR，用上一步的函数预览。仅支持 1–12 个普通文本文件、1–400 行差异、完整补丁输入最多 32 KiB。大 PR 使用[现有分批流程](github.md)，其模型请求和三路审查不同。

```sh
ship_pr --crew-preview --out "$state/plan.json"
```

在本地核对 plan.json 里的目标地址、模型、每个系统提示词和完整补丁。确认可对外发送及费用后，手动将摘要填入下一条命令。不要脚本自动确认。一次授权最多发送三次请求，无自动重试。任何请求变更都需重新预览。

```sh
ship_pr --crew-approved '手动填写已核对的摘要' --out "$state/review.json"
```

| 请求 | 输入与输出 |
| --- | --- |
| [find](../reviewlab/prompts/find.md) | 依据变更行寻找具体触发条件、错误行为和复验步骤 |
| [contract](../reviewlab/prompts/contract.md) | 独立检查调用方依赖的返回值、存储对象和异常约定 |
| [triage](../reviewlab/prompts/triage.md) | 单独判断最坏影响及理由，模型无权决定审批票数 |

三次请求顺序执行、互不转发输出。前两次的同一问题只有文件、侧别、行号、编号、证据和测试描述均相同时才合并。单路意见保留供核实。模型看到的是已预览补丁，不会获得 shell。它提出的复验步骤仍需实际执行。

中断状态在发出请求前写入历史，部分有效意见随即保存。同轮未完成时，刷新不会恢复旧的通过记录。必须完整重审，并对遗留意见提供处置依据。风险分类只提高下限，无法抵消失败的 CI、安全检查、冲突或反对票。来源绑定的外部 AI 检查也不能用本地模型替代。

## 修改、复核和回测

- [规则实现](../reviewlab/ship_risk.py)默认保留 0、1、2 名独立复核人。原策略的人数要求在 Ship 下按非作者人数执行。只有普通文档、可信作者、检查全过且没有待处理问题时才可能免票。修改 CI、审批策略、智能体指令、关键业务路径，或模型判断可能导致服务中断、数据损失、权限错误，均升至高风险。在不同项目中还应通过策略列出真实关键路径。
- 使用同一历史库时，保留已经记下的最高风险和票数下限。文档在检查尚未完成时先被判为一般风险，也会保留一票。后续版本的变化范围只用于定位人工复核重点，模型仍看完整 PR。重新提交会淘汰旧票。默认无仓库写权限，不操作分支保护。
- 检查失败时查看报告中的 `steward`。对符合条件的阻断报告，用 `python3 -m reviewlab suggest --repo "$state/target" --report "$state/review.json"` 预览修复请求。修复另行核对摘要后才可通过 `--send-approved` 和 `--patch-out` 生成仓外候选补丁。隔离检查验证补丁可应用性和冲突，业务测试由无密钥 CI 单独运行。提交、推送、投票及合并均由维护者和平台完成。
- 已修复的意见需要新提交、通过的 CI 和处置证据。误报也需记录理由。详见[复审与处置](github.md)。使用 Ship 时保留 `ship` 命令和原历史库。
- 合并后使用同一历史库归档。后续用 `python3 -m reviewlab outcomes --help` 录入发布结果，关联事故、回退和正常样本。先校准，再用未参与调参的样本检查漏报、误报及风险误判。该模块比较基础规则和冻结的发现，不能直接重跑三路分类器，未自动采集生产数据。
