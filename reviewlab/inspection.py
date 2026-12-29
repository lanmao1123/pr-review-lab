"""Read Git objects only. Never run tests, hooks or scripts from a candidate tree."""
import hashlib
import re

from . import gate, gitdiff, safety, team_model
from .gate import LEVELS, classify, matches, policy_id, require

_GUARD = re.compile(r"^\s*(?:if\b|unless\b|assert\b|guard\b|require\s*\(|throw\b)")
_MARKER = re.compile(r"^(?:<{7} |>{7} |\|{7} )")
_MAX_BLOB = 2 * 1024 * 1024
_MAX_TOTAL = 16 * 1024 * 1024


def report_path(path):
    if not gate._valid_path(path) or team_model.BLOCK_PATH.search(path) or safety.unsafe_outbound(path):
        return "withheld/" + hashlib.sha256(path.encode()).hexdigest()
    return path


def _within_budget(repo, diff):
    if diff["warnings"] or len(diff["paths"]) > 128 or diff["lines"] > 20000:
        return False
    data = gitdiff.read_git(repo, "diff", "--raw", "--no-abbrev", "--no-renames",
                            "--no-ext-diff", "--no-textconv", "-z", diff["merge_base"], diff["head"], "--")
    objects = {oid for row in data.split(b"\0")[::2] if row
               for oid in row.split()[2:4] if oid.strip(b"0")}
    size = 0
    for oid in objects:
        n = int(gitdiff.read_git(repo, "cat-file", "-s", oid.decode("ascii")))
        size += n
        if n > _MAX_BLOB or size > _MAX_TOTAL:
            return False
    return True


def _scan_file(repo, diff, path, rules):
    patch = gitdiff.read_git(repo, "--literal-pathspecs", "diff", "--no-color", "--no-ext-diff",
                             "--no-textconv", "--no-relative", "--no-renames", "--unified=0",
                             "--output-indicator-new=+", "--output-indicator-old=-",
                             "--output-indicator-context= ", diff["merge_base"], diff["head"], "--", path)
    signals = set()
    hunk = False
    count = 0
    for line in patch.decode("utf-8").split("\n"):
        if line.startswith("@@ "):
            hunk = True
        if not hunk or not line.startswith(("-", "+")):
            continue
        count += 1
        if len(line) > 16384:
            signals.add("scan_incomplete")
            continue
        side, body = ("added" if line[0] == "+" else "removed"), line[1:]
        if side == "added" and safety.sensitive(body):
            signals.add("security_alert")
        if side == "added" and _MARKER.match(body):
            signals.add("conflict_marker")
        if side == "removed" and _GUARD.search(body):
            signals.add("guard_removed")
        for name, rule in rules.items():
            if (rule["side"] == side and matches(path, rule["paths"])
                    and any(term in body for term in rule["contains"])):
                signals.add(name)
    return count, signals


def inspect_change(repo, diff, policy):
    signals = set()
    if _within_budget(repo, diff):
        checked = 0
        for path in diff["paths"]:
            try:
                count, found = _scan_file(repo, diff, path, policy.get("signal_terms", {}))
            except UnicodeDecodeError:
                signals.add("scan_incomplete")
                break
            signals.update(found)
            checked += count
        if checked != diff["lines"]:
            signals.add("scan_incomplete")
    else:
        signals.add("scan_incomplete")
    paths = [report_path(path) for path in diff["paths"]]
    if tuple(paths) != tuple(diff["paths"]):
        signals.add("scan_incomplete")
    return {"paths": paths, "lines": diff["lines"],
            "warnings": list(diff["warnings"]), "signals": sorted(signals)}


def revision(repo, s, change, policy, previous):
    """Diff focus is an aid for humans, never a substitute for full-PR safety checks."""
    if not previous:
        return {"mode": "initial", "round": 1, "paths": change["paths"],
                "reapproval": "initial", "prior_head": None}
    require(s["repository"] == previous["repository"] and s["number"] == previous["number"],
            "上轮证据属于其他仓库或 PR")
    old = previous["head"]
    paths = change["paths"]
    if s["base"] != previous["base"] or policy_id(policy) != previous["policy_id"]:
        mode, reason = "full", "base_or_policy_changed"
    elif previous.get("intent_id") != s.get("intent_id"):
        mode, reason = "full", "intent_changed"
    elif old == s["head"]:
        mode, reason = "refresh", "same_head"
        paths = []
    else:
        try:
            delta = gitdiff.inspect(repo, old, s["head"])
        except ValueError:
            delta = None
        if delta is None:
            mode, reason = "full", "previous_commit_unavailable"
        elif delta["merge_base"] != old:
            mode, reason = "full", "history_rewritten"
        else:
            paths = [report_path(path) for path in delta["paths"]]
            before = previous["change"]
            raised = LEVELS.index(classify(change, policy)["risk"]) > LEVELS.index(previous["risk"])
            expanded = (raised or set(paths) - set(before["paths"]) or
                        set(change["signals"]) - set(before["signals"]) or change["warnings"])
            mode, reason = ("full", "scope_or_risk_changed") if expanded else ("delta", "same_scope")
            if expanded:
                paths = change["paths"]
    rounds = previous["revision"]["round"] + int(old != s["head"])
    return {"mode": mode, "round": rounds, "paths": paths, "reapproval": reason, "prior_head": old}
