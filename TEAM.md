# 把练习带到现有团队

先选一个已经完成评审的历史变更。将实验仓库和业务仓库分开放，保留原有审批门槛。第一次只比较结果，检查机器和人在哪些地方看法不同。

## 1. 用本地 Git 对照真实变更

以下命令在实验仓库执行。把 `../your-repo` 换成受信本地仓库路径，把 `main` 和 `feature/example` 换成本地已有分支或提交 SHA。建议使用 Git 2.31 或更高版本。

```sh
python3 lab.py check --repo ../your-repo --base main --head feature/example
```

不传 `--head` 时选择对方仓库的 HEAD。不要在不受信的仓库执行任何本地工具。这里仅比较共同祖先到候选版本的已提交变更，读路径、文件模式与增删行数，不读取工作区改动、不切分支、不主动拉取、不执行项目代码。重命名按删除旧路径和增加新路径计数，两边都检查，数量可能高于代码托管平台。

三个信号初始均为未知。确认候选 SHA 与证据一致后，复制输出中的完整 SHA，固定本轮候选版本再复核。可以用 `--json` 取得完整 SHA。以下示例省略了真实哈希，应先替换占位符。

```sh
python3 lab.py check --repo ../your-repo --base BASE_SHA --head HEAD_SHA --author writer --review pass --ci pass --json
```

| 参数 | 值和责任 |
|---|---|
| `--author` | `writer` 指有写权限的真人。外部作者填 `external`，机器人填 `bot`，不确定填 `unknown` |
| `--review` | 与候选提交对应的 AI 代码审查结果，可填 `pass`、`fail` 或 `unknown` |
| `--ci` | 全部必要 CI 检查的综合结果，缺失或未结束填 `unknown`，失败填 `fail` |
| `--proof` | 证据标签，可重复。提交变化后逐项复核，避免复用旧版结论 |

JSON 中 `observe_only` 恒为真。`eligible_in_simulation` 只表示输入满足本地推演条件。`manual_review` 表示需保留人工复核。输出可能包含内部路径，分享前脱敏。

输入错误或仓库不可读时退出码为 2。正常输出返回 0，包括保留两人复核的建议。不要把退出码 0 当成审批票或合并条件。

## 2. 把高风险路径写进策略

复制 [data/policy.json](data/policy.json) 为 `team.local.json`。从受信版本读取策略，不允许待评审代码决定自己的风险等级。以下命令不会读取业务代码。

```sh
python3 lab.py simulate --policy team.local.json --path billing/charge.py
```

- `max_files` 和 `max_lines` 是允许值的上限，行数等于新增加删除。
- `protected_names` 逐个匹配路径分段，`.github` 可覆盖任意层级的同名目录。
- `protected_globs` 使用 Python `fnmatchcase`，区分大小写，星号可以匹配斜杠。按仓库相对路径填写，例如 `billing/*` 和 `*/migrations/*`。根目录的 `migrations/*` 单独填写。
- `proof_required` 由路径模式映射到一个证据名。每条匹配规则都要满足。同一模式需要多项证据时，定义一个经核验的组合标签，或使用多个可匹配的模式。

二进制、可执行文件、符号链接、子模块、空差异、作者资格不明或缺少必要证据时，保留人工判断。这里的路径匹配不解析原生 YAML，也无法自动识别所有业务影响。

## 3. 用历史结果验证策略

从事故、回退、修复和普通变更各取样。将设计规则用的样本与最终评估样本分开。由团队标注哪些变更当时本应额外请人关注，避免仅按 AI 是否提出意见给样本打标签。

参考 [data/evaluation.json](data/evaluation.json) 建立本地 `cases.local.json`。列表中每项包含唯一 `id`、一个代表路径 `path`、人工标签 `needs_attention`、已验证证据列表 `proof` 和原因 `why`。至少一项应加强复核，一项为普通变更。练习固定每例改动为一个文件、12 行、有写权限的真人、审查和 CI 通过，只隔离观察路径与证据规则的影响。

复制 [data/calibration.json](data/calibration.json) 为 `more.local.json`，增加证据匹配规则。原有证据不会被静默替换。

```sh
python3 lab.py evaluate --dataset cases.local.json --policy team.local.json --calibration more.local.json --json
python3 lab.py evaluate --require-baseline
```

第二条命令在默认教学样本中有意返回 1，表示校准后仍有漏判。它只检查实验中的零漏判目标，不能证明任何项目能安全降低审核要求。误报要单独观察。

## 4. 试行一轮后再决定

每周回看漏判与误报，分别计算检查就绪至人工接手的等待、实际人工复核投入、发布后缺陷与回退。不能用排队时间估计实际阅读工时。遇到新问题，先复现并补一条失败测试，再用另一批样本检验新策略，最后由团队决定是否调整流程。
