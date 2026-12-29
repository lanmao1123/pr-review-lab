# 一条 PR 的全流程

评审工具放在受信任的目录，目标仓库只提供 Git 对象。工作树里的未提交修改不会参与本轮审查。CI 和安全扫描由项目现有的独立任务执行，模型可来自受信的检查服务，也可在本地预览后单次授权。

## 先验证一条完整的路径

下载源码 ZIP 后，可以直接执行以下命令。最后一条测试在临时目录创建隔离仓库，模拟删除保护、修复、补票、冲突、合并归档，以及把结果交给发布台账。不会触碰业务工程。

```sh
python3 cr.py demo
python3 cr.py outcomes demo
python3 -m unittest tests.test_flow -v
```

如果本机有教学 PR 的完整 Git 历史，还可以用同一条命令分别验证两个候选版本。下面的代码差异来自公开教学提交，审批和检查状态是[合成快照](../examples/github/before.json)。不要用于生产审批。第一条评审的退出码应为 1，第二条为 0。

```sh
d=$(mktemp -d)
python3 -m reviewlab run --repo . --snapshot examples/github/before.json --history "$d/pr.sqlite" --out "$d/before.json" --require-ready
python3 -m reviewlab run --repo . --snapshot examples/github/after.json --history "$d/pr.sqlite" --out "$d/after.json" --require-ready
```

| 输入 | 应看到的现象 |
| --- | --- |
| 初版 | CI 和 AI 审查失败。出现修复任务，禁止用多一张票抵消 |
| 修复版 | 只核对本版的检查和当前提交的真人复核，核对缺陷复现步骤 |
| 同一提交再次采集 | 状态刷新，不增加复查轮次。可以更新检查结果、驳回、批准和冲突 |
| 补交旧版本 | 指定事件 SHA 或历史库时拒绝不匹配的事件。并发写入先核对历史游标 |

## 用自己的仓库

在工具根目录执行。使用 `--github owner/repo --pr 123` 从 GitHub.com 只读采集，或用 `--snapshot` 接收其他代码平台的受信任采集结果。先核对两端提交已经存在于目标对象库中。程序不自动拉取代码。工具按完整提交号工作，不检出 PR，不运行目标仓库的测试代码或钩子。

```sh
python3 -m reviewlab run --repo ../your-repo --github owner/repo --pr 123 --policy /trusted/gate.json
python3 -m reviewlab run --repo ../your-repo --snapshot /private/pr.json --policy /trusted/gate.json --history /private/runs.sqlite --json
```

两种命令默认只显示报告，成功生成报告退出 0。加 `--require-ready` 后，只有所需证据齐全且评估为 `ready` 才退出 0。阻断、等待、已合并、已关闭或需重新评估退出 1。版本错误、输入错误、读取失败或服务异常退出 2。CI 应保留非零退出码。真正的合并还受代码平台规则约束。

- 事件触发时同时传 `--expect-base` 和 `--expect-head`，两者都使用完整提交号。用 `--base-policy .review/gate.json` 从指定的基线提交读取策略，或传维护者控制的 `--policy`。禁止从候选分支载入运行程序、检查定义或审批规则。
- 不指定策略时使用[通用缺省值](../data/gate.json)。默认 GitHub App ID 全为 `null`，未明确绑定时不能拿同名的绿色检查当证据。配置办法见 [GitHub 接入](github.md)。
- `--out` 创建新的 JSON 文件，拒绝覆盖。包含路径、版本、检查和意见，应保存在私有目录。SQLite 只供受信任的调度进程读写。按项目和来源隔离数据库，给目录设置合适的访问权限。
- 只用本地快照时，快照中的投票与检查来自调用方的声明。工具可校验格式、提交和策略，无法认证外部采集器的身份。生产环境必须把采集器及存储放在受保护的控制端，不接受候选分支上传的快照。

### 最小快照协议

参照 [after.json](../examples/github/after.json) 替换仓库、提交和真实平台状态。不要把示例中假设通过的字段照搬上线。

| 字段 | 语义 |
| --- | --- |
| `repository`、`number` | 稳定的 `owner/repo` 形式标识和正整数 PR 号。多级命名空间可在采集端映射为稳定、无碰撞的组织标识 |
| `base`、`head` | 目标和候选完整 Git SHA，必须可以在对象库中验证 |
| `author`、`author_human`、`author_trusted`、`fork` | 作者身份、是否真人、是否具有写权限、是否外部分支。未知时不计作者 |
| `checks` | 本版检查名映射到 `pass`、`fail`、`pending`、`unknown`。只有可信来源成功才传 pass |
| `approvals`、`changes_requested` | 当前版本仍有效的合资格非作者真人名单、尚未撤销的异议名单。采集端须先处理撤销、重复、权限、机器人及旧提交 |
| `unresolved_threads` | 未解决讨论数量。仅明确为 0 时满足条件，缺失或 null 等待核实 |
| `mergeable`、`draft`、`closed` | 可合并为布尔值，平台仍在计算时传 null。保留草稿和关闭状态 |
| `merged`、`merge_sha` | 仅在实际合并后传 true 和最终合并 SHA，合并前传 false 和 null |

