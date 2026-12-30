"""离线登记交付结果，冻结分组样本，在同一版本上分别评估审查器与分级策略。"""
import argparse
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys

from . import gate
from .gate import require as _require
from .policy import load, nonempty


KINDS = ("incident", "defect", "rollback", "fix", "performance", "reliability",
         "canary_failure", "normal")
RISKS = gate.LEVELS
SPLITS = ("calibration", "blind")
METRICS = ("misses", "false_positives", "under", "over")
TABLES = ("reports", "releases", "events", "cases")
EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "outcomes"


def _digest(data):
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _write(path, data):
    # 保存每次演练的独立版本，不覆盖现有基线、策略或旧报告。
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(content + "\n")


def _fields(row, names, label, *, extra=False):
    fields = set(names.split())
    _require(isinstance(row, dict) and fields <= row.keys() and (extra or fields == row.keys()),
             f"{label} 需具备字段 {names}")
    return {key: row[key] for key in names.split()}


def _text(value):
    return nonempty(value) and value.isprintable() and value == value.strip()


def _sha(value):
    return isinstance(value, str) and gate.SHA.fullmatch(value) and value.strip("0")


def _list(items, label, *, empty=False):
    _require(isinstance(items, list) and (items or empty) and all(map(_text, items))
             and len(set(items)) == len(items), f"{label} 需为不重复的字符串列表")


