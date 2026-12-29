# 用发布结果检验审查器和风险策略

一次发布含 PR #101 和 #103。用户切换目标后发生错写，回退保存模块后恢复。只有 #101 改了保存路径，#103 修改日志排版。把事故同时记给两条 PR，会把排版变更训练成高风险。反过来，完全没有事故报告，也不足以证明 #103 是良好对照。

在仓库根目录运行 `python3 -m reviewlab outcomes demo`。这条命令不联网，不调模型，不写文件。它读取 [6 条合成 PR、3 次发布和 11 条观察记录](../examples/outcomes/history.json)，对同一批变更重新执行两份风险规则，并核对两套已保存的审查结果。预期输出如下。

| 分组与方法 | 缺陷漏报 | 缺陷误报 | 风险低估 | 风险高估 |
|---|---:|---:|---:|---:|
| 校准集，原审查与原策略 | 1 | 1 | 2 | 1 |
| 校准集，仅更改策略 | 1 | 1 | 0 | 0 |
| 校准集，再换审查器 | 0 | 0 | 0 | 0 |
| 盲测集，原审查与原策略 | 1 | 1 | 1 | 1 |
| 盲测集，候选审查与策略 | 0 | 0 | 0 | 0 |

示例的候选审查意见也是合成的。每组只有 3 个样本，适合检查计算口径和回归保护，无法据此判断真实模型优劣或减少人工复核。

## 从台账跑到盲测

下面是 macOS 或 Linux 的完整练习。保持在同一终端，输出目录通过 `mktemp` 创建。每条命令也可以用 `python3 -m reviewlab.outcomes` 作为入口。

```sh
d=$(mktemp -d)
x=examples/outcomes
python3 -m reviewlab outcomes import --input "$x/history.json" --out "$d/ledger.json"
python3 -m reviewlab outcomes trace --ledger "$d/ledger.json" --repository sample/batch-store --release v1
python3 -m reviewlab outcomes freeze --ledger "$d/ledger.json" --version synthetic-1 --out "$d/set"
```

追溯结果中，#101 的合并提交关联事故、回退和修复。三个观察支持同一个缺陷，计一次漏报。#103 单独关联完成观察后的正常记录。修复 PR #102 在 v1.1 发布，复验后没有发现缺陷，仍因改动写入路径而需要高风险复核。

先只把 [基线策略](../examples/outcomes/baseline.json) 的高风险路径从 `legacy/*` 调整为 [候选策略](../examples/outcomes/candidate.json) 中的 `storage/*`。下列命令**预期退出 1**，可单独运行。查看报告里的 `candidate.errors`，C101 仍漏掉 `wrong_target`，C103 仍误报 `truncation`。

```sh
python3 -m reviewlab outcomes evaluate --dataset "$d/set/calibration.json" \
  --baseline "$x/baseline.json" --candidate "$x/candidate.json" --out "$d/rules-only.json"
```

然后加入 [新审查器的校准结果](../examples/outcomes/calibration-review.json)。校准达标后，让持有盲测标签的复核人使用同一套规则、审查器版本和阈值，核对 [盲测结果](../examples/outcomes/blind-review.json)。

```sh
python3 -m reviewlab outcomes evaluate --dataset "$d/set/calibration.json" \
  --baseline "$x/baseline.json" --candidate "$x/candidate.json" \
  --candidate-findings "$x/calibration-review.json" --out "$d/calibration-report.json"
python3 -m reviewlab outcomes evaluate --dataset "$d/set/blind.json" \
  --baseline "$x/baseline.json" --candidate "$x/candidate.json" \
  --candidate-findings "$x/blind-review.json" --calibration "$d/calibration-report.json" \
  --out "$d/blind-report.json"
```

## 录入自己的合成批次

`import` 接受 `--report` 指定的单份已合入 JSON 报告，可重复使用该选项。也可以通过 `--input` 提供包含下表任意非空子集的 JSON 对象。追加时指定 `--ledger` 读取上一版，`--out` 需使用新路径。以下命令展示如何分批登记，文件名由操作者指定。

```sh
python3 -m reviewlab outcomes import --report merged-101.json --report merged-103.json --out first.json
python3 -m reviewlab outcomes import --ledger first.json --input release-events.json --out second.json
python3 -m reviewlab outcomes import --ledger second.json --input adjudications.json --out third.json
```

| 数组 | 记录的内容与检查 |
|---|---|
| `reports` | 从主流程 `run --out` 取得 `merged=true` 的已合并版本。按仓库、PR 号、完整 `base/head/merge_sha` 识别变更。保留 `source`、`risk`、`policy_id`、`signal_terms_id`、`change`、`review_source`、处置前 `prediction` 和标准化后的 `findings`。 |
| `releases` | 发布方给出 `repository`、`release`、UTC 时间 `published_at` 和本次交付的合并提交列表 `merges`。每个提交必须能在同一仓库找到已合并报告。 |
| `events` | 每条含全局唯一 `id`、`repository`、`release`、`observed_at`、`kind` 和脱敏 `evidence`。时间使用 `2026-01-02T12:00:00Z` 格式。事件时间不能早于发布。 |
| `cases` | 复核人填写唯一 `case_id`、`repository`、`number`、`merge_sha`、`head`、事件编号列表 `events`、事件族 `group`、分组 `split`、`reviewer`、`rationale`、`expected_findings` 和独立的 `expected_risk`。每条 PR 一次归因，可以列出多个观察。 |

