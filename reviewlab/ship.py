"""ReviewLab Ship. Independent prompts, conservative approval floors, no platform writes.

Adapted from Anthropic pr-review-crew (MIT). See third_party/anthropic/NOTICE.md.
"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from . import gate, model, ship_risk, team_model
from .gate import require

PROMPTS = Path(__file__).with_name("prompts")
IMPACTS = {"outage": "服务不可用", "money_or_data": "资金或数据错误", "access": "访问权限异常",
           "feature": "功能故障", "cosmetic": "仅展示变化"}


def plan(repo, snapshot, policy):
    """Each call has fixed input. Never forward a previous response without a new preview."""
    s = gate.validate_snapshot(snapshot)
    require(not any(s.get(k) for k in ("merged", "closed", "draft", "fork"))
            and s.get("fork") is False, "只接受同仓库、待审且未关闭的 PR")
    preview = team_model.prepare(repo, s["base"], s["head"])
    require(preview["endpoint"], "请先设置 PR_LAB_BASE_URL")
    request = preview["request"]
    requests = {}
    for role in ("find", "contract", "triage"):
        system = (PROMPTS / (role + ".md")).read_text(encoding="utf8").strip()
        if role != "triage":
            system += "\n\n" + request["messages"][0]["content"]
        requests[role] = dict(request, messages=[{"role": "system", "content": system},
                                                request["messages"][1]])
    data = {k: s.get(k) for k in ("repository", "number", "author", "base", "head", "intent_id")}
    data.update(version=1, policy_id=gate.policy_id(policy), merge_base=preview["merge_base"],
                endpoint=preview["endpoint"], requests=requests)
    return dict(data, digest=gate.policy_id(data))


def _impact(raw, url, key):
    try:
        answer = json.loads(raw, object_pairs_hook=model.unique)
        choices = answer["choices"]
        if answer.get("error") is not None or not isinstance(choices, list) or len(choices) != 1:
            raise ValueError()
        choice = choices[0]
        msg = choice["message"]
        if choice["finish_reason"] != "stop" or any(msg.get(k) for k in ("tool_calls", "function_call", "refusal")):
            raise ValueError()
        data = json.loads(msg["content"], object_pairs_hook=model.unique)
        reason = data["reason"]
        if (set(data) != {"worst", "reason"} or data["worst"] not in IMPACTS
                or not team_model.safe_text(reason) or key in reason
                or urlsplit(url).hostname in reason.lower()):
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        raise ValueError("风险判断不完整或含敏感信息，本轮无效") from None


def review(repo, snapshot, policy, approved, checkpoint):
    data = plan(repo, snapshot, policy)
    require(approved == data["digest"], "Ship 请求或版本已变化，请重新预览并核实三项请求")
    key = model.api_key()
    require(key not in json.dumps(data, ensure_ascii=False), "待发送内容与认证信息重叠")
    rows, origins = {}, {}
    url = data["endpoint"]
    checkpoint([])
    for role, body in data["requests"].items():
        raw = model.request_review(url, key, body)
        if role == "triage":
            impact = _impact(raw, url, key)
        else:
            for row in team_model.findings(raw, {"endpoint": url, "request": body}, key):
                # Retain distinct evidence even on the same line.
                row.setdefault("side", "RIGHT")
                ref = gate.policy_id(row)
                rows[ref] = row
                origins.setdefault(ref, []).append(role)
            if rows:
                checkpoint(list(rows.values()))
    return list(rows.values()), dict(impact, digest=approved, model=data["requests"]["find"]["model"],
                                     origins=origins)


def finish(report, last, crew, policy):
    """Only add constraints. Retain the largest independent quorum seen on this PR."""
    prior = (last or {}).get("ship", {})
    current = ship_risk.assess(report, worst=crew["worst"] if crew else None)
    risk = current["risk"]
    reasons = list(current["reasons"])
    if prior and gate.LEVELS.index(prior["floor_risk"]) > gate.LEVELS.index(risk):
        risk = prior["floor_risk"]
        reasons.append("沿用本 PR 历史最高风险")
    q = report["quorum"]
    required = max(current["required"], prior.get("required", 0), policy["people"][risk],
                   policy.get("min_reviews", {}).get(risk, 0))
    missing = max(0, required - len(q["voters"]))
    q.update(author_counts=False, policy_people=required, reviews_needed=required, missing=missing)
    if missing and "review_required" not in report["pending"]:
        report["pending"].append("review_required")
    rev = report["revision"]
    if rev["mode"] == "delta" and gate.LEVELS.index(risk) > gate.LEVELS.index(last["risk"]):
        rev.update(mode="full", paths=report["change"]["paths"], reapproval="scope_or_risk_changed")
    if missing and report["status"] == "ready":
        report.update(ready=False, status="waiting")
    report["ship"] = dict(version=1, crew=crew, required=required, floor_risk=risk,
                          evaluated_risk=current["risk"], enforced=False)
    base_reasons = report["reasons"] if report["risk"] == risk else []
    report.update(risk=risk, reasons=list(dict.fromkeys(base_reasons + reasons)))


def demo():
    """Exercise the decision logic on supplied facts. Nothing here is a GitHub receipt."""
    from . import demo as fixtures, steward
    policy = gate.read_policy()
    rows = []

    def step(title, number, path, worst, votes, *, ci="pass", merged=False):
        s = dict(fixtures.sample(), number=number, approvals=votes, merged=merged,
                 merge_sha="d" * 40 if merged else None)
        s["checks"]["ci"] = ci
        change = dict(paths=[path], lines=3, warnings=[], signals=[])
        previous = rows[-1] if rows and rows[-1]["number"] == number else None
        revision = None
        if previous:
            s["head"] = "c" * 40
            refresh = previous["head"] == s["head"]
            revision = dict(mode="refresh" if refresh else "delta", round=2,
                            paths=[] if refresh else [path], prior_head=previous["head"],
                            reapproval="same_head" if refresh else "same_scope")
        r = gate.decide(s, change, policy, revision=revision)
        r.update(title=title, source="synthetic", review_source="simulation", history_mode="simulation")
        fixture = dict(worst=worst, model="simulation", reason=IMPACTS[worst]) if worst else None
        finish(r, previous, fixture, policy)
        r["steward"] = steward.tasks(r)
        rows.append(r)

    step("改文档，检查全绿", 1, "docs/start.md", "cosmetic", [])
    step("改导出功能，等待复核", 2, "src/export.py", "feature", [])
    path = "src/save.py"
    step("保存错工程，回归测试失败", 3, path, "money_or_data", ["peer", "owner"], ci="fail")
    step("修复后旧票失效，保留风险下限", 3, path, "feature", [])
    step("作者和机器人不抵票", 3, path, "feature", ["writer", "bot[bot]", "peer"])
    step("两名非作者完成复核", 3, path, "feature", ["peer", "owner"])
    step("收到合并记录，待归因", 3, path, "feature", ["peer", "owner"], merged=True)
    return rows
