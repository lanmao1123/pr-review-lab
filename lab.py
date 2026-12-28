#!/usr/bin/env python3
"""PR 审批实践课，Python 3.10+，离线优先。"""
import argparse
import json
import subprocess
import sys

from reviewlab import model
from reviewlab.claude import ask
from reviewlab.evaluation import evaluate
from reviewlab.gitdiff import inspect
from reviewlab.policy import Change, DATA, assess, load, read_policy

SDK = "https://github.com/anthropics/claude-agent-sdk-python"
NOTICE = "仅供观察，不会批准或合并。真人参与数包含符合条件的作者。"


def replay():
    results = []
    for item in load(DATA / "replay.json"):
        sample = Change(tuple(item["paths"]), item["added"] + item["deleted"],
                        "writer", item["review"], "pass")
        prediction = assess(sample, read_policy())
        results.append({
            **item,
            "pr_url": f"{SDK}/pull/{item['number']}",
            "run_url": f"{SDK}/runs/{item['run']}",
            "simulation": prediction,
        })
    return results


def simulate(args):
    if not (1 <= args.files <= 10000):
        raise ValueError("模拟文件数限 1 到 10000")
    paths = (args.path,) + tuple(f"src/demo_{i}.py" for i in range(1, args.files))
    return assess(Change(paths, args.lines, args.author, args.review, args.ci, tuple(args.proof)),
                  read_policy(args.policy, args.calibrated))


def local(args):
    data = inspect(args.repo, args.base, args.head)
    change = Change(data["paths"], data["lines"], args.author, args.review, args.ci,
                    tuple(args.proof), data["warnings"])
    return {**data, **assess(change, read_policy(args.policy, args.calibrated))}


def run_demo():
    return {
        "replay": replay(),
        "simulation": [
            {"case": name, **assess(Change(tuple(f"src/p{i}.py" for i in range(n)), lines,
                                           "writer", "pass", "pass"), read_policy())}
            for name, n, lines in [("50 个文件", 50, 120), ("51 个文件", 51, 120),
                                   ("4000 行", 6, 4000), ("4001 行", 6, 4001)]
        ],
        "evaluation": evaluate(),
    }


def show_replay(rows):
    print("真实记录｜Anthropic 的 Python SDK，两个 PR 的 AI 代码审查均通过")
    for r in rows:
        print(f"#{r['number']}  {r['label']}  ·  {len(r['paths'])} 个文件  +{r['added']} / −{r['deleted']}")
        verdict = "Claude 已批准" if r["claude_approved"] else "Claude 未给批准票"
        print(f"  {verdict}，真人 {r['seats']} 人（作者外 {r['extra']} 人）。{r['note']}")
        print(f"  {r['run_url']}")
    print("以上为公开运行记录快照。教学规则在本地单独运行。")


def show_eval(report):
    r = report["reproduction"]
    print("教学反例｜异步保存时从工程 A 切换到 B，单位 mA")
    print(f"  预期 {r['intended']}，实际 {r['actual']}")
    print(f"  有值改为 12？{'是' if r['weak_check'] else '否'}    写入目标正确？{'是' if r['target_verified'] else '否'}")
    print(f"独立评估｜{report['n']} 条教学样本，检查写入目标证据的作用")
    for key, label in (("before", "校准前"), ("after", "校准后")):
        stage = report[key]
        print(f"  {label}  漏判 {len(stage['misses'])}  误报 {len(stage['false_alarms'])}")
        for row in stage["misses"]:
            print(f"    漏判 {row['id']} · {row['why']}")
        for row in stage["false_alarms"]:
            print(f"    误报 {row['id']} · {row['why']}")
    print("教学基线通过，仍需人工决定。" if report["passes_baseline"]
          else "尚未达到零漏判教学基线，保留当前人工审批。")


