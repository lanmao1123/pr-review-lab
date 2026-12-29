"""Markdown produced from a versioned decision without embedding the patch or upstream logs."""
import html
import re


def plain(text):
    # Untrusted fields are printable literals, never Markdown, workflow commands or HTML.
    return html.escape(re.sub(r"([\\\[\]()*_!|#~\x60])", r"\\\1", str(text))).replace("@", "&#64;")


LABELS = {"blocked": "阻断", "waiting": "等待", "ready": "满足本策略条件",
          "merged": "平台已合并", "closed": "已关闭", "escalated": "暂停自动修复"}
RISKS = {"low": "低", "normal": "一般", "high": "高"}


SOURCES = {"snapshot": "外部快照", "synthetic": "合成演练", "github": "GitHub 只读采集"}
MODES = {"initial": "首次审查", "full": "全量复查", "delta": "增量复查", "refresh": "状态刷新"}
CAUSES = {"base_or_policy_changed": "基线或策略已更新", "scope_or_risk_changed": "范围或风险已扩大",
          "previous_commit_unavailable": "找不到上次提交", "history_rewritten": "提交历史已改写",
          "same_scope": "范围未扩大", "same_head": "同一版本", "initial": "新记录"}
STATES = {"fail": "失败", "pass": "通过", "pending": "执行中", "unknown": "缺少可信结果"}
MESSAGES = {"merge_conflict": "存在合并冲突", "changes_requested": "仍有待解决的修改请求",
            "manual_replan": "复查达到上限", "open_findings": "仍有待验证的审查意见",
            "security_alert": "发现疑似敏感数据", "draft": "PR 仍为草稿",
            "conflict_marker": "补丁含冲突标记", "review_required": "缺少独立复核",
            "scan_incomplete": "本地扫描不完整", "merge_status_unknown": "合并状态未知",
            "empty_diff": "缺少补丁"}


def reason(value):
    code, _, name = value.partition(":")
    if name and code in {"failed", "unknown", "pending"}:
        return plain(name) + " " + STATES["fail" if code == "failed" else code]
    return MESSAGES.get(value, plain(value))


def markdown(r):
    q, rev = r["quorum"], r["revision"]
    out = [f"## {plain(r['repository'])} #{r['number']} · {LABELS[r['status']]}",
           "", f"来源 {SOURCES[r['source']]} · 基线 \x60{r['base'][:12]}\x60 · 候选 \x60{r['head'][:12]}\x60"
           f" · 第 {rev['round']} 轮 · {MODES[rev['mode']]}（{CAUSES[rev['reapproval']]}）",
           "", f"**{RISKS[r['risk']]}风险**　{plain('，'.join(r['reasons']))}",
           "", f"策略最低 {q['policy_people']} 人，作者抵扣 {int(q['author_counts'])} 席，"
           f"有效独立复核 {len(q['voters'])} / 至少 {q['reviews_needed']}，还缺 {q['missing']}。",
           "", "| 必需检查 | 当前提交 |", "| --- | --- |"]
    out.extend(f"| {plain(name)} | {STATES[state]} |" for name, state in r["checks"].items())
    for title, key in (("阻断", "blockers"), ("等待", "pending")):
        if r[key]:
            out.extend(["", f"**{title}**　" + "、".join(map(reason, r[key]))])
    if rev["paths"]:
        out.extend(["", f"本轮复核范围共 {len(rev['paths'])} 个路径。"
                    + "、".join(map(plain, rev["paths"][:10]))])
    for f in r["findings"]:
        out.extend(["", f"- {plain(f['path'])} {f.get('side','RIGHT')} {f['line']} · {plain(f['issue'])}",
                    "  - 依据　" + plain(f["evidence"]), "  - 复验　" + plain(f["test"])])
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
