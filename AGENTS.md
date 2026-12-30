# 维护说明

- Python 3.10+，标准库。入口为 lab.py，策略评估与只读 Git 采集位于 reviewlab/，合成数据与公开快照分开维护。
- 变更规则时同时核对 data/policy.json、data/calibration.json、边界用例、回放与 README。禁止把离线推演展示成托管服务执行结果。
- 本地验证执行 python3 -m unittest discover -v 和 python3 lab.py demo。默认数据的 python3 lab.py evaluate --require-baseline 预期返回 1，保留单位错配的漏判教学案例。
- 仅使用合成或公开数据。不要在此处添加真实团队对话、个人姓名、私有仓库地址、密钥、真实业务补丁或工作流自动开关。
- 不得自动批准、推送、合并或调用付费模型。原生观察示例留在 examples/，变更真实仓库规则要由相应维护者明确授权。

## 2026-12-28

- `cr.py` 是默认离线复验入口，`team_review.py` 对真实仓库先做只读预览。严禁自动确认预览摘要或用模型意见代替审批。
- 不将用户代码、模型地址、真实密钥、私有审查报告提交到仓库。data/recorded 只收录公开教学 PR 的固定结果。
- 回归时同时运行 `python3 cr.py` 和 `python3 -m unittest discover -v`。固定补丁版本与模型记录必须一致，不可忽略摘要不匹配。

## 2026-12-29

- 通用入口为 `python3 -m reviewlab` 或 `python3 cr.py run`，策略在 `data/gate.json`。保留原来的教学入口和独立的校准基线。改动通用流程后追加运行 `python3 -m reviewlab demo` 与 `python3 -m reviewlab outcomes demo`。
- GitHub 和 Gitea 适配器只读，其他平台接入受信快照。候选代码和候选策略不得在持有凭据的控制进程执行。外部报告只补充发现，不能充当有效批准。修复预览独立确认，使用临时对象库检查，不回写目标仓库。CI 模板只放在 examples 下。
- 仅将合成案例纳入测试。用户仓库快照、SQLite 历史、候选补丁、线上归因、真实模型配置和私有报告不得提交。外循环的校准、盲测与采纳相互独立。

- 本仓自检使用 `.github/workflows/self-verify.yml`，消费方模板保留在 examples。提交前用 `python3 -m tools.self_verify` 检查暂存区。push 的 head 与 PR 的临时合并结果分别核对，不能混用。安全规则变更同时验证本地门禁和外发预检。

- GitHub Actions 使用单独可信策略绑定事件、工作流及实际检出证据。通用默认策略不预置 App。多批次预览保存在仓外，只有可信操作者能维护缓存、历史和处置文件。回归覆盖 tests.test_actions、tests.test_batches、tests.test_flow。

## 2026-12-30

- Ship 的三份请求须先预览再按摘要授权，发现证据和中断状态写入独立历史库。保留上游许可及 third_party/anthropic/NOTICE.md。复验 python3 -m reviewlab ship-demo 和 tests.test_ship、tests.test_ship_risk。
- 改动自检工作流要同步审核 examples/github/self-gate.json 的可信对象。消费方模板位于 examples/ship，不给候选代码写权限或模型凭据。

- 2026-12-30 在隔离的 Gitea 1.27.3 验收。PR 的 review_comments 包含文字审批，行内讨论按各 review 的 comments_count 与 resolver 核对。状态绑定受信账号、head、PR 和 base。用 python3 -m unittest tests.test_gitea tests.test_gitea_flow 复验。接入说明见 examples/gitea/README.md，ready 不能替代分支保护。
