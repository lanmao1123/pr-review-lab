# 一次真实 PR 的复验记录

2026 年 12 月 28 日，使用这个仓库的 [GitHub 草稿 PR #1](https://github.com/lanmao1123/pr-review-lab/pull/1) 验证流程。工程名、数值和程序都是教学数据。没有发送真实项目内容，也没有给这条练习 PR 投票或合并。

## 先复现，再看模型说了什么

从远端仓库的独立副本取出每个提交的 `exercise/`，逐版运行 `python3 exercise/verify.py` 两次。事件循环在保存开始后安排切换。期望 A 为 12 mA、B 仍为 10 mA，同时确认当前工程已变为 B。

| 提交 | 第一次 | 第二次 | 结束时的 A、B |
|---|---|---|---|
| 基线 527767a | PASS | PASS | 12、10 |
| 初版 557d5d2 | FAIL | FAIL | 10、12 |
| 修复版 339ae5d | PASS | PASS | 12、10 |

直接运行 `python3 cr.py` 无需 Git 历史。它对照固定补丁、模型记录和仓内的受控异步实现，不从补丁动态执行代码。想核对原始源码，可在一个新的临时目录运行以下命令。只提取公开教学提交的 exercise 文件夹，不切换当前分支。

```sh
git clone --no-checkout https://github.com/lanmao1123/pr-review-lab.git replay-code
cd replay-code
git fetch origin exercise/async-save
git archive 557d5d2 exercise | tar -x
python3 exercise/verify.py
git archive 339ae5d exercise | tar -x
python3 exercise/verify.py
```

初版会有意返回 1，看到 FAIL 后再运行修复版两行。Windows 用户可直接在解压后的仓库运行 `py -3 cr.py`。

## 两轮真实模型调用

两种方式都使用 deepseek-flash，每种方式对初版与修复版各得到一份有效结果。确认 GitHub 返回的补丁与对应提交逐字节相同后才送审，所有请求只含公开合成内容和审查提示。模型服务地址、凭据和响应头不随仓库发布。

| 入口 | 初版 | 修复版 |
|---|---|---|
| 固定教学提示，明确检查写入对象 | [发现目标错配](data/recorded/before.json) | [未发现该项问题](data/recorded/after.json) |
| 通用团队入口，按真实 Git 差异审查 | [定位 exercise/project.py 第 8 行](data/recorded/team/before.json) | [返回空发现列表](data/recorded/team/after.json) |

第一次拉取修复版差异时平台短暂返回初版内容，因此没有将旧内容用于复审。固定练习的修复版调用遇到一次 HTTP 429，等待后重试成功。工具不会将限流或解析失败记成“未发现风险”。

模型给出的测试思路也要复核。这里的有效证据来自实际运行的 A、B 双断言。模型的示例步骤有时会在异步任务真正启动前切换工程，单靠这段描述不能证明时序正确。只有一个用例，不能用它估计整体缺陷检出率。

## 在本地复用两份已保存的团队报告

在实验仓库根目录运行。将下例 `../replay-code` 换成上面的独立 Git 副本路径。无需联网调用模型。

```sh
python3 cr.py --repo ../replay-code --base 527767a --head 557d5d2 --findings data/recorded/team/before.json
python3 cr.py --repo ../replay-code --base 527767a --head 339ae5d --findings data/recorded/team/after.json
```

尝试把初版报告用在修复版上，工具应拒绝导入。要自己发起审查，分别查阅[固定补丁调用](MODEL.md)和[自有仓库调用](TEAM_MODEL.md)。仓库提供的原生 Claude Code 命令及托管观察模板没有在这些模型测试中启用。

## 2026 年 12 月 29 日 · 通用流程复验

以下结果分别来自平台读取、固定版本配合合成事件、临时 Git 仓和离线回测。此前 12 月 28 日的真实模型调用仍是历史记录。本轮没有调用付费模型、发布意见、合并或部署。

| 证据来源 | 执行动作 | 观察 |
| --- | --- | --- |
| [公开草稿 PR #1](https://github.com/lanmao1123/pr-review-lab/pull/1) | 匿名运行 `python3 -m reviewlab run --repo . --github lanmao1123/pr-review-lab --pr 1 --require-ready` | 读到基线 `527767a` 与候选 `339ae5d`。PR 为草稿，缺少三项可信检查和独立复核，状态 waiting，退出 1。没有配置 App ID，无法由此断定平台没有跑过检查 |
| 两个固定提交与合成快照 | 用同一历史库先后运行 before、after、after | 初版 blocked 退出 1，修复版 delta 退出 0，再次刷新仍是第 2 轮。这里的票与成功状态仅用于测试 |
| 临时仓库 | 移除保护条件、模拟 CI 失败、添加修复、补票、合并归档 | 风险升级，真人票无法抵消失败。提交更新后重算并记录新版本，合并时保留合入前的基线供回测 |
| 临时冲突分支 | 让两个分支编辑同一行，检查修复补丁和无效补丁 | 正确补丁消除冲突，无效补丁被拒。用户仓库的 HEAD、工作树、暂存状态和对象数不变 |
| 模型接口替身 | 模拟已授权的审查与修复、过期结果、敏感内容、补丁越界 | 请求变化不复用旧授权，模型请求期间旧票被撤销则继续等待，更换提交则拒绝本次证据 |
| [发布回测](docs/outcomes.md) | 6 个合成 PR，分为 3 个校准样本和 3 个盲测样本 | 只修改风险分级规则仍有缺陷漏报。替换已标注的合成候选审查结果后通过回归，策略不会自动采纳 |

用 `python3 -m unittest discover -v` 重跑全部自动测试。[接入说明](docs/gate.md)给出命令和数据约定。公开 PR 的状态会变化。GitHub Actions 模板只完成 YAML 解析与 Bash 语法检查，未在真实仓库启用。
