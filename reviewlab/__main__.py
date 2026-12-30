"""Run a generic PR review without executing candidate code."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from . import batches, demo, flow, gate, gitea, github, gitdiff, outcomes, render, repair, ship, steward
from .model import unique
from .pipeline import read_json


def parser():
    root = argparse.ArgumentParser(description="通用 PR 检查、风险分级、修复验证和发布回测", allow_abbrev=False)
    commands = root.add_subparsers(dest="command", required=True)
    trial = commands.add_parser("demo", help="断网演练内循环，不创建仓库或 PR")
    trial.add_argument("--json", action="store_true")
    show = commands.add_parser("ship-demo", help="断网演练 Ship 的三档风险、失败阻断和复审")
    show.add_argument("--json", action="store_true")
    run = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    run.add_argument("--repo", required=True, help="已有完整 base 与 head 对象的本地 Git 仓库")
    sources = run.add_mutually_exclusive_group(required=True)
    sources.add_argument("--github", help="只读访问 GitHub.com，填写 owner/repo")
    sources.add_argument("--gitea", help="只读采集 Gitea 同仓 PR，填写 owner/repo")
    run.add_argument("--gitea-url", help="可信 Gitea 根地址，须显式指定，令牌由 GITEA_TOKEN 提供")
    sources.add_argument("--snapshot", type=Path, help="本地可信采集器提供的离线 JSON 快照")
    run.add_argument("--use-gh", action="store_true", help="可信本机使用已登录 gh 核对讨论及 Actions")
    run.add_argument("--pr", type=int, help="GitHub 或 Gitea PR 编号")
    run.add_argument("--expect-head", help="事件携带的候选完整 SHA，改变则中止")
    run.add_argument("--expect-base", help="事件携带的基线完整 SHA，改变则中止")
    config = run.add_mutually_exclusive_group()
    config.add_argument("--policy", type=Path, help="可信策略文件，勿使用来自候选分支的配置")
    config.add_argument("--base-policy", help="从 --expect-base 指定的 Git 对象读取仓库内策略")
    model = run.add_mutually_exclusive_group()
    model.add_argument("--review-report", type=Path, help="导入团队模型报告，只提供发现，不抵消检查")
    model.add_argument("--send-approved", help="手动指定已预览的完整请求摘要，发送一次模型请求，可能计费")
    model.add_argument("--disposition", type=Path, help="经核实的处置 JSON，需绑定当前发现、版本及可信历史")
    model.add_argument("--batch-preview", action="store_true", help="完整分批预览，不请求模型")
    model.add_argument("--batch-approved", help="人工核对整套预览后指定本轮清单摘要")
    model.add_argument("--crew-preview", action="store_true", help="ship 专用，预览两路缺陷审查和影响分类的三次请求")
    model.add_argument("--crew-approved", help="ship 专用，核对完整清单后发送三次独立请求，可能计费")
    run.add_argument("--batch-cache", type=Path, help="受信控制端专用的仓外私有缓存目录")
    run.add_argument("--history", type=Path, help="可选私有 SQLite 历史库，保存在被评审仓库外")
    run.add_argument("--require-ready", action="store_true", help="未满足合并条件时返回退出码 1")
    run.add_argument("--json", action="store_true")
    run.add_argument("--out", type=Path, help="独占创建本次 JSON 报告，不覆盖旧证据")
    commands.add_parser("run", parents=[run], help="核对指定仓库的一版 PR", allow_abbrev=False)
    commands.add_parser("ship", parents=[run], help="独立复核、可选三路审查与风险分级", allow_abbrev=False)
    probe = commands.add_parser("steward", help="在临时 Git 对象库核对冲突和候选补丁")
    probe.add_argument("--repo", required=True)
    probe.add_argument("--base", required=True, help="目标分支完整 SHA")
    probe.add_argument("--head", required=True, help="候选提交完整 SHA")
    probe.add_argument("--patch", help="待核对的修复补丁，必须基于当前候选提交")
    fix = commands.add_parser("suggest", allow_abbrev=False, help="预览修复请求，单独授权后生成并核对候选补丁")
    fix.add_argument("--repo", required=True)
    fix.add_argument("--report", required=True, type=Path, help="run --out 生成的阻断报告")
    fix.add_argument("--diagnosis", default="", help="可选，人工脱敏后的失败断言")
    fix.add_argument("--send-approved", help="已核对的修复请求摘要，可能计费")
    fix.add_argument("--patch-out", type=Path, help="仓库外的新 .patch 文件")
    commands.add_parser("outcomes", help="发布归因、评估集冻结、回测与基线比较，详见 outcomes --help")
    return root


def run(args):
    gate.require((args.pr is not None) == (args.snapshot is None), "远程采集必须配合 --pr，快照不接受 --pr")
    gate.require((args.gitea is not None) == (args.gitea_url is not None),
                 "--gitea 与 --gitea-url 必须一起使用")
    if args.base_policy is not None:
        gate.require(args.expect_base and gate.SHA.fullmatch(args.expect_base)
                     and gate._valid_path(args.base_policy), "读取基线策略需要完整 --expect-base 与相对路径")
        ref = f"{args.expect_base}:{args.base_policy}"
        length = int(gitdiff.read_git(args.repo, "cat-file", "-s", ref))
        gate.require(length <= 262144, "策略过大")
        policy = gate.validate_policy(json.loads(gitdiff.read_git(args.repo, "cat-file", "blob", ref),
                                                 object_pairs_hook=unique))
    else:
        policy = gate.read_policy(args.policy)
    if args.out:
        gate.require(not args.out.exists() and not args.out.is_symlink(), "报告已存在，请使用新文件名")
    if args.history:
        root = Path(args.repo).resolve()
        gate.require(not args.history.resolve().is_relative_to(root), "评审历史需放在目标仓库外部")
    gate.require(not args.use_gh or args.github, "--use-gh 仅用于 GitHub")
    if args.github is not None:
        snapshot = github.fetch_snapshot(args.github, args.pr, policy, use_gh=args.use_gh, repo=args.repo)
        source = "github"
    elif args.gitea is not None:
        snapshot = gitea.collect(args.gitea_url, args.gitea, args.pr, policy,
                                 expected_head=args.expect_head, expected_base=args.expect_base)
        source = "gitea"
    else:
        snapshot = gate.validate_snapshot(read_json(args.snapshot))
        source = "synthetic" if snapshot.get("source") == "synthetic" else "snapshot"
    gate.require(bool(args.batch_cache) == (args.batch_approved is not None), "分批发送须单独指定私有缓存目录")
    if args.crew_preview or args.crew_approved is not None:
        gate.require(args.command == "ship" and args.expect_base == snapshot["base"]
                     and args.expect_head == snapshot["head"], "三路审查必须使用 ship 并固定 --expect-base 与 --expect-head")
        if args.crew_preview:
            gate.require(args.out and not args.out.resolve().is_relative_to(Path(args.repo).resolve())
                         and not args.require_ready, "请指定仓外 --out 保存完整预览，预览不能作门禁")
            plan = ship.plan(args.repo, snapshot, policy)
            with os.fdopen(os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                           "w", encoding="utf-8") as stream:
                json.dump(plan, stream, ensure_ascii=False, indent=2)
            print(json.dumps({"preview": True, "requests": list(plan["requests"]), "digest": plan["digest"]}))
            return 0
    batch = None
    if args.batch_preview or args.batch_approved is not None:
        gate.require(args.expect_base == snapshot["base"] and args.expect_head == snapshot["head"]
                     and not snapshot["merged"] and not snapshot.get("closed"),
                     "分批审查必须固定未关闭 PR 的 --expect-base 及 --expect-head")
        if args.batch_preview:
            gate.require(args.out and not args.out.resolve().is_relative_to(Path(args.repo).resolve())
                         and not args.require_ready, "预览须写入仓库外独立 --out，不能用作门禁")
            plan = batches.prepare(args.repo, snapshot["base"], snapshot["head"], policy,
                                   source="provider", intent_id=snapshot.get("intent_id"), **batches.settings())
            with os.fdopen(os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
                stream.write(batches.encode(plan))
            print(json.dumps(batches.manifest(plan), ensure_ascii=False) if args.json else batches.markdown(plan))
            return 0 if plan["covered"] else 1
        gate.require(args.history is not None, "分批调用须保存独立评审历史")
        options = batches.settings()
        batch = batches.ProviderSession(options, args.batch_cache, args.batch_approved)
    review = read_json(args.review_report) if args.review_report else None
    gate.require(args.review_report is None or isinstance(review, dict), "请提供有效的模型意见对象")
    report = flow.assess(args.repo, snapshot, policy, history=args.history,
                         source=source, use_gh=args.use_gh, batch=batch, gitea_url=args.gitea_url,
                         ship_mode=args.command == "ship", crew_approved=args.crew_approved,
                         review=review, disposition=read_json(args.disposition) if args.disposition else None,
                         approved=args.send_approved, expected_head=args.expect_head, expected_base=args.expect_base)
    text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        with os.fdopen(os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       "w", encoding="utf-8") as stream:
            stream.write(text + "\n")
    print(text if args.json else render.markdown(report))
    return int(report.get("incomplete_review", False) or (args.require_ready and not report["ready"]))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "outcomes":
        return outcomes.main(argv[1:])
    args = parser().parse_args(argv)
    try:
        if args.command in ("run", "ship"):
            return run(args)
        if args.command == "suggest":
            data = repair.suggest(args.repo, read_json(args.report), diagnosis=args.diagnosis,
                                  approved=args.send_approved, output=args.patch_out)
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        if args.command == "steward":
            data = steward.probe(args.repo, args.base, args.head, args.patch)
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return int(data["patch_applies"] is False or bool(data.get("remaining_conflicts", data["conflicts"])))
        rows = ship.demo() if args.command == "ship-demo" else demo.demo()
        print(json.dumps(rows, ensure_ascii=False, indent=2) if args.json else render.demo_table(rows))
        return 0
    except (ValueError, OSError, RecursionError, subprocess.TimeoutExpired, sqlite3.Error) as err:
        message = str(err) if type(err) in (ValueError, github.GitHubError, gitea.GiteaError) and str(err).isprintable() else (
            "检查失败，请核对输入、文件权限、Git 对象和历史库")
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
