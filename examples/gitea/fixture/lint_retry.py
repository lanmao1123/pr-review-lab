"""Local AST rule for the fixture only. No model requests or imports of target code."""
import argparse
import ast
from pathlib import Path


def inspect_retry(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for loop in ast.walk(tree):
        if not isinstance(loop, ast.For) or not isinstance(loop.target, ast.Name):
            continue
        for node in loop.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(t, ast.Name) and t.id == "request_id" for t in node.targets):
                continue
            if any(isinstance(v, ast.Name) and v.id == loop.target.id for v in ast.walk(node.value)):
                print(f"本地规则 RETRY001 · {path}:{node.lineno} · 每次重试更换请求标识，响应丢失可能重复记账")
                return 1
    print(f"本地规则 RETRY001 · {path} · 未发现请求标识依赖重试序号")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, nargs="?", default=Path("payment/retry.py"))
    raise SystemExit(inspect_retry(parser.parse_args().target))
