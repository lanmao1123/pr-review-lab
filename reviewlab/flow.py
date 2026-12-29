"""Orchestrate one pinned revision. Optional private journal for incremental review."""
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3

from . import gate, gitdiff, github, inspection, steward, team_model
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


def assess(repo, snapshot, policy, *, source="snapshot", history=None, review=None,
           approved=None, expected_head=None, expected_base=None):
    s = gate.validate_snapshot(snapshot)
    gate.validate_policy(policy)
    require(expected_head is None or expected_head == s["head"], "候选版本已经变化")
    require(expected_base is None or expected_base == s["base"], "基线已经变化")
    require(not (review is not None and approved is not None), "请选择导入报告或授权本轮审查")
    idx, last = prior(history, s)
    if last:
        require(last["source"] == source, "请将不同来源的事件写入独立历史库")
    if s["merged"] and last and last["head"] == s["head"]:
        # The base branch may have advanced since merge. Freeze evidence from the actual candidate.
        require(review is None and approved is None, "合并事件只归档，不重新送审")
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
    if approved is not None:
        require(not s["merged"] and not s.get("closed"), "关闭或合并后不可送审")
        review = team_model.review(repo, s["base"], s["head"], approved)
        live_digest = review["digest"]
        review_source = "live"
        if source == "github":
            latest = github.fetch_snapshot(s["repository"], s["number"], policy)
            require(all(latest[k] == s[k] for k in ("repository", "number", "base", "head", "author")),
                    "模型返回时 PR 已变化。本次结果不再有效，请重新预览")
            s = gate.validate_snapshot(latest)
    if review is not None:
        findings = team_model.verify_report(repo, s["base"], s["head"], review)
        if approved is None:
            review_source = "report"
    if last and last["head"] == s["head"] and last["base"] == s["base"] and approved is None:
        # Changing policy or importing editable JSON cannot erase a previously known problem.
        if review is None and last["review_source"] in ("live", "report"):
            review_source = last["review_source"]
        if rev["mode"] == "refresh" and last.get("live_digest"):
            preview = team_model.prepare(repo, s["base"], s["head"])
            if preview["digest"] == last["live_digest"]:
                live_digest = preview["digest"]

        def identity(item):
            return (item["path"], item.get("side", "RIGHT"), item["line"], item["issue"],
                    item["source"], item["evidence"], item["test"])
        known = {identity(f): f for f in last["findings"]}
        known.update({identity(f): f for f in findings})
        findings = list(known.values())
    result = gate.decide(s, change, policy, findings=findings, live_review=bool(live_digest), revision=rev)
    before, now = _finding_ids(last["findings"] if last else []), _finding_ids(findings)
    result.update(merge_base=diff["merge_base"], source=source, review_source=review_source,
                  live_digest=live_digest, signal_terms_id=gate.policy_id(policy.get("signal_terms", {})),
                  finding_delta={"new": len(now-before), "repeated": len(now & before),
                                 "not_redetected": len(before-now) if review is not None else None})
    result["steward"] = steward.tasks(result)
    save(history, idx, result)
    return result
