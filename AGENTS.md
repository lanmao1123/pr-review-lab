# 维护说明

- Python 3.10+，标准库。入口为 lab.py，策略评估与只读 Git 采集位于 reviewlab/，合成数据与公开快照分开维护。
- 变更规则时同时核对 data/policy.json、data/calibration.json、边界用例、回放与 README。禁止把离线推演展示成托管服务执行结果。
- 本地验证执行 python3 -m unittest discover -v 和 python3 lab.py demo。默认数据的 python3 lab.py evaluate --require-baseline 预期返回 1，保留单位错配的漏判教学案例。
- 仅使用合成或公开数据。不要在此处添加真实团队对话、个人姓名、私有仓库地址、密钥、真实业务补丁或工作流自动开关。
- 不得自动批准、推送、合并或调用付费模型。原生观察示例留在 examples/，变更真实仓库规则要由相应维护者明确授权。
