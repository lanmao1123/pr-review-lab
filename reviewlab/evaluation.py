"""可执行的小反例与独立的标注样本。此处不调用模型。"""
from .policy import DATA, Change, assess, load, nonempty, read_policy


def reproduce():
    # 故意用当前激活工程替代操作开始时锁定的工程，复现异步保存常见错误。
    wanted, active_later = "A", "B"
    before = {"A": 10, "B": 10}
    actual = before.copy()
    actual[active_later] = 12
    target = {**before, wanted: 12}
    return {"before": before, "intended": target, "actual": actual,
            "weak_check": 12 in actual.values(), "target_verified": target == actual}


def evaluate(path=None, policy_path=None, calibration=None):
    rows = load(path or DATA / "evaluation.json")
    if not isinstance(rows, list) or not rows:
        raise ValueError("评估样本必须是非空列表")
    names = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"id", "path", "needs_attention", "why", "proof"}
                or not all(nonempty(row[k]) for k in ("id", "path", "why"))
                or type(row["needs_attention"]) is not bool or not isinstance(row["proof"], list)
                or not all(map(nonempty, row["proof"])) or row["id"] in names):
            raise ValueError("评估样本格式不正确或 id 重复")
        names.add(row["id"])
    if len({row["needs_attention"] for row in rows}) != 2:
        raise ValueError("至少保留一条需要加强审核的样本和一条安全样本")
    result = {"n": len(rows), "reproduction": reproduce()}
    for key in ("before", "after"):
        policy = read_policy(policy_path, calibrated=(key == "after"), calibration=calibration)
        misses, false_alarms = [], []
        for row in rows:
            sample = Change((row["path"],), 12, "writer", "pass", "pass", tuple(row["proof"]))
            actual = assess(sample, policy)["suggested_people"] > 1
            if actual != row["needs_attention"]:
                (false_alarms if actual else misses).append({"id": row["id"], "why": row["why"]})
        result[key] = {"misses": misses, "false_alarms": false_alarms}
    result["passes_baseline"] = not result["after"]["misses"]
    return result
