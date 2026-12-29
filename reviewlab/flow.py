"""Orchestrate one pinned revision. Optional private journal for incremental review."""
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3

from . import batches, gate, gitdiff, github, inspection, steward, team_model
from .gate import require


def _journal(path):
    target = Path(path)
    if not target.exists():
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    require(target.is_file() and not target.is_symlink(), "请使用单独的普通历史库文件")
    con = sqlite3.connect(target, timeout=3)
    try:
        con.execute("PRAGMA trusted_schema = OFF")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require(tables <= {"runs"}, "请为审查历史单独指定数据库，不能混用其他数据库")
        con.execute("""CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, repo TEXT NOT NULL, pr INTEGER NOT NULL, at TEXT NOT NULL,
            head TEXT NOT NULL, body TEXT NOT NULL)""")
        con.execute("CREATE INDEX IF NOT EXISTS by_pr ON runs(repo,pr,id)")
        return con
    except Exception:
        con.close()
        raise


def prior(path, snapshot):
    if not path:
        return None, None
    key = (snapshot["repository"], snapshot["number"])
    with closing(_journal(path)) as con:
        row = con.execute("SELECT id,body FROM runs WHERE repo=? AND pr=? ORDER BY id DESC LIMIT 1",
                          key).fetchone()
        if not row:
            return None, None
        previous = json.loads(row[1])
        if previous["head"] != snapshot["head"]:
            old = con.execute("SELECT 1 FROM runs WHERE repo=? AND pr=? AND head=? LIMIT 1",
                              (*key, snapshot["head"])).fetchone()
            require(not old, "收到已退役版本，拒绝覆盖新结果。确需回退时请维护者另建审查记录")
        require(not previous["merged"] or snapshot["merged"], "已合并 PR 不接受旧事件")
        return row[0], previous


