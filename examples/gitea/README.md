# Gitea 同仓 PR 接入与验收

`ship` 和 `run` 都可使用只读 Gitea 采集器。已在本机独立的 Gitea 1.27.3 实例上验证同仓 PR、状态、复核票、撤票、行内讨论、合并后归档和预发布追溯。仅使用 Python 标准库和 Git。

## 接到现有仓库

1. 使用受信控制端维护一个本地裸仓库，包含目标分支和候选分支的完整 Git 对象。运行 ReviewLab 的代码、策略、凭据和历史库都放在被审仓库外。站点 URL、服务身份、复核名单、PR 编号和预期提交由可信事件处理器提供。请勿用候选代码提供这些设置。
2. 在控制端的密钥管理器中注入只读 `GITEA_TOKEN`。本地验收令牌使用 `read:repository`、`read:issue`、`read:user`，账号要能查看协作者权限。连接使用 HTTPS，只有数字回环地址可用 HTTP。采集器拒绝跨站跳转。
3. 在仓库外复制 `data/gate.json`，把 `reviewers` 设为允许审批的人工账号列表。空名单不计任何票。用单独的 `GITEA_STATUS_USER` 指定检查发布者，不能兼任作者或复核人。仅当作者在 `GITEA_TRUSTED_AUTHORS` 名单中且有写权限，才可能免票。建议把全部可信账号的数字 ID 固定到 `GITEA_ACCOUNT_IDS`，防止账号改名或回收后沿用信任。
4. 让独立的可信 CI 以专用身份发布检查。下方账号和编号均为占位示例。命令中的 `GITEA_SITE`、`TARGET_GIT`、`STATE`、`BASE_SHA`、`HEAD_SHA` 由可信控制端提前设置。

```sh
export GITEA_STATUS_USER=ship-ci
export GITEA_TRUSTED_AUTHORS=writer
export GITEA_ACCOUNT_IDS='{"writer":2,"linqiao":3,"zhouyu":4,"ship-ci":5}'

python3 -m reviewlab ship \
  --gitea-url "$GITEA_SITE" --gitea writer/retry-lab --pr 1 \
  --repo "$TARGET_GIT" --policy "$STATE/policy.json" \
  --expect-base "$BASE_SHA" --expect-head "$HEAD_SHA" \
  --history "$STATE/history.sqlite" --require-ready --json
```

### 检查来源约定

Gitea 的提交状态可能被多个 PR 看见。该适配器给每条检查加了一项**本项目约定**。在 head 对应的状态上，`description` 必须以 `PR#<编号> base=<完整基线SHA>` 开头，后续说明前留一个空格。例如可由可信 CI 构造以下字段。

```python
description = f"PR#{number} base={base_sha} {summary}"
```

- `context` 与策略中的检查名称匹配，默认 `ci`、`security`、`ai-review`。必须根据实际运行结果发布。把任意第三方状态直接改名会丢失来源证明。现有 CI 若没有上述前缀，结果显示为未知。
- 每个名称只看最新记录。错误账号、错误 PR、旧基线、未知状态不能算成功。检查发布者也必须在写入前验证实际检出的版本。服务账号和令牌不能下发给候选代码。
- 复核按授权名单、当前写权限、批准编号、提交号和是否作废判断。两轮读取得到一致结果后，再核对一次 PR 版本。行内问题未解决则阻断，证据缺失则等待或停止，页面不完整会报错。站点间不要混用历史库。
- `--require-ready` 下退出码 0 代表满足本地策略，1 代表未就绪，2 代表输入或采集出错。合并后用同一份历史库归档，使用当时平台新返回的基线或省略旧的预期基线。归档不会再次给出就绪。
- CLI 只读，未安装 webhook、写入状态、批准、自动合并或部署。验收中有独立的本机测试控制器发布各项真实结果，平台分支保护也独立校验。生产启用时要在提交变化、撤票、基线更新和发布前重新核对。保留原有平台保护，仓库固定两票时，工具建议零票或一票也不能直接合入。
- 不支持跨仓 fork、GitHub App 条件、未经验证的外部审批。请不要用候选分支的模型建议覆盖平台要求。这里验证了独立 AI 审查结果作为状态输入，未测试 DeepSeek 付费调用。

## 离线复现重试案例

在 ReviewLab 项目根目录执行。只会运行随项目提供的合成代码，不会创建远程 PR。

```sh
python3 -m unittest tests.test_gitea tests.test_gitea_flow -v
python3 - <<'PY'
from pathlib import Path
import shutil, subprocess, sys, tempfile

fixture = Path("examples/gitea/fixture").resolve()
for name, expected in (("base", 0), ("bug", 1), ("fix", 0)):
    with tempfile.TemporaryDirectory() as work:
        shutil.copytree(fixture / name / "payment", Path(work) / "payment")
        shutil.copy(fixture / "test_retry.py.in", Path(work) / "test_retry.py")
        result = subprocess.run([sys.executable, "-B", "-m", "unittest", "-v"], cwd=work)
        if result.returncode != expected:
            raise SystemExit(f"unexpected result for {name}")
PY
```

原版最多发三次请求，固定故障序列下只记账一次，调用方看到结果未知。候选版多发第四次请求，使用不同请求 ID，测试会报两笔账。修复版在订单内复用同一 ID。这里只验证教学网关。同一个原始问题也能在原版的其他故障顺序下复现，不能据此推定真实支付系统可直接切换幂等键。

## 在隔离验收仓验证

将三个版本按顺序作为基线、同一 PR 的首版和修复版。验收分支要求两位批准者，启用推送后撤销旧票，另将三项检查和策略状态设为必需。

| 操作 | 应看到的结果 |
| --- | --- |
| 失败版获得两张测试票 | 仍被测试失败阻断 |
| 修复后重跑所有检查 | 上一版本的票不计入，等待两张新票 |
| 两张新票后撤销一张 | 即使旧检查全绿，平台也拒绝 |
| 重新获得有效批准并完成合并 | 归档合并提交，可用 outcomes 关联测试制品 |
| 另开同提交不同目标分支的 PR | 缺少属于新 PR 的检查状态 |
| 保留未解决行内讨论或换用非受信检查账号 | 不满足策略 |

验收账户仅供测试。不要在业务分支上模拟真人批准。
