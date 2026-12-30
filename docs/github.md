# 从 GitHub.com 读取 PR 快照

`reviewlab.github.fetch_snapshot(repository, number, policy)` 用 GitHub REST API 观察一条 PR。默认 REST 客户端只发送 GET 请求，不下载或执行补丁，不发评论、不投票、不合并。快照供本地评估使用。即使本地条件全部满足，仍应由托管平台执行实际分支保护和审批规则。

## 先离线验证

在仓库根目录运行以下命令。测试在 HTTP 客户端处拦截请求，使用合成响应，无需令牌。

```sh
python3 -m unittest tests.test_github -v
```

## 接入准备

从受保护的本地目录读取工具和策略。不要在带有令牌的进程里运行待评审分支中的代码，也不要从 PR 正文、分支上的配置或检查输出加载规则。

- 仅访问 `https://api.github.com`。优先从环境读取 `GH_TOKEN`，其次读取 `GITHUB_TOKEN`。通过团队密钥管理器注入，只授予目标仓库的读取权限。省略令牌时只读公开资源，跳过需要认证的协作者权限查询。此时作者不计入人数，仅明确配置的复核名单可计票。
- 需要读取 [Pull requests 和 reviews](https://docs.github.com/en/rest/pulls/reviews#list-reviews-for-a-pull-request)、[Checks](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference) 和 [Metadata](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user)。私有仓库优先使用只读 GitHub App 安装令牌。不要把凭据写入命令、仓库或报告。
- 在受信任的 [策略](../data/gate.json) 副本中，将 `checks` 的键替换为实际 Check Run 的完整名称，值填入已核实的正整数 `app.id`。更名后同步调整 `roles`、`proof_required` 中对应的引用。示例中的 `null` 表示未绑定来源，GitHub 快照始终将该项记作 `unknown`。
- `reviewers` 非空时只计名单内账号的批准。列表为空时逐一查询批准人的仓库权限，只有 `permission` 为 `write` 或 `admin` 才计票。GitHub 将维护者权限映射为 `write`。名单按登录名匹配，账号改名或归属变更后应重新核对。

下方为会联网的 Python 接入示例。使用受信任的工具副本，在仓库根目录调用。替换占位仓库、编号和策略路径。访问失败抛出 `GitHubError`，调用方应终止当前评估。

```python
from reviewlab.gate import read_policy
from reviewlab.github import fetch_snapshot

policy = read_policy("../trusted-policy.json")
snapshot = fetch_snapshot("example-org/example-repo", 42, policy)
print(snapshot["head"], snapshot["checks"])
```

## 如何解释结果

| 字段 | 判断方式 |
| --- | --- |
| `base`、`head` | 在采集前后各读取一次 PR。仓库、编号、作者、分支及提交、草稿或关闭状态、合并结果和 PR 更新时间须一致。 |
| `author_human` | 只表示平台类型是 `User` 且登录名不以 `[bot]` 结尾。普通用户类型的服务账号仍需团队识别。 |
| `author_trusted`、`fork` | 需另查作者在目标仓库的写权限。作者权限查询返回 403 或 404 时按不可信处理。分支来自其他仓库或来源未知时 `fork=true`。作者从不获得批准票。 |
| `approvals` | [审查记录](https://docs.github.com/en/rest/pulls/reviews#list-reviews-for-a-pull-request)按时间正序处理，使用账号 ID 去重，登录名统一小写。批准必须针对当前 `head`，排除作者、机器人及不合资格者。普通评论和未提交的审查不改变投票。 |
| `changes_requested` | 所有非作者、非机器人的未解除驳回均保留，包括名单外账号和旧版本的驳回。推送新提交、补充评论不会清除异议。该人对当前版本重新批准，或出现对应的后续 `DISMISSED` 才清除。 |
| `checks` | 仅采集目标仓库在当前 `head` 上的 Check Runs。精确同名记录唯一、数字 App ID 匹配、`head_sha` 一致且 `completed/success` 才为 `pass`。失败、取消、超时等为 `fail`，排队或运行中为 `pending`。缺失、来源未绑定或不符、重跑后出现同名多条、跳过、过期和中性结论都为 `unknown`。 |
| `mergeable`、`merge_sha` | [GitHub 的可合并状态](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)为 `null` 时仍待计算。`true` 仅说明 Git 能合并，平台仍可能禁止操作。只有 `merged=true` 才记录实际合并结果，合并前仅用测试 SHA 复核工作流，不作为合并结果。 |

## 上线前要核对的边界

**应用身份无法证明具体执行了哪一份工作流。** 多个 GitHub Actions 工作流可以使用同一 App ID，也可能定义同名任务。若 PR 可修改工作流，即使只看到一条同名成功记录，也可能来自未受信任的任务。生产环境建议使用独立、受控的 GitHub App 上报检查，由平台强制执行受保护的工作流及分支规则，并核实实际检出的提交和检查范围。不要仅凭公共 App ID 和任务名放行。

[GitHub Actions 的 `pull_request` 事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#how-the-merge-branch-affects-your-workflow)默认检出临时合并分支。如果检查只出现在测试合并提交上，当前 `head` 的检查仍为 `unknown`。旧式 Commit Status 同样不会被用来补足 Check Run。反过来，`head` 上通过的检查也不能证明已测试当前目标分支与候选提交的合并结果。

每次请求设置 15 秒超时，单页上限 8 MiB。每类列表最多读取 10 页，每页 100 条，整次采集最多 60 个请求。只读取分页标记并自行构造下一页地址，拒绝 HTTP 重定向。另查[检查套件总数](https://docs.github.com/en/rest/checks/suites#list-check-suites-for-a-git-reference)，超过 1000 个套件时停止，避免只看到最近一部分检查。分页异常、限额、审查人权限查询失败或版本变动时丢弃本次快照，不自动重试，不沿用旧结果。

GitHub 多个接口之间没有原子快照保证。采集期间仍可能发生不改变提交号的投票、权限或检查变化。最终合并前请在平台复核最新状态，避免使用历史报告作授权依据。

## 在本机读取指定 PR

从受信任的工具根目录运行，先确认对象库包含平台返回的两个提交。以下命令只读公开教学 PR 的当前状态，结果随平台变化。

```sh
python3 -m reviewlab run --repo . --github lanmao1123/pr-review-lab --pr 1
```

若使用源码 ZIP，请把 `--repo .` 换成已有完整历史和候选提交的本地克隆路径。配置 `--history` 才会跨运行记录复查范围、轮数和模型请求摘要。默认没有持久化。

## 把模板接入一个独立仓库

[工作流模板](../examples/github/reviewlab.yml)放在 examples 中，安装前不会运行。先在测试仓观察，再决定是否设为必需检查。

1. 在自己的公开工具仓维护审核过的版本，记下包含这套通用入口的完整提交号。在接入仓配置 Actions 变量 `REVIEWLAB_REPOSITORY` 为工具仓的 `owner/repo`，配置 `REVIEWLAB_SHA` 为已确认的 40 位提交号。工具仓无需拿到业务仓的内容或令牌。
2. 将[策略](../data/gate.json)的副本放在受保护基线的 `.review/gate.json`。绑定实际的检查名称和可信 App ID，核对真人要求与受保护分支的规则。模板依赖项目已有的 CI、安全扫描和 AI 检查，不会直接调用付费模型。
3. 由维护者将示例放入接入仓的 `.github/workflows/reviewlab.yml`。它在 GitHub 托管的临时环境读取指定提交，只检出固定的公开工具版本。业务仓以裸对象库读取，候选分支不会检出或运行。仅使用只读令牌，不配置模型密钥。
4. PR 新建、更新、重开、草稿状态变化，以及审批、编辑或撤销会重新检查。输入事件和实时版本不一致时本轮失败。检查结果显示在 Job Summary。当前模板每次全量核对，不跨运行保存历史。若其他任务尚未结束，请在它们完成后重新运行本次 PR 对应的检查。手动输入 PR 编号的 dispatch 仅供复验，不能把其结果当作另一 SHA 的必需检查。
5. 实测故意失败的 CI、同名错误来源、旧提交批准、缺少一票、冲突和修复后复查。将模板与策略交给专门维护者审核。来自 PR 的工作流本身可能被改写，不建议仅靠该模板作强制安全边界。有此要求时请在独立可信控制端运行同一 CLI，配合平台原生分支保护。若使用合并队列，还要在合并组上独立验证最终集成结果。

模板不启用特权事件，也不会把公开 PR 交给开发机常驻 runner。参考 [GitHub Actions 安全使用](https://docs.github.com/en/actions/reference/security/secure-use) 和 [受保护分支](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)。

## ReviewLab 自身的检查

本项目单独启用 [self-verify.yml](../.github/workflows/self-verify.yml)，仅在本公开实验仓的 GitHub 托管 runner 上运行。消费方示例仍只在 examples 下。两个任务只读 contents，固定 [checkout 提交](https://github.com/actions/checkout/commit/3d3c42e5aac5ba805825da76410c181273ba90b1)，不保留 Git 凭据，不访问付费模型，不发布评论或批准。运行待测代码的任务不接收模型或平台写入凭据。

| 事件 | 检查名 | 日志中可核对的对象 |
| --- | --- | --- |
| 向 `feat/portable-review-workflow` 或 `verify/**` 推送 | `ci`、`security` | 检出的提交等于事件 after 和 GITHUB_SHA。单独的 push 无法确定 PR 的目标分支 |
| 面向 main 或 `verify/**` 的普通 PR | `ci-merge`、`security-merge` | 检出的临时合并提交等于 GITHUB_SHA。按顺序验证两个父提交为 base、head，另算唯一 merge_base |

PR 临时合并提交不能当作最终合并记录。参见 [GitHub 事件语义](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request)。规则接入时还须核对工作流来源、事件、执行对象、实际运行步骤和本轮 PR 版本。自检本身会随候选修改，不能用它证明候选工作流可信。

在 Git 仓库根目录运行 `python3 -m tools.self_verify` 检查暂存区的全部对象。子目录调用会失败，避免漏扫同级文件。未暂存文件不在这个命令的范围内。在干净的 Actions 检出中，暂存区对应被测提交。扫描包含测试和文档，输出按类别聚合，拒绝非常规文件、非 UTF-8、超限输入、疑似凭据、未审查的依赖声明和若干危险 Python 调用。只探测静态语法和已知模式，不做完整数据流分析，无法识别所有动态调用或凭据格式。源码 ZIP 没有索引，在解压目录运行离线测试和回放即可。

本地差异门禁检查新增行中的敏感格式和字面量赋值。外发还核对文件名、上下文、删除行及超长不透明字符串。合法散列、引用表达式与文档链接仍需人工查看，自动检查不授予外发权限。

### 受信本机复查

在独立受信的工具安装中使用 `--use-gh`，要求本机另装 gh 并已登录。Python 进程不从 gh 提取令牌。除 REST 只读采集外，gh 执行固定的 GraphQL 查询核对讨论状态。超过 100 条线程或版本不一致时退出，交维护者复核。仅用 REST 时，明确没有行内讨论记为 0，否则状态待确认。作者身份和账号权限仍须结合团队记录确认。

[自检策略样例](../examples/github/self-gate.json) 绑定本仓两类事件、工作流 ID、路径和审核过的文件对象 ID。需从维护者保管的可信版本取用。其他仓库不要照搬这些 ID。通用默认策略保留未绑定状态。对于 GitHub Actions，即使配置 App ID 15368，也必须核实来源才能判为通过。控制端逐项检查执行仓库和事件、套件和任务关联、脚本对象、日志中唯一的版本记录。PR 还要核对父提交及共同祖先。重跑、重复、缺失、来源不符或日志不可读均不能用于放行。当前适配器仅处理同仓首次运行和符合本仓日志协议的工作流。候选代码可以改变测试本身，生产环境仍需独立受控的检查基础设施。

```sh
python3 -m reviewlab run --repo TARGET --github OWNER/REPO --pr NUMBER --use-gh \
  --expect-base BASE_SHA --expect-head HEAD_SHA --policy TRUSTED_POLICY \
  --history PRIVATE_DB --out NEW_REPORT --require-ready
```

报告中的 `action_receipts` 分开保留每个任务的 URL、运行编号和实际执行对象。`merge_sha` 仅来自实际合并。Gitea 或 GitLab 继续通过受信采集器提供快照，按各自的流水线身份、执行提交和审批规则独立验证。

### 本仓检查的信任边界

自检先从事件提交对象取出独立加载脚本，用 `python3 -I -S` 启动。加载器只提取指定的验证文件到检出目录之外，隔离候选包和环境中的 Python 搜索路径。版本验证、静态扫描和候选测试分开执行。控制端另行核对工作流、加载器和依赖的固定 Git 对象 ID，核对独立任务及父运行的仓库、提交、分支、事件、轮次、关联 URL 和结果。父运行失败时，即使其中某任务成功也不能记作必需检查通过。失败任务有完整证据时仍可定位失败。变更验证文件后必须经独立复核更新受信策略，旧版执行记录不能代替新检查。

gh 客户端按响应字节上限读取，不输出上游错误。作者权限接口返回 403 或 404 时无法证明资格，作者席位不计。平台合并后不再验证历史临时对象，当前检查为未知。历史库仅归档同一候选提交的合并前证据，并单独保存真实合并号，适用于 squash 和目标分支在合并后继续前移。

同一事件的必需任务必须来自同一次运行并使用不同的任务编号。若提交复用或重跑导致来源混杂，相关任务为未知，报告的 `check_reasons` 只保留固定原因码。例如 `mixed_event_runs` 表示运行不一致，`invalid_receipt` 表示证据未通过核验。push 与 pull_request 各自核验，不能拼用。

使用路径专项检查时，控制端传入目标仓库路径，按当前 base 和 head 的本地 Git 差异计算必需任务。未命中的专项任务不参与本次运行编号比对。独立调用 `fetch_snapshot` 时若未传 `repo`，则保守核对所有已配置任务。`missing_check`、`receipt_unavailable`、`invalid_receipt` 分别表示缺少任务、无法取得证据、证据不匹配。一组事件不完整时，不会撤销另一组事件的有效结果。