def save(path, last_id, report):
    if not path:
        return
    key = (report["repository"], report["number"])
    with closing(_journal(path)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        current = con.execute("SELECT max(id) FROM runs WHERE repo=? AND pr=?", key).fetchone()[0]
        require(current == last_id, "较新的检查已写入，丢弃并发旧结果并重新采集")
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        con.execute("INSERT INTO runs(repo,pr,at,head,body) VALUES(?,?,?,?,?)",
                    (*key, now, report["head"], json.dumps(report, ensure_ascii=False)))


def _finding_ids(rows):
    # Line shifts should not re-open the same issue on the same side of the same file.
    return {(r["path"], r.get("side", "RIGHT"), r["issue"]) for r in rows}


def _approval_state(s, last, rev):
    # Re-reading the same review after a retarget must not reinstate it.
    same = last and last["head"] == s["head"]
    ids = s.get("approval_ids", {})
    seen = s.get("seen_review_ids", list(ids.values()))
    prior_max = (last or {}).get("last_review_id", 0)
    high = max([prior_max, *seen])
    floor = last.get("retired_review_id") if same else (prior_max or None)
    if same and rev["mode"] == "full":
        floor = high
    if floor is not None:
        s = dict(s, approvals=[user for user in s["approvals"] if ids.get(user, 0) > floor])
        s["approval_ids"] = {u: ids[u] for u in s["approvals"]}
    return s, floor, high


def _issues(s, policy, last, rows, disposition, coverage):
    # A model cache describes one request. An unresolved finding belongs to the PR.
    pending = {}
    closed = list(last.get("dispositions", [])) if last else []
    cached_closed = set()
    if coverage:
        cached_closed = {item["id"] for item in closed
                         if coverage["digest"] in item["finding"].get("batch_digests", [])}
        fresh = {gate.policy_id(item) for part in coverage["batches"] if part["state"] == "reviewed"
                 for item in part["findings"]}
        cached_closed -= fresh
    for items, origin in (((last or {}).get("findings", []), last), (rows, s)):
        for row in items:
            core = {k: row[k] for k in ("path", "line", "issue", "source", "evidence", "test")}
            core["side"] = row.get("side", "RIGHT")
            key = gate.policy_id(core)
            if origin is s and key in cached_closed:
                continue
            pending.setdefault(key, dict(core, id=key, origin_head=row.get("origin_head", origin["head"]),
                                         last_seen_head=row.get("last_seen_head", origin["head"])))
            digests = pending[key].setdefault("batch_digests", list(row.get("batch_digests", [])))
            if origin is s:
                pending[key]["last_seen_head"] = s["head"]
                if coverage and coverage["digest"] not in digests:
                    digests.append(coverage["digest"])

    def binding():
        return gate.policy_id({"policy": gate.policy_id(policy), "open": list(pending.values()),
                               "closed": len(closed), **{k: s.get(k) for k in
                               ("repository", "number", "base", "head", "intent_id")}})

    if disposition is not None:
        require(last and not s["merged"] and not s.get("closed")
                and isinstance(disposition, dict) and set(disposition) == {"binding", "items"}
                and last.get("disposition_binding") == disposition["binding"] == binding()
                and isinstance(disposition["items"], list) and disposition["items"],
                "处置须对应本次版本、策略、意图与已记录的待核实意见")
        for item in disposition["items"]:
            require(isinstance(item, dict) and set(item) == {"id", "decision", "evidence"}
                    and isinstance(item["id"], str) and item["id"] in pending
                    and item["decision"] in ("fixed", "false_positive")
                    and team_model.safe_text(item["evidence"]), "需提供唯一发现、核实结论及脱敏复验证据")
            row = pending.pop(item["id"])
            if item["decision"] == "fixed":
                ci = policy.get("roles", gate.DEFAULT_ROLES)["ci"]
                require(row["last_seen_head"] != s["head"] and s["checks"].get(ci) == "pass",
                        "修复必须有新候选和本版通过的 CI")
            closed.append(dict(item, finding=row, base=s["base"], head=s["head"],
                               batch_digests=row["batch_digests"], binding=disposition["binding"]))
    return list(pending.values()), closed, binding()


def assess(repo, snapshot, policy, *, source="snapshot", history=None, review=None,
           approved=None, expected_head=None, expected_base=None, disposition=None, use_gh=False, batch=None):
    s = gate.validate_snapshot(snapshot)
    gate.validate_policy(policy)
    require(expected_head is None or expected_head == s["head"], "候选版本已经变化")
    require(expected_base is None or expected_base == s["base"], "基线已经变化")
    require(sum(x is not None for x in (review, approved, batch, disposition)) <= 1,
            "审查来源和处置操作必须分开")
    require(disposition is None or (history and review is None and approved is None and not s["merged"]),
            "处置需要单独运行，指定可信历史库，且 PR 未合并")
    idx, last = prior(history, s)
    if last:
        require(last["source"] == source, "请将不同来源的事件写入独立历史库")
    if s["merged"]:
        require(last and last["head"] == s["head"], "合并归档需要相同候选的历史记录")
        # The base branch may have advanced since merge. Freeze evidence from the actual candidate.
        require(review is None and approved is None and batch is None, "合并事件只归档，不重新送审")
        require(not last["merged"] or s["merge_sha"] == last["merge_sha"], "合并记录冲突")
        result = dict(last, merged=True, status="merged", ready=False, merge_sha=s["merge_sha"],
                      steward=[], archived_from_history=True)
        save(history, idx, result)
        return result
    diff = gitdiff.inspect(repo, s["base"], s["head"])
    require(diff["base"] == s["base"] and diff["head"] == s["head"], "Git 对象与 PR 版本不符")
    change = inspection.inspect_change(repo, diff, policy)
    rev = inspection.revision(repo, s, change, policy, last)
    ai = policy.get("roles", gate.DEFAULT_ROLES)["ai"]
    review_source = "check" if s["checks"].get(ai) in ("pass", "fail") else "unavailable"
    findings, live_digest = [], None
    coverage = None
    if approved is not None or batch is not None:
        require(not s["merged"] and not s.get("closed"), "关闭或合并后不可送审")
        if batch is not None:
            require(type(batch) in (batches.Session, batches.ProviderSession), "未知分批执行来源")
            provider = type(batch) is batches.ProviderSession
            coverage = batch.run(repo, s, policy)
            require(coverage["source"] == ("provider" if provider else "simulation"), "分批来源不匹配")
            findings = coverage["findings"]
            review_source = "simulation" if not provider else ("live" if coverage["complete"] else "unavailable")
        else:
            review = team_model.review(repo, s["base"], s["head"], approved)
            live_digest = review["digest"]
            review_source = "live"
        if source == "github":
            latest = github.fetch_snapshot(s["repository"], s["number"], policy, use_gh=use_gh)
            require(all(latest.get(k) == s.get(k) for k in ("repository", "number", "base", "head", "author", "intent_id")),
                    "模型返回时 PR 已变化。本次结果不再有效，请重新预览")
            s = gate.validate_snapshot(latest)
    if review is not None:
        findings = team_model.verify_report(repo, s["base"], s["head"], review)
        if approved is None:
            review_source = "report"
    if last and rev["mode"] == "refresh" and approved is None and batch is None:
        if review is None and last["review_source"] == "report":
            review_source = last["review_source"]
        if last.get("live_digest"):
            preview = team_model.prepare(repo, s["base"], s["head"])
            if preview["digest"] == last["live_digest"]:
                live_digest = preview["digest"]
                review_source = "live"
    detected = _finding_ids(findings)
    findings, dispositions, binding = _issues(s, policy, last, findings, disposition, coverage)
    batch_digest = coverage["digest"] if coverage else None
    if coverage is None and last and rev["mode"] == "refresh" and review is None:
        batch_digest = last.get("batch_digest")
    s, floor, high = _approval_state(s, last, rev)
    incomplete = bool(last and last.get("incomplete_review"))
    if coverage and (coverage["source"] == "provider" or not coverage["complete"]):
        incomplete = not coverage["complete"]
    origin = "single" if live_digest else None
    if coverage and (coverage["complete"] or coverage["source"] == "simulation"):
        origin = coverage["source"]
    result = gate.decide(s, change, policy, findings=findings, review_origin=origin,
                         revision=rev, incomplete=incomplete)
    before, now = _finding_ids(last["findings"] if last else []), _finding_ids(findings)
    result.update(merge_base=diff["merge_base"], source=source, review_source=review_source,
                  coverage=coverage, incomplete_review=incomplete, batch_digest=batch_digest,
                  action_receipts=s.get("action_receipts", {}) if source == "github" else {},
                  unresolved_threads=s.get("unresolved_threads"), disposition_binding=binding,
                  dispositions=dispositions, intent_id=s.get("intent_id"),
                  retired_review_id=floor, last_review_id=high, live_digest=live_digest,
                  signal_terms_id=gate.policy_id(policy.get("signal_terms", {})),
                  finding_delta={"new": len(now-before), "repeated": len(now & before),
                                 "not_redetected": len(before-detected) if review is not None or coverage is not None else None})
    result["steward"] = steward.tasks(result)
    save(history, idx, result)
    return result
