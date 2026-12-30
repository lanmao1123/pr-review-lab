"""Markdown produced from a versioned decision without embedding the patch or upstream logs."""
import html
import re


def plain(text):
    # Untrusted fields are printable literals, never Markdown, workflow commands or HTML.
    return html.escape(re.sub(r"([\\\[\]()*_!|#~\x60])", r"\\\1", str(text))).replace("@", "&#64;")


LABELS = {"blocked": "阻断", "waiting": "等待", "ready": "满足本策略条件",
          "merged": "平台已合并", "closed": "已关闭", "escalated": "暂停自动修复"}
RISKS = {"low": "低", "normal": "一般", "high": "高"}


SOURCES = {"snapshot": "外部快照", "synthetic": "合成演练", "github": "GitHub 只读采集", "gitea": "Gitea 只读采集"}
MODES = {"initial": "首次审查", "full": "全量复查", "delta": "增量复查", "refresh": "状态刷新"}
CAUSES = {"intent_changed": "PR 描述或目标已变化",
          "base_or_policy_changed": "基线或策略已更新", "scope_or_risk_changed": "范围或风险已扩大",
          "previous_commit_unavailable": "找不到上次提交", "history_rewritten": "提交历史已改写",
          "same_scope": "范围未扩大", "same_head": "同一版本", "initial": "新记录"}
STATES = {"fail": "失败", "pass": "通过", "pending": "执行中", "unknown": "缺少可信结果"}
MESSAGES = {"incomplete_review": "模型审查存在缺口或未完成",
            "unresolved_threads": "仍有未解决讨论", "discussions_unknown": "讨论状态待确认",
            "merge_conflict": "存在合并冲突", "changes_requested": "仍有待解决的修改请求",
            "manual_replan": "复查达到上限", "open_findings": "仍有待验证的审查意见",
            "security_alert": "发现疑似敏感数据", "draft": "PR 仍为草稿",
            "conflict_marker": "补丁含冲突标记", "review_required": "缺少独立复核",
            "scan_incomplete": "本地扫描不完整", "merge_status_unknown": "合并状态未知",
            "empty_diff": "缺少补丁"}


CHECK_REASONS = {"receipt_unavailable": "无法获取工作流证据", "missing_check": "缺少必需任务",
                 "mixed_event_runs": "同一事件的任务来自不同运行或复用了任务编号",
                 "incomplete_event": "同一事件的任务证据不完整", "duplicate_check": "同名检查重复",
                 "invalid_receipt": "工作流执行证据不匹配", "unverified_workflow": "未验证工作流来源"}


def reason(value):
    code, _, name = value.partition(":")
    if name and code in {"failed", "unknown", "pending"}:
        return plain(name) + " " + STATES["fail" if code == "failed" else code]
    return MESSAGES.get(value, plain(value))


def batch_progress(coverage):
    source = "实发通道" if coverage.get("source") == "provider" else "模拟"
    parts = []
    for kind, label in (("detail", "明细"), ("cross", "跨文件节选")):
        rows = [row for row in coverage["batches"] if row["kind"] == kind]
        if rows:
            done = sum(row.get("state") in ("reviewed", "cached") for row in rows)
            parts.append(f"{label} {done}/{len(rows)}")
    return source + " · " + "，".join(parts)