## 版本与审批

分三步判断。先计算共同祖先到候选提交的完整风险，再检查当前检查状态和有效批准，最后列出还需要谁处理什么。

| 默认规则 | 最低参与人数 | 至少需要几名独立复核人 |
| --- | ---: | --- |
| 低风险，仅限允许的文档范围 | 0 | 受信同仓作者可为 0。外部分支、机器作者和无法确认的作者至少 1 |
| 一般变更 | 1 | 默认 1。若项目允许受信作者独自把关，可将 `min_reviews.normal` 调成 0 |
| 高风险，含关键路径、保护条件删除或超出规模阈值 | 2 | 受信作者可抵 1 席，仍需 1 位独立复核。其他作者需 2 位 |

`people` 是参与人数下限，`min_reviews` 单独控制非作者复核下限。实际需要的非作者人数取两者折算后较大值。若仓库硬性要求两位不同的非作者，将三档 `min_reviews` 都设为 2。策略可以加严平台要求，不能替平台免除必须的审批。作者、机器人、重复身份不能生成独立票，未解除的驳回优先。

可按仓库设置以下内容。修改策略后应先用历史样本[回测](outcomes.md)。

- `checks` 配置检查完整名称和受信任 App ID。用 `roles` 将 `ci`、`security`、`ai` 映射到三个不同的实际名称。其他检查默认必需。被 `proof_required` 引用的额外检查仅对命中的路径必需，例如 `{"migrations/*":"migration-rehearsal"}`。检查名也要在 checks 声明。
- `reviewers` 为空时，GitHub 采集器核实审查人写权限。显式配置时只允许名单中的真人复核。定期维护名单和账号归属。
- `low_paths` 需匹配全部文件。任一 `high_paths`、`high_signals` 或超出文件数与差异行数上限都会优先升级风险。路径为相对路径，按不区分大小写的 fnmatch 比较，星号可跨目录。若文档构建会执行内容，请收紧低风险范围。
- 内置规则识别删除常见条件的 `guard_removed`。这是风险提醒，仍需看真实语义。可在 `signal_terms` 中追加按新增或删除侧识别的字面量规则。例如加上 `{"drop_cache":{"side":"removed","paths":["src/*"],"contains":["invalidate("]}}`，再把 `drop_cache` 加入 `high_signals`。回测前需用同一提取规则采集。
- 内置扫描只做敏感文本和冲突标记预检，仍需要项目的独立安全检查。发现安全告警、冲突标记或无法完整扫描时阻断。扫描上限为 128 个文件、2 万行、单个对象 2 MiB、合计 16 MiB、单行 16,384 字符。特殊文件、二进制和超限应转到独立人工核查流程。

`--history` 开启跨版本复查。每次仍重算整条 PR 的风险和必要检查。相同版本刷新，直系更新且范围未扩大时只列出新差异的复查路径。更换基线、调整策略、扩大范围、历史改写或找不到旧提交时改为全量复查。旧提交的真人票不会自动迁移。默认第三个候选版本仍有硬阻断则停止给出自动修复建议，转维护者重评。未指定历史库时每次是独立评估。

## 模型证据

`PR_LAB_MODEL` 默认 `deepseek-flash`。在可信环境通过 `PR_LAB_BASE_URL`、`PR_LAB_API_KEY` 配置 OpenAI 兼容的 HTTPS Chat Completions 网关。不要把凭据放入仓库、报告、共享预览或聊天中。没有模型配置也能运行离线流程。

1. 使用 `python3 team_review.py --repo ../your-repo --base BASE_SHA --head HEAD_SHA` 在本地预览完整请求，核对模型、目标、差异和发送权限。[模型说明](../TEAM_MODEL.md)列出大小和内容限制。
2. 人工确认后，给本轮 `run` 增加 `--send-approved DIGEST` 才会发起一次可能计费的请求。模型不得生成批准票。未在策略中绑定独立 AI 检查来源时，本轮验证成功的直接响应可以填补未知的模型检查。已有失败和待执行状态不会被覆盖。
3. 导入已保存的团队意见用 `--review-report`。摘要只证明请求匹配，导入报告不能提供绿色放行结论。已知阻断意见独立保存在历史记录中，候选或目标提交变化、导入空列表、同版模型返回空结果均不会自动关闭。相同提交、策略和模型请求摘要的直接结果可从受信私有历史库复用，更新版本后重新核对。

## 修复助手

遇到 CI 失败、审查意见或冲突，`run` 会给出修复任务。已有候选补丁时，先在独立 Git 索引和临时对象库中检查，省略 `--patch` 可只看冲突文件。

```sh
python3 -m reviewlab steward --repo ../your-repo --base BASE_SHA --head HEAD_SHA --patch /private/candidate.patch
```

也可以先用 `run --out` 保存阻断报告，再为模型准备修复请求。只提供脱敏后的失败断言，无需上传整份 CI 日志。对于冲突，工具同时附上共同祖先以来目标侧与候选侧重叠文件的差异。

