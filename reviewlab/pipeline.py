"""只读评审。切换工程的反例在内置模型上运行，不执行补丁或目标仓库。"""
import asyncio
import hashlib
import json
from pathlib import Path

from . import gitdiff, model, team_model
from .policy import DATA, Change, assess, nonempty, read_policy

BASE = "527767a36cd0aa5d063acbd59dd6caf9b5e2bad2"
HEADS = {"before": "557d5d2d67729f27392f570ca4652e8c3305696c",
         "after": "339ae5d261fc6bcc298fc852963aafea98683dda"}
# 两份旧教学报告未公开网关。只为本地回放核对完整 JSON，不能用于通用门禁。
RECORDED_TEAM = {
    HEADS["before"]: "60f0c248c4ee240fb2a969cdcad683c2fd9e0d1c0b7d402c5007b95b17f666a9",
    HEADS["after"]: "97351fefd73ebd77a82f4469cf9b9da3c744d784f0f524cee454c0847696b8ee",
}
# 固定实现映射独立于静态规则。新补丁必须单独审查并更新受控行为对照。
VARIANTS = {
    "e0805d06fb012a2c9f913b5b58471eb8c2d32d929d860092eb392f396837b25b": "active_id",
    "55a54bc19abaa276f48ce4085ae64e0bf8f6640c40e02bfe5ff4c48d92dd756b": "target_id",
}
TARGET = "exercise/project.py"
EXPECTED = {"A": 12, "B": 10}


def read_json(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 262144:
        raise ValueError("请提供不超过 256 KiB 的普通 JSON 文件")
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=model.unique)
    except (ValueError, RecursionError):
        raise ValueError("报告需为有效的 UTF-8 JSON，不能包含重复字段。") from None


def recorded(directory, case):
    path = directory / (case + ".json")
    if not path.exists():
        return None
    item = read_json(path)
    if (not isinstance(item, dict) or item.get("case") != case
            or item.get("diff_sha256") != model.PATCHES[case]
            or item.get("observe_only") is not True
            or not isinstance(item.get("risk"), str) or item["risk"] not in model.RISKS
            or not all(nonempty(item.get(k)) for k in ("reason", "test", "model"))):
        raise ValueError("回放数据或补丁摘要不匹配，不能复用本轮结论")
    return item["risk"]


async def save_variant(target, switch):
    # 固定的三种分支模拟基线和两份已核对补丁，不对外部代码执行 exec 或导入。
    state = {"A": 10, "B": 10}
    ui = {"active": "A"}
    original = ui["active"]
    if switch:
        asyncio.get_running_loop().call_soon(ui.update, {"active": "B"})
    if target != "sync":
        await asyncio.sleep(0)
    state[ui["active"] if target == "active_id" else original] = 12
    await asyncio.sleep(0)
    if switch and ui["active"] != "B":
        raise ValueError("切换未生效，无法确认写入行为")
    return state


def trials(target):
    return [asyncio.run(save_variant(target, switch)) for _ in range(2) for switch in (False, True)]


def prove(base, candidate):
    # 只有未切换时功能正常、基线正常且同样的失败重复两次，才归因为目标错配。
    if any(len(x) != 4 or x[:2] != x[2:] for x in (base, candidate)):
        return "unverified"
    if base != [EXPECTED] * 4 or candidate[0] != EXPECTED:
        return "unverified"
    if candidate[1] == {"A": 10, "B": 12}:
        return "reproduced"
    return "not_reproduced" if candidate[1] == EXPECTED else "unverified"


def merge_findings(items):
    grouped = {}
    for item in items:
        side = item.get("side", "RIGHT")
        key = (item["path"], side, item["line"], item["issue"])
        row = grouped.setdefault(key, dict(path=item["path"], line=item["line"],
                                           issue=item["issue"], side=side, sources=[]))
        if item["source"] not in row["sources"]:
            row["sources"].append(item["source"])
        if "evidence" in item:
            detail = {k: item[k] for k in ("source", "evidence", "test")}
            row.setdefault("evidence", detail["evidence"])
            row.setdefault("test", detail["test"])
            if detail not in row.setdefault("details", []):
                row["details"].append(detail)
    return list(grouped.values())


