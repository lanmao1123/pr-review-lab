"""对变更元数据做可解释的教学判断。没有审批、推送或合并接口。"""
from dataclasses import dataclass
from fnmatch import fnmatchcase
import json
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON 的键重复了 {key!r}")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def nonempty(s):
    return isinstance(s, str) and bool(s.strip())


def valid_policy(cfg):
    fields = {"max_files", "max_lines", "protected_names", "protected_globs", "proof_required"}
    if not isinstance(cfg, dict) or set(cfg) != fields:
        raise ValueError(f"策略字段应为 {sorted(fields)}")
    for k in ("max_files", "max_lines"):
        if type(cfg[k]) is not int or cfg[k] < 0:
            raise ValueError(f"{k} 要求非负整数")
    for k in ("protected_names", "protected_globs"):
        if not isinstance(cfg[k], list) or not cfg[k] or not all(map(nonempty, cfg[k])):
            raise ValueError(f"{k} 应为非空的字符串列表")
    proofs = cfg["proof_required"]
    if not isinstance(proofs, dict) or not all(nonempty(k) and nonempty(v) for k, v in proofs.items()):
        raise ValueError("proof_required 应当是路径模式与证据名的映射")
    return cfg


def read_policy(path=None, calibrated=False, calibration=None):
    cfg = valid_policy(load(path or DATA / "policy.json"))
    if calibrated:
        extra = load(calibration or DATA / "calibration.json")
        if not isinstance(extra, dict) or set(extra) != {"proof_required"}:
            raise ValueError("需提供 proof_required 的校准规则")
        more = valid_policy({**cfg, **extra})["proof_required"]
        if any(k in cfg["proof_required"] and cfg["proof_required"][k] != v for k, v in more.items()):
            raise ValueError("同一路径的证据要求冲突，请人工核对策略")
        cfg["proof_required"].update(more)
    return cfg


@dataclass(frozen=True)
class Change:
    paths: tuple[str, ...]
    lines: int
    author: str = "unknown"
    review: str = "unknown"
    ci: str = "unknown"
    proof: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def assess(change, cfg):
    if type(change.lines) is not int or change.lines < 0:
        raise ValueError("行数必须为非负整数")
    reasons = []
    if not change.paths:
        reasons.append("没有变更")
    if len(change.paths) > cfg["max_files"]:
        reasons.append(f"文件数超过 {cfg['max_files']}")
    if change.lines > cfg["max_lines"]:
        reasons.append(f"差异行超过 {cfg['max_lines']}")
    if change.author != "writer":
        reasons.append("未确认发起人为有写权限的真人")
    if change.review != "pass":
        reasons.append("AI 审查未通过或未知")
    if change.ci != "pass":
        reasons.append("CI 未通过或未知")
    reasons.extend(change.warnings)
    protected = []
    missing = set()
    for path in change.paths:
        if (not nonempty(path) or path.startswith("/") or "\\" in path
                or any(p in ("", ".", "..") for p in path.split("/"))):
            raise ValueError("变更路径需要使用仓库内的相对路径与正斜杠")
        if (set(path.split("/")).intersection(cfg["protected_names"])
                or any(fnmatchcase(path, pat) for pat in cfg["protected_globs"])):
            protected.append(path)
        for pat, evidence in cfg["proof_required"].items():
            if fnmatchcase(path, pat) and evidence not in change.proof:
                missing.add(evidence)
    if protected:
        reasons.append(f"受保护路径 {len(protected)} 项")
    reasons.extend(f"缺少证据 {key}" for key in sorted(missing))
    return {
        "observe_only": True, "files": len(change.paths), "lines": change.lines,
        "author": change.author, "review": change.review, "ci": change.ci,
        "protected": protected, "missing_proof": sorted(missing), "reasons": reasons,
        "suggested_people": 2 if reasons else 1,
        "status": "manual_review" if reasons else "eligible_in_simulation",
    }
