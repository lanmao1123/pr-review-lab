# 一条可核对的代码审查意见

在仓库根目录执行。Python 3.10 以上即可，不需要安装额外依赖、登录或连接模型。

```sh
python3 cr.py
python3 cr.py --json
```

## 同一个保存操作，为什么要跑三版

[教学 PR #1](https://github.com/lanmao1123/pr-review-lab/pull/1) 让一个参数在异步处理完成后写入指定工程。初始时 A、B 都是 10 mA。用户发起保存，打算将 A 改为 12 mA，随后切换到 B。验收时必须同时核对 A 和 B，只检查有参数变成 12 会漏掉错误。

| 版本 | 未切换时的 A、B | 切换后的 A、B | 结论 |
|---|---|---|---|
| [基线 527767a3](https://github.com/lanmao1123/pr-review-lab/commit/527767a36cd0aa5d063acbd59dd6caf9b5e2bad2) | 12、10 | 12、10 | 旧行为有对照 |
| [初版 557d5d2d](https://github.com/lanmao1123/pr-review-lab/commit/557d5d2d67729f27392f570ca4652e8c3305696c) | 12、10 | 10、12 | 错写到活动工程 B |
| [修复版 339ae5d2](https://github.com/lanmao1123/pr-review-lab/commit/339ae5d261fc6bcc298fc852963aafea98683dda) | 12、10 | 12、10 | 针对原始目标写入，单项复验通过 |

[评审流程](reviewlab/pipeline.py) 将四类工作分开。

1. **绑定版本。** 两个候选各有固定提交号和一份来自该版本的 diff。先核对补丁摘要，再读取 [初版模型记录](data/recorded/before.json) 和 [修复版模型记录](data/recorded/after.json)。不匹配的记录报错退出。摘要只用于检查文件是否一致，不能证明记录的来源。
2. **发现与复现。** 一条静态规则检查新增行是否用当前活动工程作为写入目标。另一条信号来自保存好的模型判断。行为对照独立于两者。程序根据已核对的固定补丁选择内置的保存逻辑，用事件循环安排切换，分别在切换和不切换时各运行两次。它不导入或执行 diff。要查看练习源码自身的行为，可以在独立的练习仓库副本中核对上表各提交后运行 `python3 exercise/verify.py`。
3. **核对反例，合并重复意见。** 如果两次结果不一致、基线失败或不切换也失败，就不能把问题归因于切换。初版三条信号指向同一处，合并为一个待修问题。修复版如果仍有模型告警，即使本项断言通过，也保留给人核对。
4. **重新评估。** 两版都要重新检查。只有初版告警与复现一致，且修复后的模型和行为对照都未发现原问题，报告才把此项标记为已解决。单项验证不能说明完整 CI、权限或其他业务场景均已通过。所有模式只产生报告，不向平台投票、发评论或执行合并。

如需用新结果复查，先读[模型接入说明](MODEL.md)。把两次调用的 JSON 结果分别保存为独立目录下的 `before.json`、`after.json`，再运行 `python3 cr.py --reviews 该目录`。请保留仓库中原始回放记录。

## 在本地观察自己的变更

对受信任的本地 Git 仓库使用同一入口。分支名换成自己已有的分支，或指定完整提交号。只统计共同祖先到候选的已提交改动，不运行项目代码。

```sh
python3 cr.py --repo ../your-repo --base main --head feature/example --json
```

可以把评审意见从已有工具导出为本地 JSON。将下例的 `base`、`head` 替换为上条命令返回的两个完整提交号，路径改为实际变更文件。每条发现需有文件名、真实变更行号、稳定的问题编号与来源。人工记录省略 `side` 时按新增行 `RIGHT` 处理，标注删除处用 `LEFT` 和旧行号。`evidence` 和 `test` 可成对提供。是否确实发生回归仍须用测试或业务记录核对。

```json
{
  "base": "BASE_SHA",
  "head": "HEAD_SHA",
  "findings": [
    {"path": "src/project/save.py", "line": 8, "issue": "wrong_target", "source": "rule"},
    {"path": "src/project/save.py", "line": 8, "issue": "wrong_target", "source": "reviewer"}
  ]
}
```

```sh
python3 cr.py --repo ../your-repo --base main --head feature/example --findings findings.json
```

版本或路径不匹配时拒绝导入。按路径、侧别、行号和问题编号聚合，保留来源、依据及复验步骤。团队模型报告还会复算当前请求摘要，详见[模型接入](TEAM_MODEL.md)。受保护路径和有待查意见的变更优先处理。可用 `--policy` 指向团队自行审核的[策略副本](TEAM.md)。本地模式没有真实测试和审批数据，外部意见一律标为待核对。退出码 0 仅表示报告生成成功，不能作为放行信号。

## 通用决策与复验

`python3 cr.py run` 和 `python3 -m reviewlab run` 使用独立的[通用策略](data/gate.json)，可读取 GitHub 或离线快照。指定 `--require-ready` 才将合并准备度映射到退出码。接入前请确认[检查可信边界和策略字段](docs/gate.md)。教学入口的 `data/policy.json` 和 `data/calibration.json` 保留原来的实验语义。

## 官方源码和本地实现的边界

下列链接固定到阅读时的提交。这里使用独立编写的 Python 标准库实现，避免要求同事预先开通模型服务。

| 官方实现 | 本练习怎样借鉴 |
|---|---|
| [PR Review Crew 的 review_pr](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/pipeline.py#L776-L832) | 分离疑点发现、证据检查、质疑、修复复验。练习复查已提交的修复，不会让模型直接改代码。 |
| [proof_rule](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/pipeline.py#L330-L354) 与 [prove_leg 和 twice](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/checks.py#L93-L146) | 对同一行为比较基线与候选，剔除不稳定的证据。官方示例会对代码副本跑测试，本地练习只运行固定的受控对照。 |
| [triage.py](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/triage.py#L434-L501) | 关键路径和未知信息影响风险分级。Crew 计算作者以外的审批人数。本仓库沿用 [SDK 示例](https://github.com/anthropics/claude-agent-sdk-python/blob/6194733ee06e0a032d1c34afaafe0363d23aeb1e/.claude/approvals.yml#L5-L55) 的参与席位口径，合资格作者可计入，两种数字不可直接比较。 |
| [Claude Code Action 的行内意见缓冲](https://github.com/anthropics/claude-code-action/blob/a1c1ca95b1c7d4bc259239f197fef687e3c00ebf/src/mcp/inline-comment-buffer.ts#L10-L48) 与 [筛选和发布流程](https://github.com/anthropics/claude-code-action/blob/a1c1ca95b1c7d4bc259239f197fef687e3c00ebf/src/entrypoints/post-buffered-inline-comments.ts#L187-L227) | 借鉴路径和位置去重、分开收集与输出。本项目按问题编号聚合，始终在本地显示。 |

[Anthropic 文章图 D](https://claude.dev/blog/our-prs-doubled-every-45-days/#the-outer-loop-checking-that-quality-holds) 讲的是单次审批与长期质量反馈。上面的开源代码是补充参考。要进一步观察规则调整是否真的改善漏判，运行 `python3 lab.py evaluate`，在另一组独立的合成样本上比较漏判和误报。
