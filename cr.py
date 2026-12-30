"""基于证据的只读代码评审，练习数据和本地仓库严格分开。"""
import argparse
import json
import subprocess
import sys

from reviewlab.pipeline import DATA, local, replay


def explain(report):
    print("仅观察，未向平台投票、合并或发送代码。")
    if report["mode"] == "exercise":
        print(f"GitHub 练习 PR #1，基线 {report['base'][:8]}，离线模型记录与本地受控行为对照")
        for case in report["cases"]:
            title = "初版" if case["case"] == "before" else "修复版"
            print(f"\n{title} {case['head'][:8]}   模型回放 {case['model_risk'] or '无记录'}")
            print(f"  未切换 {case['control']}    切换到 B {case['switched']}    每组运行 2 次")
            print(f"  {case['signal_count']} 条信号归为 {len(case['findings'])} 个疑点")
            for row in case["findings"]:
                print(f"  {row['path']}:{row['line']}  写错工程   {'、'.join(row['sources'])}")
            print("  " + {"request_fix": "高风险，反例可复现，请先修复。",
                           "needs_evidence": "证据不足或存在分歧，请人工核验。",
                           "recheck_passed": "本项反例复验通过，仍需人工核对其他风险。"}[case["result"]])
        if report["regression_resolved"]:
            print("\n同一项写入目标回归在修复后消失。单项复验不能代表完整 CI 通过。")
        else:
            print("\n证据不完整，不能认定该回归已关闭。")
        return
    print(f"本地观察  base {report['base']}  head {report['head']}")
    policy = report["policy"]
    print(f"{policy['files']} 个文件，{policy['lines']} 行差异。"
          f"{report['signal_count']} 条外部信号归为 {len(report['findings'])} 项。")
    for row in report["findings"]:
        path = json.dumps(row["path"], ensure_ascii=False)
        print(f"  {path}:{row['line']} {row['side']}  {row['issue']}  来源 {'、'.join(row['sources'])}")
        for detail in row.get("details", []):
            print(f"    依据 {detail['evidence']}\n    复验 {detail['test']}")
    print("优先复核" if report["tier"] == "priority" else "常规人工复核")
    print("。".join(policy["reasons"]))
    print("本地观察未运行目标代码，外部意见均待验证，保持原有审批要求。")


def main():
    if sys.argv[1:2] and sys.argv[1] in ("demo", "run", "steward", "suggest", "outcomes"):
        from reviewlab.__main__ import main as workflow
        raise SystemExit(workflow(sys.argv[1:]))
    parser = argparse.ArgumentParser(description=__doc__, epilog="通用工作流请执行 python3 cr.py run --help，断网演练可运行 python3 cr.py demo")
    parser.add_argument("--reviews", help="回放目录，含 before.json 和 after.json")
    parser.add_argument("--repo", help="受信的本地 Git 仓库，使用时须指定 --base")
    parser.add_argument("--base", help="目标分支或完整 SHA")
    parser.add_argument("--head", help="候选分支或 SHA，默认 HEAD")
    parser.add_argument("--findings", help="已绑定提交的本地 JSON 发现记录")
    parser.add_argument("--policy", help="自己维护的本地策略 JSON")
    parser.add_argument("--json", action="store_true", help="输出结构化结果")
    args = parser.parse_args()
    if args.repo is not None:
        if not args.repo or not args.base or args.reviews is not None:
            parser.error("本地评审需要 --repo 和 --base，不能混用教学回放目录")
    elif any(x is not None for x in (args.base, args.head, args.findings, args.policy)):
        parser.error("本地评审参数需要指定 --repo 和 --base")
    try:
        if args.repo:
            report = local(args.repo, args.base, args.head or "HEAD", args.findings, args.policy)
        else:
            report = replay(args.reviews or DATA / "recorded")
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired) as err:
        if type(err) is ValueError and str(err).isprintable():
            parser.error(str(err))
        parser.error("读取输入或 Git 检查失败，请核对文件、编码、提交与目录。")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        explain(report)


if __name__ == "__main__":
    main()
