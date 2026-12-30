"""Synthetic, portable acceptance cases for the decision engine. No provider calls."""
from . import gate, steward


def sample():
    return {"repository": "example/widget", "number": 17, "base": "a" * 40, "head": "b" * 40,
            "author": "writer", "author_human": True, "author_trusted": True, "fork": False,
            "checks": {"ci": "pass", "security": "pass", "ai-review": "pass"},
            "approvals": [], "changes_requested": [], "mergeable": True, "merged": False,
            "unresolved_threads": 0, "merge_sha": None}


def demo():
    s = sample()
    p = gate.read_policy()
    rows = []

    def case(title, snapshot, path, expected, *, signals=None, revision=None, findings=()):
        change = {"paths": [path], "lines": 1, "warnings": [], "signals": signals or []}
        r = gate.decide(snapshot, change, p, revision=revision, findings=findings)
        r.update(source="synthetic", title=title, steward=steward.tasks(r),
                 review_source="report" if findings else "check")
        gate.require(r["status"] == expected, "内置验收场景与策略不一致")
        rows.append(r)

    path = "src/editor.ts"
    case("只更新文档", dict(s, number=15), "docs/usage.md", "ready")
    case("一般变更", dict(s, number=16), path, "waiting")
    broken = dict(s, checks={**s["checks"], "ci": "fail", "ai-review": "fail"},
                  approvals=["writer", "peer", "Peer", "helper[bot]"])
    case("删除保护，测试失败，票够也阻断", broken, path, "blocked", signals=["guard_removed"],
         findings=[{"path": path, "line": 9, "side": "LEFT", "issue": "late_response",
                    "evidence": "旧请求返回时清除了新草稿", "test": "切换草稿后再放行旧请求，检查新草稿"}])
    revised = dict(s, head="c" * 40)
    rev = {"mode": "delta", "round": 2, "paths": [path], "prior_head": s["head"],
           "reapproval": "same_scope"}
    case("已修复，旧版批准未计入", revised, path, "waiting", revision=rev)
    approved = dict(revised, approvals=["peer"])
    case("复查通过，仍有合并冲突", dict(approved, mergeable=False), path, "blocked", revision=rev)
    case("核对本版检查与真人批准", approved, path, "ready", revision=rev)
    case("收到平台合并记录，等待发布归因", dict(approved, merged=True, merge_sha="d" * 40),
         path, "merged", revision=rev)
    return rows
