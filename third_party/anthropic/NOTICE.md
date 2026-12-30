# Anthropic 示例代码与提示词归属

ReviewLab Ship 是社区独立实现。以下材料来自 Anthropic 的 [claude-quickstarts / pr-review-crew](https://github.com/anthropics/claude-quickstarts/tree/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew)，固定提交 `9089c6a3c9cee90dcc882aacad5a7b79589d890d`，采用 [MIT 许可](LICENSE)。Copyright (c) 2023 Anthropic。其余 ReviewLab 代码参见[仓库许可](../../LICENSE)。

| 本仓文件 | 上游路径 | 复用及改动 |
| --- | --- | --- |
| [ship_risk.py](../../reviewlab/ship_risk.py) | [triage.py](https://github.com/anthropics/claude-quickstarts/blob/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/triage.py#L477-L486) | 复用 approvers 函数，改写关键路径匹配、文档判断和风险升级规则。沿用本仓 normal 命名。 |
| [find.md](../../reviewlab/prompts/find.md) | prompts/find.md | 节选触发条件和检查范围，去掉 shell、文件写入和运行测试的假设。 |
| [contract.md](../../reviewlab/prompts/contract.md) | prompts/skeptic.md | 将有测试证据后的评分标准改为独立的契约检查，未运行测试时不声称已证实。 |
| [triage.md](../../reviewlab/prompts/triage.md) | prompts/triage.md | 复用五种影响和判断原则，限定为补丁输入及 JSON 输出。 |
| [repair.md](../../reviewlab/prompts/repair.md) | prompts/patch.md | 节选根因修复原则，与现有受限补丁建议流程组合。 |

提示词均可在[固定上游目录](https://github.com/anthropics/claude-quickstarts/tree/9089c6a3c9cee90dcc882aacad5a7b79589d890d/pr-review-crew/prompts)核对。Claude Ship 是 Anthropic 的产品，以上来源为公开教学示例。此项目不包含托管服务的内部代码、生产配置或私有评估数据。