def show_result(r):
    if "head" in r:
        print(f"共同祖先 {r['merge_base'][:12]}    候选版本 {r['head'][:12]}")
    print(f"{r['files']} 个文件，{r['lines']} 行差异。发起人 {r['author']}，审查 {r['review']}，CI {r['ci']}")
    print(f"教学策略建议 {r['suggested_people']} 人参与。")
    for reason in r["reasons"]:
        print("  •", reason)
    for path in r["protected"][:5]:
        print("    ", repr(path))
    if not r["reasons"]:
        print("  在给定条件下符合减少额外人工参与的模拟规则。")


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, epilog=NOTICE, allow_abbrev=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd, desc in (
        ("demo", "一键离线回放、规则实验与质量反馈"),
        ("replay", "查看两条官方 PR 的审批记录快照"),
        ("simulate", "修改路径、行数、文件数或信号进行演练"),
        ("check", "在本地 Git 仓库中只读比较已提交变更"),
        ("evaluate", "用标注样本验证校准前后的策略"),
        ("claude", "可选联网，仅将合成练习补丁发送至 Claude Code"),
        ("model", "预览固定教学补丁，或选择 OpenAI 兼容接口进行独立审查"),
    ):
        p = sub.add_parser(cmd, help=desc, description=desc, allow_abbrev=False)
        if cmd == "claude":
            p.add_argument("--send-example", action="store_true", help="确认外发固定示例，可能产生 API 费用")
            continue
        p.add_argument("--json", action="store_true", help="输出 JSON")
        if cmd == "model":
            p.add_argument("--case", choices=["before", "after"], required=True, help="选择教学补丁")
            group = p.add_mutually_exclusive_group()
            group.add_argument("--preview", action="store_true", help="仅预览请求体，不联网")
            group.add_argument("--send-example", action="store_true", help="确认外发固定示例，可能产生模型费用")
            continue
        if cmd == "evaluate":
            p.add_argument("--dataset", help="自定义评估样本 JSON")
            p.add_argument("--policy", help="校准前策略 JSON")
            p.add_argument("--calibration", help="附加证据要求 JSON")
            p.add_argument("--require-baseline", action="store_true", help="校准后有漏判时返回 1")
        if cmd not in ("simulate", "check"):
            continue
        if cmd == "check":
            p.add_argument("--repo", default=".", help="本地受信 Git 仓库路径")
            p.add_argument("--base", required=True, help="本地目标分支或提交 SHA")
            p.add_argument("--head", default="HEAD", help="本地候选版本，默认 HEAD")
        else:
            p.add_argument("--files", type=int, default=6, help="文件总数，默认 6")
            p.add_argument("--lines", type=int, default=120, help="总差异行数，默认 120")
            p.add_argument("--path", default="src/business.py", help="模拟的首个路径，其他均为普通代码")
        p.add_argument("--author", choices=("unknown", "writer", "external", "bot"),
                       default="writer" if cmd == "simulate" else "unknown", help="writer 指有写权限的真人")
        for arg in ("review", "ci"):
            p.add_argument("--" + arg, choices=("unknown", "pass", "fail"),
                           default="pass" if cmd == "simulate" else "unknown", help="人工提供对应版本的信号")
        p.add_argument("--proof", action="append", default=[], help="已核验的证据名，可重复")
        p.add_argument("--policy", help="受信 JSON 策略路径")
        p.add_argument("--calibrated", action="store_true", help="附加写入目标验证规则")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        if args.cmd == "claude":
            print(ask(args.send_example))
            return 0
        if args.cmd == "model":
            result = model.review(args.case, args.preview, args.send_example)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                model.show(result)
            return 0
        if args.cmd == "demo":
            result = run_demo()
        elif args.cmd == "replay":
            result = replay()
        elif args.cmd == "evaluate":
            result = evaluate(args.dataset, args.policy, args.calibration)
        elif args.cmd == "simulate":
            result = simulate(args)
        else:
            result = local(args)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(NOTICE, "\n")
            if args.cmd == "demo":
                show_replay(result["replay"])
                print("\n策略实验｜仅改变一项条件，假设发起人有写权限且审查和 CI 均通过")
                for row in result["simulation"]:
                    print(f"  {row['case']:10}  {row['suggested_people']} 人参与")
                print()
                show_eval(result["evaluation"])
            elif args.cmd == "replay":
                show_replay(result)
            elif args.cmd == "evaluate":
                show_eval(result)
            else:
                show_result(result)
        if args.cmd == "evaluate" and args.require_baseline and not result["passes_baseline"]:
            return 1
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"无法完成判断，请保留人工审核。{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