def exercise(case, directory, base):
    # payload 只读取并校验固定样本，绝不调用模型。
    patch = model.payload(case)["messages"][1]["content"]
    review = recorded(Path(directory), case)
    added = [s[1:] for s in patch.splitlines() if s.startswith("+") and not s.startswith("+++")]
    removed = [s for s in patch.splitlines() if s.startswith("-") and not s.startswith("---")]
    reads_active = any("store.values[store.active_id]" in line for line in added)
    findings = []
    for source, suspected in (("静态规则", reads_active), ("模型回放", review == "wrong_target")):
        if suspected:
            findings.append(dict(path=TARGET, line=8, issue="wrong_target", source=source))
    variant = VARIANTS.get(model.PATCHES[case])
    if not variant:
        raise ValueError("补丁尚无可信的行为对照")
    runs = trials(variant)
    proof = prove(base, runs)
    if proof == "reproduced":
        findings.append(dict(path=TARGET, line=8, issue="wrong_target", source="行为对照"))
        result = "request_fix"
    elif proof == "unverified" or findings or review != "no_finding":
        result = "needs_evidence"
    else:
        result = "recheck_passed"
    # 风险分级沿用本项目策略，明确不把单条断言当成完整 CI 或真人授权。
    policy = assess(Change((TARGET,), len(added) + len(removed),
                           review="fail" if result == "request_fix" else "unknown"), read_policy())
    return dict(case=case, head=HEADS[case], diff_sha256=model.PATCHES[case], model_risk=review,
                findings=merge_findings(findings), signal_count=len(findings), control=runs[0],
                switched=runs[1], runs_per_condition=2, proof=proof, result=result,
                tier="high" if result == "request_fix" else "manual", policy=policy)


def replay(directory=DATA / "recorded"):
    base = trials("sync")
    records = [exercise(case, directory, base) for case in HEADS]
    return dict(observe_only=True, mode="exercise", base=BASE, cases=records,
                regression_resolved=(records[0]["result"] == "request_fix" and
                                     records[0]["model_risk"] == "wrong_target" and
                                     records[1]["result"] == "recheck_passed"))


def _manual_rows(repo, diff, rows):
    anchors = {}
    fields = {"path", "line", "issue", "source"}
    for item in rows:
        if (not isinstance(item, dict) or not fields <= set(item)
                or set(item) - fields - {"side", "evidence", "test"}
                or item["path"] not in diff["paths"] or not item["path"].isprintable()
                or type(item["line"]) is not int or item.get("side", "RIGHT") not in ("LEFT", "RIGHT")
                or not all(team_model.safe_text(item[k], 200) for k in ("issue", "source"))
                or (("evidence" in item or "test" in item)
                    and not all(team_model.safe_text(item.get(k)) for k in ("evidence", "test")))):
            raise ValueError("检查发现记录的路径、行号、问题、来源和成对的依据与测试。")
        path = item["path"]
        if path not in anchors:
            anchors[path] = team_model.changed_lines(repo, diff, path)
        if item["line"] not in anchors[path][item.get("side", "RIGHT")]:
            raise ValueError("发现记录的行号不属于指定侧的变更。")
    return rows


def external(path, diff, repo):
    doc = read_json(Path(path))
    if (not isinstance(doc, dict) or doc.get("base") != diff["base"]
            or doc.get("head") != diff["head"] or not isinstance(doc.get("findings"), list)
            or doc.get("merge_base", diff["merge_base"]) != diff["merge_base"]):
        raise ValueError("发现记录必须绑定本次版本的完整提交号和正确的共同祖先。")
    if set(doc) <= {"base", "head", "merge_base", "findings"}:
        return _manual_rows(repo, diff, doc["findings"])
    if doc["base"] == BASE and doc["head"] in RECORDED_TEAM:
        body = json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if hashlib.sha256(body).hexdigest() == RECORDED_TEAM[doc["head"]]:
            return _manual_rows(repo, diff, doc["findings"])
    # 传解析后的 SHA，避免重新解析随时可能移动的分支名。
    return team_model.verify_report(repo, diff["base"], diff["head"], doc)


def local(repo, base, head, findings=None, policy_path=None):
    diff = gitdiff.inspect(repo, base, head)
    hints = external(findings, diff, repo) if findings else []
    policy = assess(Change(diff["paths"], diff["lines"], warnings=diff["warnings"]),
                    read_policy(policy_path))
    high = bool(policy["protected"] or hints)
    return dict(observe_only=True, mode="local", base=diff["base"], head=diff["head"],
                merge_base=diff["merge_base"], signal_count=len(hints), findings=merge_findings(hints),
                proof="unverified", tier="priority" if high else "manual", policy=policy)
