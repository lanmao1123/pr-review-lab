# 在 GitHub.com 只读复核一条 PR

这两个模板仅在消费仓安装后生效。[review.yml](review.yml) 在 PR 新建、推送、重开、编辑、草稿状态变化和审批提交、编辑、撤销时发出信号。它没有仓库权限，不检出代码。[gate.yml](gate.yml) 在默认分支收到 [workflow_run](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run) 后重新采集数据。它忽略上游结论，不下载上游产物或缓存，不调用模型，不写评论、批准或合并。

## 在测试仓接入

1. 由维护者保护默认分支、工作流、策略和 Actions 变量。使用 GitHub 托管的临时 Ubuntu runner。将这两个文件按原名放入消费仓的 `.github/workflows/`，保留信号名称和文件路径。
2. 在消费仓 **Settings → Secrets and variables → Actions → Variables** 设置 `REVIEWLAB_REPOSITORY` 为公开可信工具仓的 `owner/repo`，`REVIEWLAB_SHA` 为审核过且含有 `python3 -m reviewlab ship` 的完整 40 位小写提交号。分支名和标签无效。不要添加个人令牌或模型密钥。
3. 将 [策略样例](../../data/gate.json) 复制到消费仓受保护默认分支的 `.review/gate.json`。从各检查提供方的可信配置核实 GitHub App 数字 ID，对照当前 PR head 上的 Check Run 名称和来源。维护者可在已登录的本机只读查看候选映射，须另向提供方核实来源。

   ```sh
   gh api --paginate 'repos/OWNER/REPO/commits/HEAD_SHA/check-runs?filter=all&per_page=100' \
     --jq '.check_runs[] | [.name, .app.id, .app.slug, .head_sha] | @tsv'
   ```

   将 `checks` 各值从 `null` 改为可信整数 ID。若名称不同，同时设置 `roles`，例如 `{"ci":"build","security":"scan","ai":"review"}`，并将这三个独立名称用作 `checks` 的键。CI、安全及 AI 检查需由已有的独立服务在当前 head 上提供。没有对应来源时保留 `null`，该项保持 `unknown`。不要把这两个模板的任务填进去。按团队实际要求核对 `reviewers`、`people` 和 `min_reviews`。
4. 默认不设 `REVIEWLAB_MODE` 或填 `observe`。在 **Actions → ReviewLab ship → Run workflow** 选择默认分支并填 PR 编号，查看 Job Summary 里的提交号、状态、风险和缺票数。先验证缺票、撤销、检查失败和旧提交。只有需要未就绪时任务退出非零，才设置 `REVIEWLAB_MODE=require-ready`，它只增加 `--require-ready`。两种模式都保留采集和配置错误，观察任务成功仍可能显示 `waiting` 或 `blocked`。

## 结果的有效范围

- 只有固定版本的公开工具会被检出。读取步骤用 `GH_TOKEN` 接收内置只读令牌，权限限于 contents、pull-requests 和 checks 读取。业务仓仅拉到临时裸对象库。策略取自本次默认分支提交，候选代码和候选策略都不执行。不要在这里添加候选构建、依赖安装或共享缓存。
- 自动复核要求平台能唯一关联 PR，核对触发来源、仓库、base、head 和实际 Git 对象，并用 `--expect-base` 与 `--expect-head` 约束实时采集。遇到 fork 关联缺失、多条关联、事件过期、信号未触发或默认分支已更新时，改在最新默认分支手动复核。其他 CI 完成、基线推进和权限变化未必触发信号，每次合并前须核对最新状态。本模板不持久化历史，跨轮风险和票数下限需要受信控制端独立保管历史库。旧报告不续用。
- 模板用 REST 读取数据。已有行内评论时讨论是否已解决可能未知。GitHub Actions 的共享 App ID 与同名 job 无法证明工作流或实际测试的提交，模板没有读取受信日志的能力。只在测试合并提交上的检查也不能补足 head 的证据。详见[适配器边界](../../docs/github.md)。
- **强制退出只影响本次任务。** 信号工作流可受 PR 修改，`workflow_run` 的运行归属默认分支，手动复核也不在候选提交上签发检查。不要把同名任务当作强制安全机制。生产合并仍需平台原生审批、分支保护以及独立可信控制端对准确候选版本签发的检查。使用合并队列时还要单独验证合并组。
