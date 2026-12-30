"""Conservative adaptation of Anthropic pr-review-crew/triage.py (9089c6a, MIT).

Only plain documentation can qualify for low here. Unlike upstream, a serious
worst case or an instruction change also requires two independent reviewers.
The original gate remains authoritative for checks, blockers and voter identity.
"""
from . import gate

_SEVERE = {"outage": "服务中断", "money_or_data": "资金或数据损失", "access": "越权访问"}
# Match whole path components at any depth, including the old side of a rename.
_CONTROL = (
    ".github", ".gitlab", ".gitlab-ci.*", ".circleci", ".travis.yml", "azure-pipelines.*",
    "jenkinsfile*", ".buildkite", "bitbucket-pipelines.yml", ".gitea", ".forgejo", "ci",
    "codeowners", ".gitmodules", ".review", ".reviewlab", "reviewlab", "pr-crew", "crew.toml",
    "cr.py", "team_review.py", "lab.py", "self_verify.py", "isolated.py", "gate.json", "gate.yml",
    "gate.yaml", "gate.py", "ci.yml", "ci.yaml", "pr-review-crew",
    "*policy*", "*policies*", ".reviewlab.*", "reviewlab.*", "approve.*",
    "*approval*", ".claude", ".cursor", ".codex", "claude*.md", "gemini.md", "review.md",
    "*prompt*", "*agent*", "skills", "skill.md", "commands", "*rules*", "*instructions*",
    "system*", "*persona*",
)
_CRITICAL = (
    "auth", "auth.*", "auth_*", "*_auth.*", "*-auth.*", "*oauth*", "*authn*", "*authz*",
    "*authentication*", "*authorization*", "*permission*", "*payment*", "*billing*",
    "*secret*", "*credential*", "migrations", ".env*",
)
_NON_DOC = {"src", "tests", "test", "fixtures", "templates", "scripts", "tools"}


def protected(path):
    return any(gate.matches(part, _CONTROL) for part in path.split("/"))


def _ordinary_doc(path):
    parts = path.casefold().split("/")
    name = parts[-1]
    return (not _NON_DOC.intersection(parts)
            and not any(part.startswith((".", "_")) for part in parts)
            and name not in ("robots.txt", "llms.txt", "llms-full.txt", "security.txt", "ads.txt")
            and not name.startswith(("test_", "test-"))
            and not gate.matches(path, ("*requirements*", "*constraints*", "*cmakelists.txt"))
            and name.endswith((".md", ".rst", ".adoc", ".txt"))
            and ("docs" in parts[:-1] or "doc" in parts[:-1]
                 or name in ("readme.md", "contributing.md")))


def _clean(report):
    change = report["change"]
    coverage = report.get("coverage")
    return (not change.get("warnings") and not change.get("signals")
            and not report["findings"] and not report["blockers"]
            and not report.get("incomplete_review")
            and (coverage is None or coverage.get("complete") is True)
            and report["status"] in ("ready", "waiting")
            and not set(report["pending"]) - {"review_required"}
            and report["checks"].get(report["roles"]["ai"]) == "pass"
            and all(value == "pass" for value in report["checks"].values()))


# How many people approve: a plain rule on the tier and the review's result
def approvers(tier: str, status: str, flagged: bool) -> int:
    """People other than the author who approve: two for a high change; none only for a low change
    whose review finished with no finding proven by a test, over or under the score line; one for
    everything else, a clean medium change, any doubt, an error or a missing answer among them."""
    if tier == "high":
        return 2
    if tier == "low" and status in ("clean", "not_proven", "skipped") and not flagged:
        return 0
    return 1


def assess(report, worst=None):
    """Return the tier and total non-author votes required, never a merge decision."""
    paths = report["change"]["paths"]
    original = report["risk"]
    reasons = []
    if original == "high":
        reasons.append("原门禁判定为高风险")
    if any(protected(path) for path in paths):
        reasons.append("涉及自动化、审批策略或智能体指令")
    if any(gate.matches(part, _CRITICAL) for path in paths for part in path.split("/")):
        reasons.append("涉及身份权限、资金、凭据或数据迁移")
    if worst in _SEVERE:
        reasons.append(f"最坏可能导致{_SEVERE[worst]}，本地规则升至高风险")

    if reasons:
        risk = "high"
    elif (original == "low" and paths and all(_ordinary_doc(path) for path in paths)
          and _clean(report) and worst in (None, "cosmetic")):
        risk = "low"
        reasons.append("仅改普通文档，检查完整通过且无待处理问题")
    else:
        risk = "normal"
        if worst == "feature":
            reasons.append("可能影响功能")
        elif worst != "cosmetic":
            reasons.append("缺少确定的影响分类，保留人工复核")
        else:
            reasons.append("仅凭外观分类不能免除复核")
        if not _clean(report):
            reasons.append("审查未完成或仍有待处理事项")

    # reviews_needed already accounts for trusted authors, forks and min_reviews.
    floor = report["quorum"]["reviews_needed"]
    peers = approvers(risk, "clean" if _clean(report) else "pending", bool(report["findings"]))
    if floor > peers:
        reasons.append(f"原门禁至少要求 {floor} 张非作者批准票")
    return {"risk": risk, "required": max(floor, peers), "reasons": reasons}
