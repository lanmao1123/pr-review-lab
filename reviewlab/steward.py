"""Plan repairs and test a proposed patch in a temporary index. Never push or merge."""
from pathlib import Path
import os
import subprocess
import tempfile

from . import gitdiff
from .gate import require, SHA


def tasks(report):
    """Return actions that are possible in this state, not fictional successful fixes."""
    if report["status"] in ("merged", "closed"):
        return []
    if "manual_replan" in report["blockers"]:
        return [{"action": "manual_replan", "detail": "已到复查上限，停止自动修复，交给维护者重新评估。"}]
    queue = []
    for name, state in report["checks"].items():
        if state != "fail":
            continue
        detail = "核对失败记录，定位首次失败的断言，提交最小修复后重跑同一检查。"
        if name == report["roles"]["security"]:
            detail = "请安全负责人核实扫描告警，修复后重新扫描，禁止绕过检查。"
        elif name == report["roles"]["ai"]:
            detail = "检查审查意见和模型状态，补充反例后在新版本复查。"
        queue.append({"action": "fix_check", "check": name, "detail": detail})
    if "merge_conflict" in report["blockers"]:
        queue.append({"action": "resolve_conflicts",
                      "detail": "在独立副本对齐目标分支，检查冲突两侧意图，解决后重跑必要检查。"})
    if report["findings"] or {"changes_requested", "unresolved_threads"} & set(report["blockers"]):
        queue.append({"action": "address_feedback", "detail": "核实审查意见与复现步骤，逐项补充修改或反证。"})
    if set(report["blockers"]) & {"conflict_marker", "security_alert", "scan_incomplete"}:
        queue.append({"action": "inspect_diff", "detail": "核查安全信号与扫描范围，不能用人工票覆盖阻断。"})
    return queue


def probe(repo, base, head, patch=None):
    """Use an empty bare repo with read-only access to objects, no working tree or repo drivers."""
    require(all(isinstance(x, str) and SHA.fullmatch(x) for x in (base, head)),
            "修复检查必须提供完整的目标和候选版本")
    require(all(gitdiff.commit(repo, x) == x for x in (base, head)), "修复目标已改变")
    objects = gitdiff.read_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    objects = os.fsdecode(objects.rstrip(b"\n"))
    require(os.pathsep not in objects and os.path.isabs(objects), "目标对象目录异常")
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    with tempfile.TemporaryDirectory(prefix="reviewlab-") as scratch:
        def git(*args, data=None, codes=(0,)):
            cmd = ["git", "--no-pager", "-C", scratch, "-c", "protocol.allow=never",
                   "-c", f"core.hooksPath={os.devnull}", *args]
            proc = subprocess.run(cmd, env=env, capture_output=True, input=data, timeout=30)
            require(proc.returncode in codes, "无法完成隔离检查，需 Git 2.38+ 和完整对象库")
            return proc
        fmt = "sha256" if len(head) == 64 else "sha1"
        git("init", "--quiet", "--bare", "--template=", f"--object-format={fmt}")
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = objects
        result = {"base": base, "head": head, "patch_applies": None, "changed": []}
        def conflicts(candidate):
            out = git("merge-tree", "--write-tree", "--name-only", "-z", base, candidate, codes=(0, 1))
            fields = out.stdout.split(b"\0")[1:]
            names = []
            for name in fields:
                if not name:
                    break
                names.append(name.decode("utf-8"))
            require(out.returncode == 0 or names, "合并探测不完整，需人工核查")
            return names
        result["conflicts"] = conflicts(head)
        if patch is None:
            return result
        file = Path(patch)
        require(not file.is_symlink() and file.is_file() and 0 < file.stat().st_size <= 262144,
                "请提供不超过 256 KiB 的修复补丁")
        git("read-tree", head)
        proposed = git("apply", "--cached", "--whitespace=nowarn", "-", data=file.read_bytes(), codes=(0, 1, 128))
        result["patch_applies"] = proposed.returncode == 0
        if result["patch_applies"]:
            changed = git("diff", "--cached", "--no-renames", "--name-only", "-z", head, "--")
            result["changed"] = changed.stdout.decode("utf-8").split("\0")[:-1]
            require(result["changed"], "补丁没有实际变更")
            tree = git("write-tree").stdout.decode().strip()
            # Temporary object only. The user's branches, index and object store are never modified.
            env.update(GIT_AUTHOR_NAME="ReviewLab", GIT_AUTHOR_EMAIL="check@example.invalid",
                       GIT_COMMITTER_NAME="ReviewLab", GIT_COMMITTER_EMAIL="check@example.invalid")
            candidate = git("commit-tree", tree, "-p", head, "-m", "isolated patch check")
            result["remaining_conflicts"] = conflicts(candidate.stdout.decode().strip())
        return result