def markdown(r):
    q, rev = r["quorum"], r["revision"]
    label = "模拟 · " if r.get("history_mode") == "simulation" else ""
    out = [f"## {label}{plain(r['repository'])} #{r['number']} · {LABELS[r['status']]}",
           "", f"来源 {SOURCES[r['source']]} · 基线 \x60{r['base'][:12]}\x60 · 候选 \x60{r['head'][:12]}\x60"
           f" · 第 {rev['round']} 轮 · {MODES[rev['mode']]}（{CAUSES[rev['reapproval']]}）",
           "", f"**{RISKS[r['risk']]}风险**　{plain('，'.join(r['reasons']))}",
           "", f"策略最低 {q['policy_people']} 人，作者抵扣 {int(q['author_counts'])} 席，"
           f"有效独立复核 {len(q['voters'])} / 至少 {q['reviews_needed']}，还缺 {q['missing']}。",
           "", "| 必需检查 | 当前提交 |", "| --- | --- |"]
    out.extend(f"| {plain(name)} | {STATES[state]} |" for name, state in r["checks"].items())
    if r["source"] == "gitea":
        out.extend(["", "本地策略只给出复核建议。Gitea 分支保护仍可能要求更多批准或检查。"])
    for name, code in r.get("check_reasons", {}).items():
        out.extend(["", plain(name) + " · " + CHECK_REASONS.get(code, "检查来源未证实")])
    for title, key in (("阻断", "blockers"), ("等待", "pending")):
        if r[key]:
            out.extend(["", f"**{title}**　" + "、".join(map(reason, r[key]))])
    if r.get("ship"):
        crew = r["ship"]["crew"]
        out.extend(["", "### ReviewLab Ship · 观察结果", "",
                    f"独立复核下限 {q['reviews_needed']} 人，作者不计票。仅供当前仓库按策略判断。"])
        if crew:
            out.append(f"三路审查 · {plain(crew['model'])} · 影响 {plain(crew['worst'])} · "
                       + plain(crew["reason"]))
        else:
            out.append("本次没有匹配的三路模型结果，按可用检查和规则评估。")
    if r.get("coverage"):
        out.extend(["", batch_progress(r["coverage"])])
    if rev["paths"]:
        out.extend(["", f"本轮复核范围共 {len(rev['paths'])} 个路径。"
                    + "、".join(map(plain, rev["paths"][:10]))])
    for f in r["findings"]:
        out.extend(["", f"- {plain(f['path'])} {f.get('side','RIGHT')} {f['line']} · {plain(f['issue'])}",
                    "  - 依据　" + plain(f["evidence"]), "  - 复验　" + plain(f["test"])])
    if r.get("dispositions"):
        out.extend(["", f"已核实处理 {len(r['dispositions'])} 条意见，详情见私有审查记录。"])
    if r["steward"]:
        out.extend(["", "### 修复建议", ""])
        out.extend(f"- {plain(t.get('check', ''))} {plain(t['detail'])}" for t in r["steward"])
    out.extend(["", "仅评估当前证据。快照和演练不代表平台批准，工具不投票、不合并、不部署。"])
    return "\n".join(out)


def demo_table(items):
    out = ["## 离线演练 · 合成输入", "", "| 当前改动 | 风险 | 策略人数 | 独立复核 / 要求 | 结果 |",
           "| --- | --- | --- | --- | --- |"]
    for r in items:
        q = r["quorum"]
        out.append(f"| {r['title']} | {RISKS[r['risk']]} | {q['policy_people']} | "
                   f"{len(q['voters'])} / {q['reviews_needed']} | {LABELS[r['status']]} |")
    return "\n".join(out)


def public_summary(report):
    """Publish counts and known labels only. Do not interpolate PR, actor or model text."""
    from .gate import require
    q = report["quorum"]
    require(report["source"] == "github" and report.get("history_mode") != "simulation"
            and report.get("review_source") != "simulation" and report.get("review_origin") != "simulation"
            and report["risk"] in RISKS and report["status"] in LABELS
            and all(re.fullmatch("[a-f0-9]{40}", report[k]) for k in ("base", "head"))
            and type(q["author_counts"]) is bool
            and all(type(q[k]) is int and q[k] >= 0 for k in ("policy_people", "reviews_needed", "missing")),
            "公开摘要需要已核验的 GitHub 报告")
    voters = len(q["voters"])
    total = int(q["author_counts"]) + voters
    out = ["<!-- reviewlab:status:v1 -->", "## ReviewLab 合并准备评估", "",
           f"候选 \x60{report['head']}\x60 · 基线 \x60{report['base']}\x60",
           f"**{RISKS[report['risk']]}风险 · {LABELS[report['status']]}**", "",
           f"策略最低 {q['policy_people']} 名真人，当前计入 {total} 名（作者 {int(q['author_counts'])} 名）。",
           f"有效独立复核 {voters} / 至少 {q['reviews_needed']}，还缺 {q['missing']} 名。",
           "", "| 检查 | 结果 |", "|---|---|"]
    known = {"ci", "security", "ci-merge", "security-merge", "ai-review"}
    for name, state in sorted(report["checks"].items()):
        label = name if name in known else "其他必需检查"
        out.append(f"| {label} | {STATES[state]} |")
    for key, title in (("blockers", "阻断"), ("pending", "等待")):
        labels = [MESSAGES.get(v, "检查未满足，见上表") for v in report[key]]
        out.extend(["", title + "　" + ("、".join(dict.fromkeys(labels)) or "无")])
    out.extend(["", f"待核实意见 {len(report['findings'])} 条。仅反映采集时的证据，不投票、不合并。",
                "", "Generated with Orca (Codex)."])
    return "\n".join(out)