```sh
python3 -m reviewlab suggest --repo ../your-repo --report /private/blocked.json --diagnosis "切换后旧回执不得清空新草稿"
```

检查预览后，在同一命令后添加 `--send-approved DIGEST --patch-out /private/fix.patch`。修复与审查分别确认。只有能应用于指定候选、范围未超出当前差异且没有剩余合并冲突的补丁才写到指定新文件。候选文件需要人工阅读、运行原失败测试和新一轮 CI。补丁可应用只能证明文本和合并检查通过。工具不修改用户工作树，不批准、不推送、不合并。

## 从合并记录到下一次回测

同一历史库收到已合并版本后，保留合入前该候选的证据，补上平台实际合并号。以 `--out` 保存结果，用 `python3 -m reviewlab outcomes import --report merged.json --out ledger.json` 导入。再登记发布版本、线上观察和人工归因。只有校准、盲测达标并经维护者决定后，才在受保护基线上升级策略。见[完整流程](outcomes.md)。

## 历史意见和重审

使用同一个受信历史库。新提交到来时仍会重算完整风险，只有直系、小范围更新才缩小人工复核路径。GitHub 标题、正文及目标分支名等形成意图摘要。摘要变化触发全量复核，不尝试让模型自行认定意图未变。同一 head 修改目标、策略或意图后，采集当时可见的批准全部失效。随后需有更新的独立审查编号。缺少编号的同版旧票始终不计。快照可用 `intent_id`（64 位十六进制）、`approval_ids`（已核验的账号到唯一正整数审查编号）、`seen_review_ids`（资格筛选前的全部审查编号）、`unresolved_threads`（未解决讨论数，未知为 null）提供这些事实。历史库以已见编号上界淘汰旧票，后来获得权限不能复活原票。离线采集器负责保证编号时序及完整性。未知 fork 不能获得作者席位。

需要处置意见时，先核对当前报告的发现、原始提交、复现步骤和测试。维护者在独立私有文件中记录如下内容，将占位符换成最新报告的对应值。

```json
{"binding":"CURRENT_DISPOSITION_BINDING","items":[{"id":"FINDING_ID","decision":"fixed","evidence":"复验命令、断言结果及证据编号"}]}
```

同一条 `run` 命令带上 `--disposition FILE`，仍指定历史库。修复需要新 head 和当前 CI 通过，误报用 `false_positive` 并填写可核实的反证。处置与审查分两次执行，不能向模型索取处置决定。文字证据及私有文件权限由可信操作人负责，绑定只检查一致性。处置不会投票或覆盖失败检查。报告保留历史处置和当前未解决项。单纯读取相同缓存不能重开已核实的误报，新的直接发现仍需处理。

## 大变更分批

在受保护的工具安装配置 [模型服务](../TEAM_MODEL.md)。授权流程使用固定 SHA 和独立的本地目录。不要让被审代码接触模型密钥。下面命令只生成预览。

```sh
python3 -m reviewlab run --repo TARGET --snapshot TRUSTED_SNAPSHOT --policy TRUSTED_POLICY \
  --expect-base BASE_SHA --expect-head HEAD_SHA --batch-preview --out NEW_PRIVATE_PREVIEW
```

可换用 `--github OWNER/REPO --pr NUMBER --use-gh`。预览文件包含实际请求体和计划摘要，标准输出为 Markdown，`--json` 改为不含请求体的清单。服务地址仅以摘要绑定。清单列出每批文件、行号区间、策略、模型、请求字节摘要及未覆盖原因。先做逐文件明细，再以真实变更节选补充跨文件核对。节选以文件名相近的实现和测试为优先，每个文件最多 12 个片段。范围数组依次记录侧别符号、真实行号、字符起点和长度，无法覆盖所有调用关系。敏感或异常路径仅留下摘要。按目录、文件、hunk、行逐级拆分，仍过长时按字符偏移分段。重命名记作删旧增新。每批最多 12 个文件、400 行变更、32 KiB 补丁及位置数据。全局门禁的文件数、行长度等限制仍然生效。特殊文件、敏感内容、无可定位行和不完整数据不得作为通过结果。

仅由操作人核对所有批次的费用、范围、网关、提示和内容后，把预览选项改为 `--batch-approved CONFIRMED_DIGEST --batch-cache PRIVATE_DIR --history PRIVATE_DB --out NEW_REPORT`。发送在受信版本执行，缓存目录必须独占且在目标仓库外。仅在独立受信安装中使用 `batches.ProviderSession`，固定调用实际服务，要求响应明确返回 `finish_reason=stop`。使用 `batches.Session` 的可注入发送函数只用于模拟。来源绑定到计划、批次摘要、缓存与报告，模拟和缺少来源的旧缓存不能供实发采信。超时或解析失败停止发送，返回失败和未执行清单，独立复核后可以用相同预览摘要重跑。相同批次成功记录可复用，历史已知问题继续阻断。缓存校验无法认证目录写入者，严禁导入候选提供的缓存或历史库。仅查看历史不能恢复模型通过结论。更新版本、策略、模型、提示、网关或意图必须重新预览。
