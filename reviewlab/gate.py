"""Platform-independent PR policy. Only consumes facts, never grants a vote."""
from fnmatch import fnmatchcase
import hashlib
import json
import re

from .policy import DATA, load

LEVELS = ("low", "normal", "high")
SINGLE_VALIDATOR = "explicit-stop-v1"
DEFAULT_ROLES = {"ci": "ci", "security": "security", "ai": "ai-review"}
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]{0,127}(?:\[bot\])?")
REPO = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}/[a-zA-Z0-9_.-]{1,128}")
HARD_SIGNALS = {"security_alert", "conflict_marker", "scan_incomplete"}


def require(value, message):
    if not value:
        raise ValueError(message)


def policy_id(policy):
    data = json.dumps(policy, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value.isprintable() and value == value.strip()


def _strings(items):
    return isinstance(items, (list, tuple)) and all(_text(x) for x in items)


def _valid_path(path):
    return (_text(path) and "\\" not in path and ":" not in path and
            not set(path.split("/")).intersection({"", ".", ".."}))


def validate_policy(policy):
    fields = {"version", "checks", "reviewers", "low_paths", "high_paths", "high_signals",
              "max_files", "max_lines", "people", "max_rounds", "proof_required"}
    extra = {"min_reviews", "roles", "signal_terms", "github_actions"}
    require(isinstance(policy, dict) and fields <= set(policy) <= fields | extra,
            "策略缺少字段或包含未知字段，请对照 data/gate.json")
    require(type(policy["version"]) is int and policy["version"] == 1, "不支持的策略版本")
    for key in ("low_paths", "high_paths", "high_signals", "reviewers"):
        require(_strings(policy[key]), f"{key} 应为字符串列表")
    require(all(NAME.fullmatch(x) for x in policy["reviewers"]), "复核人标识无效")
    for key in ("max_files", "max_lines", "max_rounds"):
        require(type(policy[key]) is int and policy[key] > 0, f"{key} 应为正整数")
    require(policy["max_rounds"] <= 3, "自动复查不得超过三轮")
    checks = policy["checks"]
    require(isinstance(checks, dict) and all(_text(k) and (v is None or type(v) is int and v > 0)
                                           for k, v in checks.items()), "检查名或来源 App ID 无效")
    roles = policy.get("roles", DEFAULT_ROLES)
    require(isinstance(roles, dict) and set(roles) == set(DEFAULT_ROLES)
            and all(_text(v) and v in checks for v in roles.values())
            and len(set(roles.values())) == 3, "CI、安全和 AI 需要三项独立检查")
    proof = policy["proof_required"]
    require(isinstance(proof, dict) and all(_text(k) and _text(v) and v in checks
                                            and v not in roles.values() for k, v in proof.items()),
            "路径专项证据必须引用 checks 中定义的独立检查")
    for key in ("people", "min_reviews"):
        if key not in policy:
            continue
        nums = policy[key]
        require(isinstance(nums, dict) and set(nums) == set(LEVELS)
                and all(type(v) is int and 0 <= v <= 2 for v in nums.values())
                and nums["low"] <= nums["normal"] <= nums["high"],
                f"{key} 的 low/normal/high 必须为非递减的 0~2 整数")
    terms = policy.get("signal_terms", {})
    require(isinstance(terms, dict), "signal_terms 应为对象")
    for name, rule in terms.items():
        require(_text(name) and isinstance(rule, dict) and set(rule) == {"side", "paths", "contains"}
                and rule["side"] in ("added", "removed") and _strings(rule["paths"]) and rule["paths"]
                and _strings(rule["contains"]) and rule["contains"], "变更内容规则无效")
    if "github_actions" in policy:
        from .actions import validate
        validate(policy["github_actions"], checks)
    return policy


def read_policy(path=None):
    return validate_policy(load(path if path is not None else DATA / "gate.json"))


def matches(path, patterns):
    return any(fnmatchcase(path.casefold(), pat.casefold()) for pat in patterns)


def classify(change, policy):
    """Risk describes the full PR, independently of the status of CI and reviews."""
    validate_policy(policy)
    require(isinstance(change, dict) and _strings(change.get("paths"))
            and all(_valid_path(p) for p in change["paths"]) and type(change.get("lines")) is int
            and change["lines"] >= 0 and _strings(change.get("warnings", []))
            and _strings(change.get("signals", [])), "变更元数据无效")
    reasons = []
    paths = change["paths"]
    if not paths:
        reasons.append("空变更")
    if change.get("warnings"):
        reasons.append("有无法完整检查的变更")
    if len(paths) > policy["max_files"] or change["lines"] > policy["max_lines"]:
        reasons.append("变更规模超过策略上限")
    if any(matches(path, policy["high_paths"]) for path in paths):
        reasons.append("命中高风险路径")
    high = set(change.get("signals", ())) & (set(policy["high_signals"]) | HARD_SIGNALS)
    reasons.extend(f"命中内容规则 {signal}" for signal in sorted(high))
    if reasons:
        return {"risk": "high", "reasons": reasons}
    if all(matches(path, policy["low_paths"]) for path in paths):
        return {"risk": "low", "reasons": ["全部路径符合低风险范围"]}
    return {"risk": "normal", "reasons": ["常规变更"]}


def validate_snapshot(s):
    required = {"repository", "number", "base", "head", "author", "author_human", "checks",
                "approvals", "changes_requested", "mergeable", "merged", "merge_sha"}
    require(isinstance(s, dict) and required <= set(s), "PR 快照不完整")
    require(_text(s["repository"]) and REPO.fullmatch(s["repository"])
            and s["repository"].split("/")[-1] not in {".", ".."}
            and type(s["number"]) is int and s["number"] > 0, "仓库标识或 PR 编号无效")
    for key in ("base", "head"):
        require(_text(s[key]) and SHA.fullmatch(s[key]) and int(s[key], 16), "快照要求完整提交号")
    require(len(s["base"]) == len(s["head"]), "基线与候选对象格式不一致")
    for k in ("author_human", "author_trusted", "fork", "merged", "draft", "closed"):
        require(k not in s or type(s[k]) is bool, f"{k} 必须是布尔值")
    require(s["mergeable"] is None or type(s["mergeable"]) is bool, "合并状态无效")
    require((_text(s["merge_sha"]) and SHA.fullmatch(s["merge_sha"])
             and int(s["merge_sha"], 16) and len(s["merge_sha"]) == len(s["head"])) if s["merged"]
            else s["merge_sha"] is None, "合并提交与合并状态不一致")
    require(_text(s["author"]) and NAME.fullmatch(s["author"]), "作者标识无效")
    for k in ("approvals", "changes_requested"):
        require(_strings(s[k]) and all(NAME.fullmatch(n) for n in s[k]), "审批身份无效")
    require(isinstance(s["checks"], dict) and all(
        _text(n) and v in ("pass", "fail", "pending", "unknown") for n, v in s["checks"].items()),
        "检查状态无效")
    threads = s.get("unresolved_threads")
    require(threads is None or type(threads) is int and threads >= 0, "讨论计数无效")
    if "intent_id" in s:
        require(_text(s["intent_id"]) and re.fullmatch("[0-9a-f]{64}", s["intent_id"]), "意图摘要无效")
    ids = s.get("approval_ids", {})
    require(isinstance(ids, dict) and all(name in s["approvals"] and type(i) is int and i > 0
                                          for name, i in ids.items()), "复核记录编号无效")
    seen = s.get("seen_review_ids", list(ids.values()))
    require(isinstance(seen, list) and all(type(i) is int and i > 0 for i in seen)
            and len(seen) == len(set(seen)) and len(ids) == len(set(ids.values()))
            and set(ids.values()) <= set(seen), "审查编号缺失、重复或由多人共用")
    return s


def quorum(snapshot, policy, risk):
    author = snapshot["author"].casefold()
    trusted = (snapshot["author_human"] is True and snapshot.get("author_trusted") is True
               and not author.endswith("[bot]") and snapshot.get("fork") is False)
    allowed = {n.casefold() for n in policy["reviewers"]}
    veto = {n.casefold() for n in snapshot["changes_requested"]}
    voters = {n.casefold() for n in snapshot["approvals"] if n.casefold() != author
              and not n.casefold().endswith("[bot]")} - veto
    if allowed:
        voters &= allowed
    people = policy["people"][risk]
    minimum = policy.get("min_reviews", {}).get(risk, 0)
    required = max(people - int(trusted), minimum, int(not trusted), int(risk == "high"))
    credit = trusted and required < people
    return {"policy_people": people, "author_counts": credit, "reviews_needed": required,
            "voters": sorted(voters), "missing": max(0, required - len(voters)),
            "changes_requested": sorted(veto)}


def required_checks(change, policy):
    proof = policy["proof_required"]
    always = set(policy["checks"]) - set(proof.values())
    return sorted(always | {name for pat, name in proof.items()
                            if any(matches(path, [pat]) for path in change["paths"])})


def decide(s, change, policy, *, findings=(), review_origin=None, single_validator=None,
           revision=None, incomplete=False):
    """Statuses are observations of one revision. No previous pass or vote is inherited."""
    validate_snapshot(s)
    result = classify(change, policy)
    roles = policy.get("roles", DEFAULT_ROLES)
    checks = {name: s["checks"].get(name, "unknown") for name in required_checks(change, policy)}
    ai = roles["ai"]
    if review_origin == "simulation" and checks[ai] == "pass":
        checks[ai] = "unknown"
    verified = review_origin in ("provider", "crew") or (review_origin == "single" and single_validator == SINGLE_VALIDATOR)
    # Gitea requires a published, PR-bound receipt from the trusted account.
    if verified and s.get("source") != "gitea" and policy["checks"][ai] is None and checks[ai] == "unknown":
        checks[ai] = "fail" if findings else "pass"
    votes = quorum(s, policy, result["risk"])
    hard, waiting = [], []
    if not change["paths"] or s["base"] == s["head"]:
        hard.append("empty_diff")
    hard += sorted(set(change.get("signals", [])) & HARD_SIGNALS)
    if incomplete:
        hard.append("incomplete_review")
    if findings:
        hard.append("open_findings")
    if s.get("draft"):
        waiting.append("draft")
    for name, value in checks.items():
        if value == "fail":
            hard.append(f"failed:{name}")
        elif value != "pass":
            waiting.append(f"{value}:{name}")
    if s["mergeable"] is False:
        hard.append("merge_conflict")
    elif s["mergeable"] is None:
        waiting.append("merge_status_unknown")
    if s.get("unresolved_threads") is None:
        waiting.append("discussions_unknown")
    elif s.get("unresolved_threads"):
        hard.append("unresolved_threads")
    if votes["changes_requested"]:
        hard.append("changes_requested")
    if votes["missing"]:
        waiting.append("review_required")
    if revision is None:
        revision = {"round": 1, "mode": "initial", "paths": list(change["paths"]),
                    "prior_head": None, "reapproval": "initial"}
    escalating = bool(hard) and revision["round"] >= policy["max_rounds"]
    if escalating:
        hard.append("manual_replan")
    if s["merged"] or s.get("closed"):
        status = "merged" if s["merged"] else "closed"
    elif escalating:
        status = "escalated"
    elif hard:
        status = "blocked"
    elif waiting:
        status = "waiting"
    else:
        status = "ready"
    return {**{k: s[k] for k in ("repository", "number", "base", "head", "merged", "merge_sha")},
            **result, "change": change, "policy_id": policy_id(policy), "checks": checks, "roles": roles,
            "quorum": votes, "revision": revision, "review_origin": review_origin, "findings": list(findings),
            "blockers": hard, "pending": waiting, "status": status, "ready": status == "ready"}
