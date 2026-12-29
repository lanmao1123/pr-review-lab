# 用自己的模型审查 PR 和复查修复

在本仓库根目录运行命令。需要 Python 3.10+、Git 和受信任的本地仓库。只要分支或提交已在本机，来自 GitHub、Gitea、GitLab 等平台的变更都能使用同一入口。程序不会签出分支、联网拉取提交或运行目标项目的代码。

## 1. 在本地检查审查范围

将 `../your-repo` 和分支名换成实际值。省略 `--head` 时使用目标仓库的 HEAD。

```sh
python3 team_review.py --repo ../your-repo --base main --head feature/example
```

默认不联网，无需密钥。预览包含双方提交号、唯一共同祖先、模型提示和完整补丁。范围是共同祖先到候选提交之间的变更，保留删除行和上下文，不含未提交的工作区内容。加 `--json` 可查看请求体。预览含源码，请勿输出到共享日志。

| 补丁位置 | 模型可引用的行号 |
|---|---|
| `LEFT` | `deleted_lines` 中的旧文件行号，适用于删除校验、整文件删除等情形 |
| `RIGHT` | `added_lines` 中的新文件行号，适用于新增代码或替换后的实现 |

有删除时，每条意见必须写明 `side`。例如旧第 8 行的校验被替换，`LEFT:8` 与 `RIGHT:8` 分开记录。纯新增保留原请求格式，缺省侧为 `RIGHT`。上下文行不能作为问题位置。

## 2. 选择网关和模型

使用受信任的、兼容 OpenAI Chat Completions 的 HTTPS 服务。示例中 `.invalid` 是不可用的占位域名。使用对应环境变量可以让预览、发送、离线复核和本地导入保持同一配置。

| 环境变量 | 单次命令行覆盖 | 作用 |
|---|---|---|
| `PR_LAB_BASE_URL` | `--base-url` | 服务根路径，含需要的版本前缀。自动追加 `/chat/completions`，已有后缀则复用。不含凭据、查询参数或片段 |
| `PR_LAB_MODEL` | `--model` | 网关中的模型标识，默认沿用 `deepseek-flash` |
| `PR_LAB_TOKEN_FIELD` | `--token-field` | 默认使用 `max_tokens`，网关要求时可显式改为 `max_completion_tokens`。只发送其中一项，上限 2048 |
| `PR_LAB_API_KEY` | 无 | 仅发送时使用。交互终端可按提示安全输入，非交互环境由密钥管理器注入 |

```sh
export PR_LAB_BASE_URL='https://your-endpoint.invalid/v1'
export PR_LAB_MODEL='team/example-model'
python3 team_review.py --repo ../your-repo --base main --head feature/example
```

PowerShell 用 `$env:PR_LAB_BASE_URL = "https://your-endpoint.invalid/v1"` 设置变量，其他变量同理。不要把密钥放进命令参数或仓库。临时切换模型时，可在以上命令后添加 `--model team/another-model --token-field max_completion_tokens`，后续发送和复核也要使用相同选项。更换服务前请确认当前密钥属于该服务。

## 3. 人工确认后发送一次

仅在团队允许外发、本人确认费用和内容后执行。检查完整路径、补丁、行号、模型、提示和目标服务，特别留意项目名称、客户信息、内网地址及版权限制。自动筛查无法确认全部风险。有疑虑可直接使用 [cr.py 的本地观察](CR_DESIGN.md)。

将预览末行的 64 位请求摘要手动替换到下方占位处。请使用仓库外未占用的文件，避免覆盖旧报告。不要用脚本自动把摘要转为发送授权。

```sh
python3 team_review.py --repo ../your-repo --base main --head feature/example --send-approved REPLACE_WITH_DIGEST --json > ../review-result.json
```

程序重读提交并复算摘要，只有精确匹配才读取密钥并发送一次。摘要绑定服务地址、完整请求体、基线、候选和共同祖先，不含认证头。提交、提示、模型、参数或目标改变后须重新预览。相同摘要可复用，每次执行发送命令都可能计费。请求采用非流式响应，75 秒超时，不跟随重定向或自动重试。

## 4. 离线核对和导入报告

保持原网关、模型及参数配置，无需密钥。先核对模型报告，再用本地策略查看优先级。

```sh
python3 team_review.py --repo ../your-repo --base main --head feature/example --verify-report ../review-result.json
python3 cr.py --repo ../your-repo --base main --head feature/example --findings ../review-result.json --json
```

程序核对提交、共同祖先、请求摘要、模型与逐条意见。每条需含可定位的文件和变更行、问题编号 `issue`、依据 `evidence`、测试建议 `test` 和匹配的来源 `source`。相同位置和问题有不同依据或测试时，本地汇总保留每条 `details`。请核对触发条件并实际验证断言，不要直接执行响应中的文字。

Python 调用 `reviewlab.team_model.verify_report(repo, base, head, report)` 时，传入解析后的团队报告字典和期望的版本。成功返回带 `side` 的意见列表，失败抛出 `ValueError`。**摘要只能绑定请求，不能证明报告来自模型，也不能防止有人修改格式合法的意见或删空列表。** 导入、复核成功或空列表均不产生批准票，不能替代 CI、实际测试或人工审批。

历史教学记录没有公开服务地址，仅允许 [离线观察命令](VALIDATION.md) 在原提交上回放内容完全匹配的两份固定记录。通用报告验证没有这项例外。只有主线的副本可以直接用 `python3 cr.py` 查看教学回放。

## 5. 修改后重新审查

先提交修复，再用相同目标分支和新的候选提交重新预览整个 PR。核对新摘要后才能重新调用，保存为另一个文件。旧报告不能导入新版本。逐项比较旧问题的触发条件、修复和实测断言，问题没有再次出现仍需复核。

若只想看后续改动，且上次候选是新候选的祖先，可改用上次候选的完整提交号作为 `--base`。增量报告仅覆盖这个差异，不能替代目标分支到当前候选的完整报告。变基或改写历史后，请重新核对共同祖先并使用完整 PR 范围。

## 限制与失败处理

- 每次模型请求限 1 至 12 个普通文本文件、1 至 400 行增删，补丁和行号的序列化内容至多 32 KiB。二进制、可执行文件、链接、子模块或超限变更转人工复核，不截断后继续发送。
- 常见敏感路径、凭据格式、异常控制字符都会触发拦截。删除的内容同样会发送，也要检查。误报时请转人工复核。
- 最多接收 8 条意见。无效格式、截断、无效位置、可疑敏感内容或服务失败都会导致非零退出。失败不能记成空结果。
- 基于补丁的模型审查不能覆盖完整项目行为。工具不发评论、不投票、不合并，也不会修改平台审批规则。
