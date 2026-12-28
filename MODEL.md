# 用 OpenAI 兼容模型复核保存操作

这是一项可选的联网练习。两份合成补丁都在保存期间等待，因此用户可能在等待结束前切换工程。模型只收到同一个业务要求和当轮补丁，不会收到正确答案、轮次标签、工作区或其他 PR 内容。练习只显示建议，不写回任何平台。

## 先预览，再决定是否联网

在仓库根目录运行下面两条命令。无需账号，也不会联网。

```sh
python3 lab.py model --case before --preview
python3 lab.py model --case after --preview --json
```

可直接对照 [before.diff](examples/before.diff) 和 [after.diff](examples/after.diff)。程序核对固定补丁的完整性，不接受其他文件路径。JSON 预览的 `request` 为将要发送的请求体，不包含请求头。

## 连接自己的服务

仅使用获准接收教学补丁的 HTTPS 服务。在系统或团队密钥管理器中设置以下变量，避免将真实值写入代码、终端历史或共享文档。

| 变量 | 用途 |
|---|---|
| `PR_LAB_BASE_URL` | 必填。兼容服务的 API 根路径，包含服务要求的版本前缀。程序自动追加 `/chat/completions`，已有该后缀则复用。地址中不得带账号、查询参数或片段。 |
| `PR_LAB_MODEL` | 可选，默认 `deepseek-flash`。按服务提供的模型名称设置。 |
| `PR_LAB_API_KEY` | 通过密钥管理器注入。交互终端也可留空，在本地按提示安全输入。非交互调用必须提前配置。 |

确认服务、用量与数据保留要求后，再分别运行。每条命令向所选接口发送一次请求，可能产生费用。禁用重定向和自动重试，输出上限 2048 tokens，超时设置 75 秒。模型不会获得可执行工具。

```sh
python3 lab.py model --case before --send-example --json
python3 lab.py model --case after --send-example --json
```

去掉 `--json` 可阅读中文。成功时 JSON 包含 `case`、`model`、`diff_sha256`（补丁 UTF-8 文本统一 LF 换行后的摘要）、`observe_only`、`risk`、`reason` 和 `test`。接口失败、补丁不符或结果结构异常时返回非零退出码，程序丢弃原始服务响应。API 密钥仅放在鉴权头中。请勿记录请求头。

## 如何核对结论

- `wrong_target` 表示模型发现可能写错工程的路径。
- `no_finding` 表示模型没有发现该类风险。仍需查看测试结果。
- `uncertain` 表示现有材料不足，应保留人工核对。

固定工程 A 和 B 的初始值均为 10 mA。开始将 A 改为 12 mA，等待期间切换至 B。应分别核实 A 为 12 mA，B 仍为 10 mA。检查模型提供的 `reason` 是否能定位代码，`test` 是否能复现时序，最后自行运行测试。模型输出可能变化，任何判断都不会产生审批票或改变合并规则。

离线测试使用接口替身，执行 `python3 -m unittest tests.test_model -v` 不产生模型费用。