结果种类包括事故 `incident`、缺陷 `defect`、回退 `rollback`、修复 `fix`、性能退化 `performance`、可靠性下降 `reliability`、灰度失败 `canary_failure`、正常对照 `normal`。若用后续修复作为证据，`release` 填**产生原缺陷的发布**，在证据中说明修复和复现结果。修复自身的发布另行登记。仅凭回退或同批上线不能认定因果关系。

每条不良结果都需要复核人确认至少一个可定位缺陷，正常对照需要明确的观察窗口与验证依据，并填写空列表。两类结果不能混作同一 PR 的最终标签。原因尚未查清时先登记事件，`trace` 会显示 `unattributed`。冻结要求每次发布都有观察结果，台账中的每份报告和每个事件均已归因，未知状态不能补成正常样本。修正归因时保留旧文件，使用修正后的完整批次另建版本。

## 版本、盲测与回归保护

- 给相同根因、修复、移植和近似重复的变更相同的 `group`。同组、同次发布或相同候选及合并提交不能跨集。每个分组都必须具备缺陷样本与正常对照。冻结时将组别、版本及两组内容摘要绑定为 `dataset_id`。
- `calibration.json` 和 `blind.json` 含标签。由独立复核人保管盲测文件和原始台账，给审查器的仅是对应的 `*.inputs.json`，其中只含版本定位与变更特征。真实复验时按这些提交号在可信环境获取对应补丁。此工具不会自动发送代码。摘要只检查一致性，无法鉴别来源或阻止有文件权限的人读取答案。查看盲测错例后若继续调整，应另留一批未见样本再验收。
- 缺省仅使用合入版本的 `live` 或 `report` 处置前预测。缺少本版原始预测或审查来源时，必须提供单独的 `--baseline-findings` 或 `--candidate-findings`。每个批次填写 `dataset_id`、`version`、`split`、`reviewer_version` 和 `results`。每行包含 `case_id`、`base`、`head`、`complete=true` 和 `findings`。每个样本恰好一行，未审查不能填成空发现。审查器或提示词变动后使用新的版本标识。
- 风险用两套策略分别运行 `gate.classify`，输入仅限原始路径、行数、警告和内容信号。变更 `signal_terms` 需要回到原始差异重新采集。未记录 `signal_terms_id` 的旧格式按无自定义提取规则处理。只改审批人数或检查名不会影响风险分类。本评估不验证审批、CI 和部署是否成功。
- 缺陷按 `issue + path + side + line` 精确匹配，`side` 缺省为 `RIGHT`。同一发现的多条来源只计一次。位置或编号错误会同时造成一条漏报和一条误报。需事先统一问题编号、位置和裁决标准。召回率的分母为人工确认的缺陷数，精确率的分母为发现数，零发现时精确率为 `null`。`false_alarm_rate` 只统计出现误报的正常对照占比。风险矩阵按 PR 统计，行是标注，列是预测，按 `low < normal < high` 判断方向。
- 通过 `--max-misses`、`--max-false-positives`、`--max-under` 和 `--max-over` 分别配置四项计数上限，默认均为零。即便总量达标，新出现的错例或更严重的风险错分仍会阻断。报告列明超限项、退步样本编号和两边的错例。修改候选后重新跑校准。盲测必须引用同数据、同策略、同审查器版本、同阈值且已达标的校准报告。
- 退出码 `0` 表示命令成功或评估达标，`1` 表示回归或超限，`2` 表示输入、版本或文件错误。报告始终保留 `adopted=false`。是否采纳新基线由维护者独立决定。程序不会修改规则、投票、合并或部署。

## 独立测试预发布

使用合并前受信评审历史归档的最终报告。拒绝未完成的分批审查和模拟通道的合并报告。教学数据是单独标记的合成台账，不提供真实发布证据。

针对单个 PR 的测试预发布，可在发布行中增加 `test_artifact` 对象。字段 `prerelease` 必须为 true，`pr` 为 PR 编号，`fix_sha` 为修复后的最终 head，`target_sha` 为实际合并提交并且是 `merges` 中唯一的一项，`sha256` 为发布制品的 64 位小写十六进制摘要。相关测试事件必须标记 `simulated: true`。未归因事件在追溯结果中单列，不能直接当作缺陷。

发布者须另行核验平台的预发布标记、标签指向、下载字节和测试环境。台账校验字段与引用的一致性，无法证明制品已上传或故障确实发生。评估结果的 `denominators` 分别给出已确认缺陷、预测缺陷、正常对照、风险分类的分母。盲测输入不包含制品、事件或归因字段。

## 处置和来源分组

同一版首次完整评审在人工处置前冻结 `prediction`，只保留 base、head、来源和定位后的发现。正常对照即使被判为误报，也要把该次预测计入分母和误报数。缺失原始预测的旧台账需单独提交完整的预测批次，不能从处置后的待办列表推断。演练的六条合成记录补充了来源和原始预测，评估集摘要随之更新，原来的问题、标签和预测结果保留。

`by_source` 按报告采集来源和事件类型分组，单独给出各组的缺陷、正常对照及风险计数和分母。合成报告始终归入 `synthetic:simulated`。对其他来源，事件标为 `simulated: true` 时为模拟，明确为 false 时为观察记录，未提供标记时为未注明。一个样本的事件类型不一致时归入 mixed，只计一次。来源是采集端声明，需核验观察证据，不能把混合或教学数据的汇总指标解释成生产表现。评估输入不包含来源分组、历史预测、人工处置或事件标签。
