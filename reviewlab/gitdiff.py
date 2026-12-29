"""仅比较已提交的 Git 对象。重命名按删、增两条路径保守计数。"""
import os
from pathlib import Path
import subprocess
import re


def read_git(repo, *args):
    # 从绝对路径指定仓库，忽略调用者注入的同名 Git 环境变量。
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "HOME")
           if k in os.environ}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, LC_ALL="C")
    command = ["git", "--no-pager", "-C", str(Path(repo).resolve()),
               "-c", "protocol.allow=never", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=/dev/null", *args]
    result = subprocess.run(command, capture_output=True, env=env, timeout=30)
    if result.returncode:
        raise ValueError("读取 Git 失败。检查本地仓库、提交名称与完整历史，不会自动拉取。")
    return result.stdout


def commit(repo, rev):
    # 不接受任意 revision 表达式，限制在简单分支、标签、SHA 或 HEAD~N。
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*(?:~[0-9]+)?", rev) or ".." in rev:
        raise ValueError("使用简单分支名、提交 SHA 或 HEAD~N")
    return read_git(repo, "rev-parse", "--verify", "--end-of-options", rev + "^{commit}").strip().decode()


def inspect(repo, base, head):
    base_hash, head_hash = commit(repo, base), commit(repo, head)
    roots = read_git(repo, "merge-base", "--all", base_hash, head_hash).decode().splitlines()
    if len(roots) != 1:
        raise ValueError("无法确定唯一共同祖先，需人工处理")
    opts = ["--no-color", "--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
            "--diff-algorithm=myers", "-z", roots[0], head_hash, "--"]
    counts = read_git(repo, "diff", "--numstat", *opts)
    raw = read_git(repo, "diff", "--raw", *opts).split(b"\0")
    flags = set()
    paths = []
    lines = 0
    for row in counts.split(b"\0"):
        if not row:
            continue
        add, remove, path = row.split(b"\t", 2)
        paths.append(path.decode("utf-8"))
        if b"-" in (add, remove):
            flags.add("含二进制文件，差异行仅统计文本")
        else:
            lines += int(add) + int(remove)
    if len(raw) != 2 * len(paths) + 1 or raw[-1]:
        raise ValueError("Git 变更记录不完整")
    for i, path in enumerate(paths):
        if raw[2*i+1].decode("utf-8") != path:
            raise ValueError("Git 路径与统计结果不一致")
        old, new = raw[2*i].lstrip(b":").split()[:2]
        if {old, new} - {b"000000", b"100644"}:
            flags.add("含可执行文件、链接或子模块")
    return {"base": base_hash, "merge_base": roots[0], "head": head_hash,
            "paths": tuple(paths), "lines": lines, "warnings": tuple(sorted(flags))}
