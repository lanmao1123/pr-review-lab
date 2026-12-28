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
