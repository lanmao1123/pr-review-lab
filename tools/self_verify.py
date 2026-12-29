"""Offline self-check of the ReviewLab index. No code from scanned blobs is executed."""
import ast
from collections import Counter
import json
import os
import re
from pathlib import PurePosixPath
import sys

from reviewlab import gitdiff, safety
from reviewlab.team_model import BLOCK_PATH

_LOCAL = {"reviewlab", "tools", "tests", "lab", "exercise", "project"}
_MANIFESTS = {"pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock",
              "poetry.lock", "uv.lock", "pdm.lock", "environment.yml"}
_DANGEROUS = {"eval", "exec", "compile", "__import__", "builtins.eval", "builtins.exec",
              "os.system", "os.popen", "pickle.load", "pickle.loads", "marshal.loads",
              "subprocess.getoutput", "subprocess.getstatusoutput", "importlib.import_module"}


def _python(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {"invalid_python"}
    issues, aliases = set(), {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom) and node.level:
            continue
        for entry in node.names:
            if isinstance(node, ast.ImportFrom):
                name = node.module + "." + entry.name
                alias = entry.asname or entry.name
            else:
                name = entry.name if entry.asname else entry.name.split(".")[0]
                alias = entry.asname or name
            aliases[alias] = name
            if entry.name == "*" or name.split(".")[0] not in sys.stdlib_module_names | _LOCAL:
                issues.add("unreviewed_import")

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        attrs = []
        while isinstance(function, ast.Attribute):
            attrs.insert(0, function.attr)
            function = function.value
        if not isinstance(function, ast.Name):
            continue
        name = ".".join([aliases.get(function.id, function.id), *attrs])
        if name in _DANGEROUS:
            issues.add("unsafe_call")
        if name.startswith("subprocess."):
            for arg in node.keywords:
                if arg.arg is None or (arg.arg == "shell" and not (
                        isinstance(arg.value, ast.Constant) and arg.value.value is False)):
                    issues.add("unsafe_shell")
            if name == "subprocess.Popen" and len(node.args) >= 9:
                issues.add("positional_shell")
    return issues


def scan(path, data):
    """Only fixed labels may leave the scanner, even for paths and parse failures."""
    name = PurePosixPath(path).name.casefold()
    issues = set()
    if BLOCK_PATH.search(path) or not path.isprintable() or safety.sensitive(path):
        issues.add("sensitive_path")
    if name in _MANIFESTS or name.startswith(("requirements", "constraints")):
        issues.add("dependency_manifest")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return issues | {"unreadable"}
    if "\0" in text:
        return issues | {"binary"}
    if any(safety.sensitive(line) for line in text.splitlines()):
        issues.add("credential_pattern")
    if name.endswith((".py", ".pyw", ".pyi")):
        issues.update(_python(text))
    return issues


def verify_revision(event):
    """Prove which object is being tested before running either job."""
    def sha(value):
        if not re.fullmatch("[a-f0-9]{40}", value) or not int(value, 16):
            raise ValueError("invalid event SHA")
        return value

    def git(*args):
        return gitdiff.read_git(".", *args).decode("ascii").strip()

    name = event.get("GITHUB_EVENT_NAME")
    tested = sha(event.get("GITHUB_SHA", ""))
    if git("rev-parse", "HEAD") != tested:
        raise ValueError("checkout mismatch")
    if name == "push" and tested == event.get("PUSH_HEAD"):
        return {"event": name, "tested": tested, "head": tested}
    if name != "pull_request":
        raise ValueError("unrecognized event or push mismatch")
    base = sha(event.get("PR_BASE", ""))
    head = sha(event.get("PR_HEAD", ""))
    if git("show", "-s", "--format=%P", "HEAD").split() != [base, head]:
        raise ValueError("unexpected merge parents")
    ancestor = sha(git("merge-base", "--all", base, head))
    return {"event": name, "tested": tested, "base": base, "head": head, "merge_base": ancestor}


def main():
    if gitdiff.read_git(".", "rev-parse", "--show-prefix").rstrip(b"\n"):
        raise ValueError("run from the repository root")
    records = gitdiff.read_git(".", "ls-files", "--stage", "-z").split(b"\0")
    if records[-1] or len(records) < 2:
        raise ValueError("missing index")
    counts = Counter()
    total = 0
    for record in records[:-1]:
        meta, raw = record.split(b"\t", 1)
        mode, oid, stage = meta.decode("ascii").split()
        if stage != "0" or mode != "100644":
            counts["unexpected_mode_or_stage"] += 1
            continue
        size = int(gitdiff.read_git(".", "cat-file", "-s", oid))
        total += size
        if size > 2 * 1024 * 1024 or total > 16 * 1024 * 1024:
            raise ValueError("scan budget exceeded")
        data = gitdiff.read_git(".", "cat-file", "blob", oid)
        if size != len(data):
            raise ValueError("short read")
        counts.update(scan(raw.decode("utf-8"), data))
    print(json.dumps({"entries": len(records) - 1, "issues": counts}, sort_keys=True))
    return int(bool(counts))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--revision"]:
            print(json.dumps(verify_revision(os.environ), sort_keys=True))
        elif not sys.argv[1:]:
            sys.exit(main())
        else:
            sys.exit("Unknown option")
    except Exception:
        sys.exit("Revision check or index scan incomplete")