def _time(value):
    _require(_text(value) and value.endswith("Z") and "T" in value, "时间需为 UTC，例 2026-01-02T12:00:00Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _findings(rows, change, *, extra=False):
    _require(isinstance(rows, list), "需提供完整的发现列表，确认无发现时使用 []")
    found = set()
    for row in rows:
        _fields(row, "issue path line", "发现", extra=True)
        _require(extra or not set(row) - {"issue", "path", "line", "side"}, "标注只能包含问题与位置")
        side = row.get("side", "RIGHT")
        _require(_text(row["issue"]) and row["path"] in change["paths"]
                 and type(row["line"]) is int and row["line"] > 0 and side in ("LEFT", "RIGHT"),
                 "问题编号、变更路径、正整数行号或侧别不正确")
        key = (row["issue"], row["path"], side, row["line"])
        _require(extra or key not in found, "重复的缺陷标注")
        found.add(key)
    return [dict(issue=i, path=p, side=s, line=n) for i, p, s, n in sorted(found)]


def _merged(raw):
    # 只取回放所需字段，报告中额外的日志、模型原文等不写入台账。
    row = _fields(raw, "repository number base head merge_sha merged risk policy_id change findings",
                  "合并记录", extra=True)
    _require(row["merged"] is True and raw.get("status", "merged") == "merged"
             and raw.get("complete", True) is True and raw.get("incomplete_review", False) is False
             and raw.get("history_mode", "trusted") == "trusted" and raw.get("review_origin") != "simulation"
             and _text(row["repository"])
             and gate.REPO.fullmatch(row["repository"]) and row["repository"].split("/")[1] not in (".", "..")
             and type(row["number"]) is int and row["number"] > 0, "需明确仓库、PR 号和已合入的完整报告")
    shas = [row[k] for k in ("base", "head", "merge_sha")]
    _require(all(map(_sha, shas)) and len(set(map(len, shas))) == 1
             and row["base"] not in shas[1:], "需核对 base/head/merge_sha 完整提交号")
    row["signal_terms_id"] = raw.get("signal_terms_id", gate.policy_id({}))
    _require(row["risk"] in RISKS and all(_text(row[key]) and re.fullmatch("[0-9a-f]{64}", row[key])
                                         for key in ("policy_id", "signal_terms_id")), "原始风险或策略摘要无效")
    change = _fields(row["change"], "paths lines warnings signals", "变更")
    for key in ("paths", "signals", "warnings"):
        _list(change[key], key, empty=key != "paths")
    _require(type(change["lines"]) is int and change["lines"] >= 0, "行数需为非负整数")
    for path in change["paths"]:
        _require("\\" not in path and ":" not in path
                 and not set(path.split("/")) & {"", "..", "."}, "需使用仓库内相对路径")
    row["source"] = raw.get("source", "unknown")
    _require(row["source"] in ("github", "gitea", "snapshot", "synthetic", "unknown"), "未知采集来源")
    row["review_source"] = raw.get("review_source", "unavailable")
    _require(row["review_source"] in ("report", "live", "check", "unavailable"), "未知审查来源")
    row["findings"] = _findings(row["findings"], change, extra=True)
    if raw.get("prediction") is not None:
        prediction = _fields(raw["prediction"], "base head source findings", "处置前预测")
        _require(prediction["base"] == row["base"] and prediction["head"] == row["head"]
                 and prediction["source"] in ("live", "report"), "处置前预测与合并候选不符")
        prediction["findings"] = _findings(prediction["findings"], change, extra=True)
        row["prediction"] = prediction
    return row


def register(*batches):
    """合并追加式批次。允许等待发布或归因，冻结前必须解决所有悬空项。"""
    ledger = {table: [] for table in TABLES}
    for batch in batches:
        _require(isinstance(batch, dict) and batch and batch.keys() <= set(TABLES), "台账批次字段错误")
        for key, items in batch.items():
            _require(isinstance(items, list), f"{key} 需为列表")
            ledger[key].extend(items)
    ledger["reports"] = [_merged(row) for row in ledger["reports"]]
    reports, releases, events = {}, {}, {}
    seen_pr, seen_commit = set(), set()
    for row in ledger["reports"]:
        repo = row["repository"]
        pr = repo.casefold(), row["number"]
        commits = {(repo.casefold(), row[key]) for key in ("head", "merge_sha")}
        _require(pr not in seen_pr and not commits & seen_commit, "PR、head 或合并提交重复")
        seen_pr.add(pr)
        seen_commit.update(commits)
        reports[repo, row["merge_sha"]] = row
    for row in ledger["releases"]:
        suffix = " test_artifact" if isinstance(row, dict) and "test_artifact" in row else ""
        _fields(row, "repository release published_at merges" + suffix, "发布")
        key = row["repository"], row["release"]
        _require(all(map(_text, key)) and key not in releases, "发布缺少仓库、版本或版本重复")
        _time(row["published_at"])
        _list(row["merges"], "merges")
        _require(all((row["repository"], sha) in reports for sha in row["merges"]),
                 "发布引用了未知的仓库或合并提交")
        if "test_artifact" in row:
            record = _fields(row["test_artifact"], "prerelease pr fix_sha target_sha sha256", "测试制品")
            report = reports[row["repository"], row["merges"][0]]
            _require(len(row["merges"]) == 1 and record["prerelease"] is True
                     and type(record["pr"]) is int and record["pr"] == report["number"]
                     and record["fix_sha"] == report["head"] and record["target_sha"] == report["merge_sha"]
                     and _text(record["sha256"]) and re.fullmatch("[a-f0-9]{64}", record["sha256"]),
                     "测试制品必须绑定单一 PR 的修复、合并提交和制品摘要")
        releases[key] = row
    for row in ledger["events"]:
        suffix = " simulated" if isinstance(row, dict) and "simulated" in row else ""
        _fields(row, "id repository release kind observed_at evidence" + suffix, "结果")
        key = row["repository"], row["release"]
        _require(all(map(_text, key)) and key in releases and row["kind"] in KINDS and _text(row["id"])
                 and row["id"] not in events and _text(row["evidence"]), "结果重复、发布未知或种类、证据错误")
        _require(_time(row["observed_at"]) >= _time(releases[key]["published_at"]), "结果时间早于发布")
        if "simulated" in row:
            _require(type(row["simulated"]) is bool, "模拟标记须为布尔值")
        if "test_artifact" in releases[key]:
            _require(row.get("simulated") is True, "测试注入必须显式标为模拟")
        events[row["id"]] = row
    ids, assignments, groups = set(), {}, {}
    for row in ledger["cases"]:
        _fields(row, "case_id repository number merge_sha head events group split reviewer rationale "
                "expected_findings expected_risk", "人工归因")
        _require(all(_text(row[k]) for k in ("case_id", "repository", "merge_sha", "group", "reviewer", "rationale"))
                 and row["case_id"] not in ids and row["expected_risk"] in RISKS and row["split"] in SPLITS,
                 "归因缺少标识、分组、风险、复核人、依据或 case_id 重复")
        key = row["repository"], row["merge_sha"]
        report = reports.get(key)
        _require(report and type(row["number"]) is int and row["number"] == report["number"]
                 and row["head"] == report["head"] and key not in assignments,
                 "归因需唯一且与仓库、PR、merge_sha、head 完全对应")
        _list(row["events"], "events")
        _findings(row["expected_findings"], report["change"])
        for event_id in row["events"]:
            event = events.get(event_id)
            _require(event and event["repository"] == row["repository"]
                     and row["merge_sha"] in releases[row["repository"], event["release"]]["merges"],
                     "事件所指发布不包含归因的合并提交")
            _require((event["kind"] == "normal") == (not row["expected_findings"]),
                     "正常对照需显式无缺陷，不良结果需人工定位缺陷，两种标签不能混用")
        ids.add(row["case_id"])
        assignments[key] = row["split"]
        for identity in (("group", row["group"]), ("sha", row["head"]), ("sha", row["merge_sha"])):
            _require(groups.setdefault(identity, row["split"]) == row["split"], "同一事件族或提交跨集泄漏")
    for (repo, _), release in releases.items():
        splits = {assignments[repo, sha] for sha in release["merges"] if (repo, sha) in assignments}
        _require(len(splits) <= 1, "同一次发布跨集泄漏")
    return ledger


def _report_index(ledger):
    return {(row["repository"], row["merge_sha"]): row for row in ledger["reports"]}


def trace(ledger, repository=None, release=None):
    reports = _report_index(ledger)
    labels = {(c["repository"], c["merge_sha"]): c for c in ledger["cases"]}
    rows = []
    for item in ledger["releases"]:
        repo, version = item["repository"], item["release"]
        if (repository and repo != repository) or (release and version != release):
            continue
        events = {e["id"]: e for e in ledger["events"] if (e["repository"], e["release"]) == (repo, version)}
        pending = set(events)
        for sha in item["merges"]:
            label = labels.get((repo, sha))
            linked = [events[i] for i in label["events"] if i in events] if label else []
            pending.difference_update(e["id"] for e in linked)
            rows.append(dict(release=version, published_at=item["published_at"], report=reports[repo, sha],
                             events=linked, case_id=label["case_id"] if linked else None,
                             reviewer=label["reviewer"] if linked else None,
                             rationale=label["rationale"] if linked else None))
            if "test_artifact" in item:
                rows[-1]["test_artifact"] = item["test_artifact"]
        if pending:
            rows.append(dict(repository=repo, release=version, unattributed=[events[i] for i in sorted(pending)]))
    _require(rows or not (release or repository), "未找到匹配的发布")
    return rows


def _complete(ledger, splits):
    cases = ledger["cases"]
    _require(len(ledger["reports"]) == len(cases), "有 PR 尚未发布或缺少人工归因")
    _require({e["id"] for e in ledger["events"]} == {i for row in cases for i in row["events"]},
             "有未归因事件，不可静默丢弃")
    releases = {(r["repository"], r["release"]) for r in ledger["releases"]}
    _require(releases == {(e["repository"], e["release"]) for e in ledger["events"]},
             "有发布尚无观察结果")
    _require({c["split"] for c in cases} == set(splits), "样本分组不完整或泄漏")
    for split in splits:
        _require({bool(c["expected_findings"]) for c in cases if c["split"] == split} == {True, False},
                 f"{split} 需同时含缺陷样本和正常对照")


def freeze(ledger, version):
    """每组单独保存，配置校准时无需打开盲测文件。"""
    _require(_text(version), "需要评估集版本号")
    ledger = register(deepcopy(ledger))
    _complete(ledger, SPLITS)
    parts = {}
    for split in SPLITS:
        cases = [c for c in ledger["cases"] if c["split"] == split]
        keys = {(c["repository"], c["merge_sha"]) for c in cases}
        event_ids = {event_id for c in cases for event_id in c["events"]}
        parts[split] = dict(
            reports=[r for key, r in _report_index(ledger).items() if key in keys],
            releases=[r for r in ledger["releases"] if (r["repository"], r["merges"][0]) in keys],
            events=[e for e in ledger["events"] if e["id"] in event_ids],
            cases=cases)
    meta = dict(format="reviewlab.outcomes.v1", version=version,
                digests={split: _digest(part) for split, part in parts.items()})
    return {split: dict(**meta, dataset_id=_digest(meta), split=split, ledger=part)
            for split, part in parts.items()}


def _verified(snapshot):
    _fields(snapshot, "format version digests dataset_id split ledger", "评估集")
    meta = _fields(snapshot, "format version digests", "评估集", extra=True)
    split = snapshot["split"]
    _require(split in SPLITS and meta["format"] == "reviewlab.outcomes.v1" and _text(meta["version"])
             and isinstance(meta["digests"], dict) and set(meta["digests"]) == set(SPLITS)
             and all(_text(v) and re.fullmatch("[0-9a-f]{64}", v) for v in meta["digests"].values())
             and _digest(meta) == snapshot["dataset_id"]
             and _digest(snapshot["ledger"]) == meta["digests"][split], "评估集版本、分组或内容摘要不一致")
    ledger = register(snapshot["ledger"])
    _complete(ledger, [split])
    return ledger


def _header(snapshot):
    return {key: snapshot[key] for key in ("dataset_id", "version", "split")}


def inputs(snapshot):
    ledger = _verified(snapshot)
    reports = _report_index(ledger)
    rows = []
    for case in ledger["cases"]:
        report = reports[case["repository"], case["merge_sha"]]
        rows.append(dict(case_id=case["case_id"], **{
            key: report[key] for key in ("repository", "number", "base", "head", "change")}))
    return dict(**_header(snapshot), cases=rows)


def _predictions(snapshot, ledger, batch):
    reports = _report_index(ledger)
    cases = {c["case_id"]: reports[c["repository"], c["merge_sha"]] for c in ledger["cases"]}
    if batch is None:
        _require(all("prediction" in r and r["review_source"] in ("report", "live") for r in cases.values()),
                 "缺少处置前预测或缺少审查来源，请提供独立的完整审查器结果批次")
        return "at_merge", {k: r["prediction"]["findings"] for k, r in cases.items()}
    _fields(batch, "dataset_id version split reviewer_version results", "审查器结果批次")
    _require(_header(batch) == _header(snapshot) and _text(batch["reviewer_version"])
             and batch["reviewer_version"] != "at_merge" and isinstance(batch["results"], list),
             "审查器批次需绑定评估集摘要、版本、分组及审查器版本")
    predictions = {}
    for row in batch["results"]:
        _fields(row, "case_id base head complete findings", "单次审查")
        key = row["case_id"]
        _require(_text(key) and key in cases and key not in predictions, "审查包含未知或重复 case_id")
        report = cases[key]
        _require(row["complete"] is True and row["head"] == report["head"] and row["base"] == report["base"],
                 f"{key} 审查未完成或 base/head 不符")
        predictions[key] = _findings(row["findings"], report["change"], extra=True)
    _require(cases.keys() == predictions.keys(), "审查器结果缺少样本，不能把未审查视作无发现")
    return batch["reviewer_version"], predictions


def _stratum(report, linked):
    if report["source"] == "synthetic":
        return "synthetic:simulated"
    kinds = {("simulated" if e["simulated"] else "observed") if "simulated" in e else "unspecified"
             for e in linked}
    return report["source"] + ":" + (kinds.pop() if len(kinds) == 1 else "mixed")


def _score(ledger, policy, predictions):
    reports = _report_index(ledger)
    events = {e["id"]: e for e in ledger["events"]}
    counts = dict.fromkeys(METRICS, 0)
    by_source = {}
    matched, controls, false_controls = 0, 0, 0
    matrix = {expected: dict.fromkeys(RISKS, 0) for expected in RISKS}
    errors = []
    for case in ledger["cases"]:
        report = reports[case["repository"], case["merge_sha"]]
        expected = _findings(case["expected_findings"], report["change"])
        actual = predictions[case["case_id"]]
        missed = [f for f in expected if f not in actual]
        excess = [f for f in actual if f not in expected]
        matched += len(expected) - len(missed)
        counts["misses"] += len(missed)
        counts["false_positives"] += len(excess)
        if not expected:
            controls += 1
            false_controls += int(bool(excess))
        # 风险只读变更特征，既不看结果标签也不看审查器的预测。
        decision = gate.classify(report["change"], policy)
        truth, risk = case["expected_risk"], decision["risk"]
        matrix[truth][risk] += 1
        direction = None
        if risk != truth:
            direction = "under" if RISKS.index(risk) < RISKS.index(truth) else "over"
            counts[direction] += 1
        # Assign each PR once. Multiple later events do not increase the sample size.
        group = _stratum(report, [events[i] for i in case["events"]])
        subset = by_source.setdefault(group, dict(
            counts=dict.fromkeys(METRICS, 0), matched=0, false_controls=0,
            denominators=dict(expected_findings=0, predicted_findings=0, controls=0, risk_cases=0)))
        subset["matched"] += len(expected) - len(missed)
        subset["false_controls"] += int(not expected and bool(excess))
        subset["counts"]["misses"] += len(missed)
        subset["counts"]["false_positives"] += len(excess)
        if direction:
            subset["counts"][direction] += 1
        denominators = subset["denominators"]
        denominators["expected_findings"] += len(expected)
        denominators["predicted_findings"] += len(actual)
        denominators["controls"] += int(not expected)
        denominators["risk_cases"] += 1
        if missed or excess or direction:
            errors.append(dict(stratum=group, case_id=case["case_id"], repository=case["repository"], number=case["number"],
                               base=report["base"], head=case["head"], merge_sha=case["merge_sha"],
                               change=report["change"], reviewer=case["reviewer"],
                               events=[events[i] for i in case["events"]], rationale=case["rationale"],
                               misses=missed, false_positives=excess, expected_risk=truth,
                               risk=risk, risk_error=direction, reasons=decision["reasons"]))
    n = len(ledger["cases"])
    predicted = matched + counts["false_positives"]
    return dict(cases=n, counts=counts, matched=matched, by_source=by_source,
                recall=matched / (matched + counts["misses"]),
                denominators=dict(expected_findings=matched + counts["misses"], predicted_findings=predicted,
                                  controls=controls, risk_cases=n),
                precision=matched / predicted if predicted else None,
                controls=controls, false_alarm_rate=false_controls / controls, risk_matrix=matrix,
                risk_accuracy=(n - counts["under"] - counts["over"]) / n,
                prediction_id=_digest(predictions), errors=errors)


def _errors(score):
    errors = set()
    for row in score["errors"]:
        for metric in ("misses", "false_positives"):
            for item in row[metric]:
                errors.add((row["case_id"], metric, _digest(item)))
        if row["risk_error"]:
            distance = abs(RISKS.index(row["risk"]) - RISKS.index(row["expected_risk"]))
            for step in range(distance):
                errors.add((row["case_id"], row["risk_error"], step))
    return errors


def evaluate(snapshot, baseline, candidate, *, baseline_findings=None, candidate_findings=None,
             limits=None, calibration=None):
    ledger = _verified(snapshot)
    for policy in (baseline, candidate):
        gate.validate_policy(policy)
    terms_id = gate.policy_id(baseline.get("signal_terms", {}))
    _require(terms_id == gate.policy_id(candidate.get("signal_terms", {}))
             and all(r["signal_terms_id"] == terms_id for r in ledger["reports"]),
             "提取规则变更需要从原始差异重新采集，不能用旧信号回放")
    if limits is None:
        limits = dict.fromkeys(METRICS, 0)
    _require(isinstance(limits, dict) and set(limits) == set(METRICS)
             and all(type(n) is int and n >= 0 for n in limits.values()), "各项预算需为非负整数")
    old_version, old = _predictions(snapshot, ledger, baseline_findings)
    new_version, new = _predictions(snapshot, ledger, candidate_findings)
    _require(old_version != new_version or old == new, "不同审查结果不能共用审查器版本号")
    run = dict(dataset_id=snapshot["dataset_id"], version=snapshot["version"], limits=limits,
               baseline=dict(policy_id=gate.policy_id(baseline), reviewer_version=old_version),
               candidate=dict(policy_id=gate.policy_id(candidate), reviewer_version=new_version))
    if snapshot["split"] == "blind":
        _require(isinstance(calibration, dict) and calibration.get("split") == "calibration"
                 and calibration.get("passed") is True and calibration.get("run") == run
                 and calibration.get("report_id") == _digest({k: v for k, v in calibration.items() if k != "report_id"}),
                 "盲测需同一评估集、策略、审查器和阈值下已达标的校准报告")
    else:
        _require(calibration is None, "校准时不读另一份报告")
    before = _score(ledger, baseline, old)
    after = _score(ledger, candidate, new)
    delta = {k: after["counts"][k] - before["counts"][k] for k in METRICS}
    exceeded = [k for k in METRICS if after["counts"][k] > limits[k]]
    regressions = _errors(after) - _errors(before)
    report = dict(split=snapshot["split"], run=run, observe_only=True, adopted=False, baseline=before,
                  candidate=after, delta=delta, exceeded=exceeded,
                  regressions=sorted({key for key, _, _ in regressions}),
                  passed=not (exceeded or regressions),
                  calibration_id=calibration["report_id"] if calibration else None)
    return {**report, "report_id": _digest(report)}


def demo():
    history = register(load(EXAMPLES / "history.json"))
    baseline = gate.read_policy(EXAMPLES / "baseline.json")
    candidate = gate.read_policy(EXAMPLES / "candidate.json")
    sets = freeze(history, "synthetic-1")
    results = {}
    report = None
    for split in SPLITS:
        report = evaluate(sets[split], baseline, candidate,
                          candidate_findings=load(EXAMPLES / f"{split}-review.json"), calibration=report)
        results[split] = dict(cases=report["baseline"]["cases"], baseline=report["baseline"]["counts"],
                              candidate=report["candidate"]["counts"], passed=report["passed"])
    return dict(synthetic=True, observe_only=True, adopted=False, dataset_id=report["run"]["dataset_id"],
                results=results, passed=report["passed"])


def _parser():
    parser = argparse.ArgumentParser(prog="python3 -m reviewlab.outcomes", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("import", help="追加合并报告、发布、事件或人工归因")
    collect.add_argument("--ledger", type=Path)
    collect.add_argument("--report", action="append", default=[], type=Path)
    collect.add_argument("--input", type=Path)
    collect.add_argument("--out", required=True, type=Path)
    lookup = commands.add_parser("trace", help="按发布查看 PR 版本与已确认事件")
    lookup.add_argument("--ledger", required=True, type=Path)
    lookup.add_argument("--repository")
    lookup.add_argument("--release")
    build = commands.add_parser("freeze", help="将台账冻结到一个新目录")
    build.add_argument("--ledger", required=True, type=Path)
    build.add_argument("--version", required=True)
    build.add_argument("--out", required=True, type=Path)
    compare = commands.add_parser("evaluate", help="比较两种策略与审查器", allow_abbrev=False)
    for name in ("dataset", "baseline", "candidate"):
        compare.add_argument("--" + name, required=True, type=Path)
    for name in ("baseline-findings", "candidate-findings", "calibration", "out"):
        compare.add_argument("--" + name, type=Path)
    for metric in METRICS:
        compare.add_argument("--max-" + metric.replace("_", "-"), type=int, default=0)
    commands.add_parser("demo", help="离线运行合成演练")
    return parser


def _execute(args):
    if args.command == "demo":
        return demo()
    if args.command == "import":
        _require(args.input or args.report, "请提供 --input 或 --report")
        batches = [load(p) for p in (args.ledger, args.input) if p]
        if args.report:
            batches.append(dict(reports=[load(path) for path in args.report]))
        ledger = register(*batches)
        _write(args.out, ledger)
        return dict(out=str(args.out), counts={key: len(rows) for key, rows in ledger.items()})
    if args.command == "trace":
        return dict(trace=trace(register(load(args.ledger)), args.repository, args.release))
    if args.command == "freeze":
        datasets = freeze(load(args.ledger), args.version)
        args.out.mkdir()
        for split, snapshot in datasets.items():
            _write(args.out / f"{split}.json", snapshot)
            _write(args.out / f"{split}.inputs.json", inputs(snapshot))
        return dict(out=str(args.out), version=args.version, dataset_id=datasets["blind"]["dataset_id"])
    result = evaluate(load(args.dataset), gate.read_policy(args.baseline), gate.read_policy(args.candidate),
                      baseline_findings=load(args.baseline_findings) if args.baseline_findings else None,
                      candidate_findings=load(args.candidate_findings) if args.candidate_findings else None,
                      limits={key: getattr(args, "max_" + key) for key in METRICS},
                      calibration=load(args.calibration) if args.calibration else None)
    if args.out:
        _write(args.out, result)
    return result


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        result = _execute(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if result.get("passed", True) else 1
    except (ValueError, OSError, RecursionError) as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc).isprintable() else "请核对 JSON 与路径，输出需使用新文件或目录"
        print(f"无法完成外循环评估，{reason}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
